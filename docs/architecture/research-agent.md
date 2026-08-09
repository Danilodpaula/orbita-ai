# Research agent

The research agent turns a selected topic into a sourced editorial package and a validated
Portuguese script. OpenAI performs web-assisted research and structured generation, while
ORBITA AI owns validation, pricing, state transitions, idempotency and persistence.

## Flow

1. `POST /commands/research-topic` requires an `Idempotency-Key` header, verifies the topic
   exists and stores a `research.topic.requested` envelope in `outbox_messages`.
2. The outbox relay publishes committed commands to `orbita.commands.research`.
3. The research agent acquires a five-minute PostgreSQL lease on the topic. A command already
   recorded in `processed_messages` is treated as complete without another provider call.
4. The first Responses API call uses web search and produces only a closed research dossier. It
   contains at least two independent source domains, short supporting excerpts, access and
   validity timestamps, confirmed facts versus explicit inferences, verified names/numbers/dates
   and entity relations, risk classifications and exactly three hook alternatives.
5. A second configurable model receives only that serialized dossier, without web-search tools.
   It independently scores all three exact hooks, selects and justifies one, then produces the
   50-to-65-second script, publication metadata and 14-to-18 evidence-linked scenes.
6. ORBITA runs a deterministic gate over source count, freshness, excerpts, contradictions,
   confidence, corroboration, verified values and sensitive-risk categories. Both approvals and
   rejections retain the versioned thresholds and complete provider-call metadata.
7. Sources, script, one usage row per provider call, topic state, `research.completed`,
   `script.ready` and the processed-message marker commit in one database transaction. A rejected
   artifact records its audit report, selection rationale, both usage rows and processed marker in
   one transaction as well.
8. Redis is acknowledged only after that transaction commits. Permanent provider or schema
   failures are sent to `orbita.dead-letter`; transient failures are attempted at most three
   times.

The provider response's editorial and source scores are normalized to the 0-to-100 scale.
They are recorded for later quality analysis, but a model's self-assessment alone does not
trigger paid retries. The service blocks material contradictions, rejected provider gates,
low-confidence factual claims, undeclared evidence URLs and scenes that change the approved
script wording. Each provider stage receives a stable idempotency key derived from the command
message ID, and the prompt reference time comes from the command envelope rather than wall-clock
retry time. This prevents a redelivery from becoming a logically different request.

The prompt identifiers `research-dossier-v4` and `hook-selection-script-v1`, models, response IDs,
request IDs, tokens and search-call counts are persisted for comparison and cost audit. The local
editorial regression fixture also records its suite, prompt and baseline-model versions plus all
numeric acceptance thresholds. Regression execution is deterministic and performs no paid calls.

## Duration decision

The implemented and documented production target remains **50–65 seconds**, matching the current
message contracts and media pipeline. ClickUp task `86ajq5pyw` requests **65–85 seconds**. That is
an unresolved product decision; this implementation intentionally does not change contracts or
media behavior until the target is confirmed.

## Configuration

- `OPENAI_API_KEY`: required at runtime by `research-agent`; never commit it.
- `OPENAI_MODEL`: defaults to `gpt-5.6-luna`.
- `RESEARCH_MAX_OUTPUT_TOKENS`: maximum generated tokens for the research dossier; defaults to
  6,000.
- `RESEARCH_MAX_WEB_SEARCH_CALLS`: maximum web-search tool calls per response; defaults to four.
- `RESEARCH_HOOK_SELECTOR_MODEL`: independent hook-selection/script model. When empty, it reuses
  `OPENAI_MODEL`.
- `RESEARCH_HOOK_SELECTOR_MAX_OUTPUT_TOKENS`: maximum generated tokens for the final script
  package; defaults to 6,000.
- `RESEARCH_HOOK_SELECTOR_INPUT_COST_USD_PER_MILLION` and
  `RESEARCH_HOOK_SELECTOR_OUTPUT_COST_USD_PER_MILLION`: accounting rates for the independently
  configurable selector model; each defaults to the initial OpenAI rates in `.env.example`.
- `RESEARCH_MIN_QUALITY_SCORE`: deterministic minimum editorial score.
- `RESEARCH_MIN_CONFIDENCE_SCORE`: minimum gate and factual-claim confidence.
- `OPENAI_INPUT_COST_USD_PER_MILLION` and `OPENAI_OUTPUT_COST_USD_PER_MILLION`: accounting
  rates for model tokens.
- `OPENAI_WEB_SEARCH_COST_USD`: accounting rate per search call.
- `OPENAI_USD_TO_BRL`: operational exchange rate used to record `cost_brl`.

Pricing settings are accounting estimates. The provider project's hard monthly limit remains
the authoritative protection against overspend.

## Operational command

```bash
curl -X POST http://localhost:8000/commands/research-topic \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: research:<topic-id>:v1' \
  -d '{"topic_id":"<topic-id>","minimum_sources":2,"preferred_sources":3}'
```

Repeating the request with the same key returns the original command metadata. Use a new key
only when a genuinely new research version is intended.

## Operational checks

- API readiness: `GET /health/ready`.
- Worker health: Docker health status for `research-agent`.
- Durable result: topic status `SCRIPTED`, a `VALIDATED` script and associated sources in
  PostgreSQL.
- Accounting: two `usage_records` rows, one for `research_dossier` and one for
  `hook_selection_script`, including prompt/model versions, tokens, search calls and costs.
- Delivery: the command exists in `processed_messages` and has no pending Redis delivery.
