# Hybrid infrastructure runbook

This runbook prepares the ORBITA AI MVP for a hybrid operation: the control plane runs
online, while heavy media processing runs on a local workstation.

Do not paste secrets into tickets, pull requests, logs or shell history. Keep runtime
credentials only in untracked `.env` files or the target platform secret store.

## Target topology

- Oracle Cloud runs `api`, PostgreSQL and Redis.
- The public API is exposed through HTTPS behind a firewall that only opens required
  inbound ports.
- Cloudflare R2 is the production object store. MinIO remains local-only.
- The local workstation runs Docker and starts `media-worker` from `compose.worker.yaml`.
- The worker reaches PostgreSQL, Redis and R2 through authenticated endpoints.
- All services emit structured JSON logs to stdout/stderr for collection by the host.

## Oracle Cloud checklist

1. Create the compute instance or container host for the control plane.
2. Open inbound firewall rules only for SSH from the operator network and HTTPS from the
   internet.
3. Keep PostgreSQL and Redis private where possible. If the local worker must reach Redis
   directly, require authentication and use a protected network path such as VPN, tunnel or
   TLS endpoint.
   Docker host port binds should stay on `127.0.0.1` unless a reverse proxy explicitly
   needs a public listener.
4. Install Docker and the Compose plugin on the host.
5. Copy the repository to the host and create the production `.env` from `.env.example`.
6. Start only the online services on the cloud host:

```bash
docker compose up --build -d postgres redis api
```

7. Validate service health:

```bash
docker compose ps
curl -fsS https://<api-subdomain>/health/live
```

## HTTPS, domain and firewall

- Use Cloudflare Tunnel for the public API hostname so the cloud VM does not need to
  expose application ports directly.
- Route `api.sinalfuturo.com` to the `orbita-api` tunnel. The tunnel ingress service is
  `http://api:8000` inside the Docker network.
- Start the Cloudflare connector with the edge Compose file and an untracked token file:

```bash
sudo mkdir -p /opt/orbita-ai/secrets
sudo chown 65532:65532 /opt/orbita-ai/secrets \
  /opt/orbita-ai/secrets/cloudflare-tunnel-token
sudo chmod 700 /opt/orbita-ai/secrets
sudo chmod 400 /opt/orbita-ai/secrets/cloudflare-tunnel-token

CLOUDFLARE_TUNNEL_TOKEN_FILE=/opt/orbita-ai/secrets/cloudflare-tunnel-token \
  docker compose -f compose.edge.yaml up -d
```

- Cloudflare terminates public HTTPS for the hostname.
- Disable Browser Integrity Check for API traffic, or replace it with explicit API
  firewall rules. Browser checks can block non-browser POST requests before they reach
  the service.
- Keep service ports for PostgreSQL, Redis and n8n closed to the public internet.
- Keep API, PostgreSQL, Redis, MinIO and n8n Docker host port binds on `127.0.0.1`
  unless there is an explicit reverse proxy requirement.
- Record the exact hostname and firewall rule IDs in the ClickUp task, not credentials.

## Object storage

- Create the production bucket `orbita-media` in Cloudflare R2.
- Configure application credentials with the minimum bucket permissions needed by the
  media pipeline. Prefer an R2 token scoped to Object Read & Write on only the
  production bucket. Do not reuse broad deployment or DNS tokens as application S3
  credentials.
- Set `S3_ENDPOINT` to the Cloudflare R2 S3 endpoint for the account:
  `https://<account-id>.r2.cloudflarestorage.com`.
- Set lifecycle retention for temporary render inputs and outputs separately from final
  published assets:
  - abort incomplete multipart uploads after 7 days;
  - expire `tmp/` objects after 7 days;
  - expire `renders/tmp/` objects after 14 days;
  - keep final published assets without an automatic expiration rule.
- Keep local MinIO for development and never reuse MinIO credentials in production.

## Local worker setup

1. Install Docker on the local workstation.
2. Copy `.env.worker.example` to `.env.worker`.
3. Fill `.env.worker` with the authenticated production endpoints. Do not commit it.
4. Validate interpolation without printing secret values:

```bash
make worker-config
```

If `make` is unavailable on the worker machine, run the Compose command directly:

```bash
docker compose --env-file .env.worker -f compose.worker.yaml config --quiet
```

The worker Make targets pass `.env.worker` explicitly with `--env-file`.

5. Start the local media worker:

```bash
make worker-up
```

Direct Compose equivalent:

```bash
docker compose --env-file .env.worker -f compose.worker.yaml up --build -d
```

6. Follow worker logs:

```bash
make worker-logs
```

Direct Compose equivalent:

```bash
docker compose --env-file .env.worker -f compose.worker.yaml logs -f
```

7. Stop the worker without deleting volumes:

```bash
make worker-down
```

Direct Compose equivalent:

```bash
docker compose --env-file .env.worker -f compose.worker.yaml down
```

## Logs and health checks

- Services log JSON with `service`, timestamp, level and message fields.
- The API container health check calls `/health/live`.
- Worker containers use `packages.runtime.healthcheck` to verify Redis connectivity.
- The cloud host runs Loki as the central log backend with a 7-day retention window.
- Vector runs on the cloud host and local worker host to forward selected Docker
  container logs into Loki.
- Keep Loki bound to `127.0.0.1:3100` on the cloud host. Local workers should reach it
  through an authenticated tunnel, not a public port.
- Alerts should cover API health, worker container health, Redis connectivity and disk
  space on both the cloud host and local workstation.

Cloud log backend:

```bash
cp .env.logs.example .env.logs
docker compose --env-file .env.logs -f compose.logs.yaml up -d
curl -fsS http://127.0.0.1:3100/ready
```

Local worker log tunnel:

```bash
ssh -N \
  -L 0.0.0.0:13100:127.0.0.1:3100 \
  ubuntu@<cloud-host>
```

Local worker collector:

```bash
cp .env.worker.logs.example .env.worker.logs
docker compose --env-file .env.worker.logs -f compose.worker.logs.yaml up -d
```

Validate centralized log ingestion from both hosts:

```bash
curl -fsS 'http://127.0.0.1:3100/loki/api/v1/labels'
curl -fsS --get 'http://127.0.0.1:3100/loki/api/v1/query' \
  --data-urlencode 'query=count_over_time({project="orbita-ai"}[10m])'
```

## End-to-end smoke test

Run this after the cloud host, authenticated channel and local worker are online:

1. Confirm the API is live over HTTPS.
2. Confirm the local worker container is healthy.
3. Create a test job through the API or n8n control workflow.
4. Confirm the command appears in Redis Streams.
5. Confirm the local worker consumes the command and writes the resulting event.
6. Confirm the API or scheduler can read the result and correlate it by `correlation_id`.
7. Record the job ID, correlation ID, timestamps and health evidence in ClickUp.

The API exposes an operational smoke endpoint in non-production environments. In production,
set `OPS_SMOKE_ENABLED=true` only for the test window, then disable it again.

Create the smoke job:

```bash
curl -fsS -X POST https://<api-subdomain>/ops/smoke/media-render
```

Poll the result using the returned `correlation_id`:

```bash
curl -fsS https://<api-subdomain>/ops/smoke/media-render/<correlation_id>
```

The smoke is complete when the status is `completed` and the response includes
`media_asset_id`, `event_message_id`, `event_stream_id` and `checksum_sha256`.
