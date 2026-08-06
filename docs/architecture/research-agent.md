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
4. The provider uses the Responses API with web search and a strict structured-output schema.
   The artifact must contain at least two independent source domains, three hook alternatives,
   auditable factual claims, a 50-to-65-second script and 14-to-18 evidence-linked scenes.
5. Sources, script, provider usage, topic state, `research.completed`, `script.ready` and the
   processed-message marker commit in one database transaction.
6. Redis is acknowledged only after that transaction commits. Permanent provider or schema
   failures are sent to `orbita.dead-letter`; transient failures are attempted at most three
   times.

The provider response's editorial and source scores are normalized to the 0-to-100 scale.
They are recorded for later quality analysis, but a model's self-assessment alone does not
trigger paid retries. The service blocks material contradictions, rejected provider gates,
low-confidence factual claims, undeclared evidence URLs and scenes that change the approved
script wording.

## Configuration

- `OPENAI_API_KEY`: required at runtime by `research-agent`; never commit it.
- `OPENAI_MODEL`: defaults to `gpt-5.6-luna`.
- `RESEARCH_MAX_OUTPUT_TOKENS`: maximum generated tokens per response; defaults to 6,000 for
  the scene and evidence manifest.
- `RESEARCH_MAX_WEB_SEARCH_CALLS`: maximum web-search tool calls per response; defaults to four.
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
- Accounting: one `usage_records` row with tokens, search calls and costs.
- Delivery: the command exists in `processed_messages` and has no pending Redis delivery.
