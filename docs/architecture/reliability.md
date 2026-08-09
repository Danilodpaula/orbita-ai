# Reliability, recovery and retention

## Processing invariant

Redis Streams delivers messages at least once. PostgreSQL is the authority for whether a
message has completed. Every consumer therefore follows the same order:

1. claim a new or stale pending stream entry;
2. acquire the business record using a database lock or lease;
3. commit the business transition, any outgoing `outbox_messages`, and the consumer-specific
   `processed_messages` row in one transaction;
4. acknowledge the Redis entry only after that commit.

Replaying the same `message_id` is a no-op after `processed_messages` exists. Stable business
idempotency keys and unique constraints also prevent duplicates when a producer itself is
retried.

## Retry and dead letters

Transient failures use the shared bounded exponential policy: at most three deliveries (the
initial delivery plus two retries), with delays of 30 and 60 seconds before the remaining
attempts and a 120-second ceiling for future policy changes. The current delivery number is
read from the entry's `XPENDING` `times_delivered` metadata; it is not a process-local counter,
so a restart does not reset the retry budget. A malformed contract, a permanent provider
authorization error or a deterministic quality rejection is not retried.

When a permanent error is detected or the delivery limit is exhausted, the original envelope
is copied to `orbita.dead-letter` with only non-secret diagnostic fields (`consumer`, source
stream and entry ID, exception type, and a stable SHA-256 `dead_letter_key`). One Redis Lua
operation executes `XADD` before `XACK`; an append error aborts before acknowledgement, while a
successful script cannot leave an appended dead letter with an unacknowledged source entry.
Operators can correlate the failure through the envelope's `message_id`, `correlation_id` and
`trace_id` without exposing a credential or provider payload.

Consumer groups start at stream ID `0`, so entries already present when a service first starts
are included in its backlog. Workers call `XAUTOCLAIM` for entries idle for at least 30 seconds;
they do not bypass that threshold by immediately rereading their own pending entries. A
replacement process can therefore resume a command left pending by a stopped worker. Database
idempotency rows, business unique constraints and the research/media leases make that claim
safe even if the previous process completed its external work but stopped before the Redis
acknowledgement. Tests exercise the restart path, persistent delivery count, initial group
offset and atomic dead-letter-before-ack operation.

## Versioned artifacts

- Scripts increment their PostgreSQL version per topic.
- Each media render is namespaced by the triggering message ID under
  `topics/<topic>/scripts/<script>/renders/<message>/...`.
- Replaying the same render command resolves to the same namespace; a deliberate new render
  command creates a new immutable version.
- Voice, scenes, captions, thumbnail and final video carry SHA-256 checksums. Images also carry
  perceptual hashes so exact and near-duplicate reuse can be rejected.
- Publications have a stable per-platform idempotency key and the database prevents duplicate
  platform/external-ID pairs.

## Retention

Local command workspaces are temporary and are removed after each render. Reusable generated
assets remain eligible for cache lookup for 30 days by default; expiration removes eligibility,
not provenance. Research sources, scripts, usage records, quality reports, checksums and final
published objects are retained as the audit trail. Deleting a final object or configuring a
production R2 lifecycle is a separate operator-approved destructive action; routine retry or
cache maintenance must never delete published provenance.

## Operational recovery check

For a local recovery drill:

1. submit a command with a stable `Idempotency-Key`;
2. stop its worker after Redis delivery but before acknowledgement;
3. restart the worker after the 30-second idle threshold;
4. verify the entry is claimed, the business transaction commits once, and Redis is then
   acknowledged;
5. submit the same envelope again and verify no second business artifact or outbox event is
   created.

The automated suite covers the claim and dead-letter mechanics. The Compose health checks and
service logs provide the end-to-end evidence during an operational drill.
