# ORBITA AI

Autonomous content research, generation and publishing platform for the public brand **Sinal Futuro**.

## Architecture

The MVP is a Python monorepo with six independently executable services:

- `api`: control plane and HTTP interface used by n8n.
- `scheduler`: schedules pipeline commands, retries and metric collection.
- `trend-worker`: discovers, normalizes and scores candidate topics.
- `research-agent`: researches sources, verifies claims and creates scripts.
- `media-worker`: generates voice, images, subtitles and rendered video.
- `publisher`: applies the final quality gate, publishes and collects metrics.

n8n remains an external orchestrator. Strategic logic, policies, idempotency and state transitions live in the services.

## Local development

1. Install Docker and `uv`.
2. Copy `.env.example` to `.env`.
3. Fill every variable marked as required. Never commit `.env`.
4. Run:

```bash
make sync
make test
docker compose up --build
```

API documentation: `http://localhost:8000/docs`  
n8n: `http://localhost:5678`  
MinIO console: `http://localhost:9001`

The local stack initializes the PostgreSQL schema before starting application services. Trend
scans are submitted through `POST /commands/trend-scan` with a required `Idempotency-Key`
header. Collector and scoring configuration is documented in
[`docs/architecture/trend-radar.md`](docs/architecture/trend-radar.md).

Topic research is submitted through `POST /commands/research-topic`. The OpenAI provider,
cost controls, idempotency and operational checks are documented in
[`docs/architecture/research-agent.md`](docs/architecture/research-agent.md).

The `script.ready` to vertical-video pipeline, provider accounting and rendering checks are
documented in [`docs/architecture/media-worker.md`](docs/architecture/media-worker.md).

Account isolation, credential handling and MVP spending limits are documented in
[`docs/operations/security-and-cost-policy.md`](docs/operations/security-and-cost-policy.md).

## Branching

`main` is the protected, releasable branch. Work is performed in short-lived branches:

- `feat/<scope>`
- `fix/<scope>`
- `chore/<scope>`
- `docs/<scope>`

Pull requests require lint, type checks and tests. The preferred merge method is squash.
