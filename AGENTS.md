# ORBITA AI agent instructions

These instructions apply to the whole repository.

## Project

ORBITA AI is an autonomous research, creation and publishing system for content about
technology, artificial intelligence and the internet in Brazil. The public brand is
Sinal Futuro.

## Architecture

- This is a Python monorepo with independently executable services under `apps/` and
  shared packages under `packages/`.
- n8n is only the workflow orchestrator. Strategic logic, policies, state transitions,
  idempotency and business data must remain in the ORBITA AI services.
- Workflows must be small, idempotent and observable.
- PostgreSQL is the source of truth.
- Redis Streams is the asynchronous messaging transport.
- Message delivery is at least once. Idempotency must be enforced in PostgreSQL,
  especially through `processed_messages`, business unique constraints and stable
  idempotency keys.
- Producers must persist `outbox_messages` in the same transaction as business state.
- Consumers must commit business state and `processed_messages` atomically, then
  acknowledge messages only after the database commit.
- Cloudflare R2 is the production object store. MinIO is the local object store.
- Message contracts live in `packages/contracts/messages.py` and are documented in
  `docs/contracts/messages.md`. Contract changes must be additive within schema
  version 1; breaking changes require a new schema version and a compatibility period.

## Services

- `api`: control plane and HTTP interface used by n8n and operators.
- `scheduler`: schedules pipeline commands, retries and metric collection.
- `trend-worker`: discovers, normalizes and scores candidate topics.
- `research-agent`: researches sources, verifies claims and creates scripts.
- `media-worker`: generates or assembles voice, images, subtitles and rendered video.
- `publisher`: applies the final quality gate, publishes idempotently and supports
  metric collection.

## Domain and technical tables

Initial domain entities:

- `Topic`
- `Source`
- `Script`
- `MediaAsset`
- `Publication`
- `Metric`

Technical tables:

- `OutboxMessage`
- `ProcessedMessage`
- `UsageRecord`

## Message contracts

Commands:

- `trend.scan.requested`
- `research.topic.requested`
- `media.render.requested`
- `publication.publish.requested`
- `metrics.collect.requested`

Events:

- `topic.discovered`
- `research.completed`
- `script.ready`
- `media.ready`
- `publication.completed`
- `publication.failed`
- `metrics.captured`

## Branch policy

- `main` is protected and releasable.
- Do not merge into `main` without explicit user authorization.
- Use short-lived branches and pull requests into `main`.
- Branch prefixes:
  - `feat/<scope>` for product behavior.
  - `fix/<scope>` for bug fixes.
  - `chore/<scope>` for infrastructure and maintenance.
  - `docs/<scope>` for documentation-only changes.
- Require CI before merge and prefer squash merge.
- Delete merged branches after merge when appropriate.
- Never push generated `.env` files, credentials or recovery codes.

## Development commands

- Install dependencies: `uv sync --all-groups`
- Format code: `uv run ruff format .`
- Autofix lint where safe: `uv run ruff check . --fix`
- Check formatting: `uv run ruff format --check .`
- Lint: `uv run ruff check .`
- Type check: `uv run pyright`
- Test: `uv run pytest`
- Full local check: `make check`
- Validate Compose file: `docker compose config`
- Start local stack: `docker compose up --build -d`
- View logs: `docker compose logs -f`
- Stop local stack without deleting volumes: `docker compose down`

Do not use `docker compose down -v` unless the user explicitly approves volume deletion.

## Security rules

- Never commit, print, log or paste credentials, passwords, tokens, API keys, recovery
  codes, private keys or session secrets.
- Never display the contents of `.env` files. It is acceptable to verify whether a
  `.env` file exists or whether required variable names are present, but do not show
  values.
- `.env.example` may contain variable names and empty placeholders only.
- Provider credentials must be injected at runtime.
- Logs must be structured and must not serialize secret values such as `SecretStr`.
- Do not write credentials to GitHub, ClickUp, n8n workflow JSON, logs, issues, pull
  requests or chat messages.
- Ask for explicit approval before destructive operations, including deleting data,
  deleting Docker volumes, force-pushing, rebasing shared branches or removing files
  outside the repository.
- Work inside this repository unless the task explicitly requires checking installed
  tools, Git or Docker.

## Task completion criteria

A task is not complete until:

- The requested behavior or documentation change is implemented.
- Relevant formatting, linting, type checks and tests have been run, or skipped with a
  clear reason.
- Local Docker validation has been run when the task changes runtime, Compose or
  infrastructure behavior.
- Health checks are validated when the task affects services or local environment.
- The pull request is updated when the task is part of an open PR.
- Relevant results, decisions and blockers are recorded in the task tracker when the
  task requires ClickUp updates.
- No secrets were exposed, committed or logged.
- The final response includes objective evidence: files changed, commands run and
  outcomes.
