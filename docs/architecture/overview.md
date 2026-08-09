# Architecture overview

## Principle

n8n orchestrates small workflows, but it does not own strategic rules, state transitions,
provider credentials or business data. It invokes the API, which persists state and emits
versioned messages.

## Data flow

1. The scheduler requests a trend scan.
2. The trend worker creates scored topic candidates.
3. The research agent collects traceable sources and produces a script.
4. The media worker renders licensed or generated assets.
5. The publisher re-runs the quality gate and publishes idempotently.
6. Metric collection feeds the learning loop.

## Reliability

- Message delivery is at least once.
- Consumers commit business state and `processed_messages` atomically.
- Producers write `outbox_messages` in the same transaction as business state.
- Acknowledgement occurs only after database commit.
- Retries use bounded exponential backoff.
- Stale pending entries are claimed after restart without resetting their delivery count.
- Exhausted messages move to a dead-letter stream atomically before acknowledgement.
- Every envelope carries correlation, causation and trace identifiers.

The recovery, versioning, retention and dead-letter rules are specified in
[`reliability.md`](reliability.md).

## Security

- No secrets are stored in Git, ClickUp, workflow JSON or logs.
- `.env.example` contains only names and empty placeholders.
- Provider credentials are injected at runtime.
- Structured logs must never serialize `SecretStr` values.
