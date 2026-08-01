# ADR 0002: Redis Streams with transactional outbox

- Status: Accepted
- Date: 2026-07-29

## Context

The pipeline needs asynchronous processing, retries, consumer recovery and low initial cost.

## Decision

Use Redis Streams and consumer groups for transport. Use PostgreSQL outbox and processed-message
tables to protect against message loss and duplicate side effects.

## Consequences

- Delivery is at least once, not exactly once.
- Every consumer must be idempotent.
- Publishing to external platforms requires a stable idempotency key.
- A relay and dead-letter policy must be implemented before production.
