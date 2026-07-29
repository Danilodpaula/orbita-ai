# ADR 0001: Python monorepo with deployable service boundaries

- Status: Accepted
- Date: 2026-07-29

## Context

The MVP needs six operational responsibilities but must remain inexpensive and easy to evolve.

## Decision

Use one Python repository with shared packages and six independently executable applications:
API, scheduler, trend worker, research agent, media worker and publisher.

## Consequences

- Contracts, policy code and infrastructure remain consistent.
- Services can be deployed and scaled separately.
- The MVP avoids six repositories, duplicated CI and premature network abstractions.
- Shared packages must not create hidden circular dependencies.
