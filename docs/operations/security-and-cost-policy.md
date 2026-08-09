# Security and cost policy

This policy applies to the ORBITA AI MVP and the Sinal Futuro operation.

## Accounts and access

- Use one provider project per product. ORBITA AI must not reuse API keys from another project.
- Require multi-factor authentication for provider, GitHub, Cloudflare and publication accounts.
- Give services only the credentials they need. Research and media may receive the OpenAI key;
  the API, scheduler, n8n and publisher must not receive it unless their runtime role changes.
- Keep development and remote-worker credentials in separate runtime environment files.
- Rotate a credential immediately after suspected exposure or when a collaborator loses access.
- Never put secrets in Git, ClickUp, workflow JSON, logs, screenshots or rendered artifacts.
- Review organization members and active keys before each release.

## Approved spending

- Monthly operating ceiling: **R$ 100** (approximately **US$ 19.50** at the configured rate).
- Consumption alert: **R$ 60**, with a second operational alert at 80% of the provider limit.
- Auto-reload stays disabled during MVP validation unless explicitly approved by the owner.
- Automatic media rendering is disabled by default. Paid media requires an explicit approved
  command, an approved semantic storyboard, object-storage readiness, an acquired PostgreSQL
  lease and a budget reservation.
- Media ceilings default to US$ 3.50 per video, US$ 3.50 per rolling 24 hours and up to twelve
  newly generated scene images. A full package reserves US$ 3.25 before provider calls, and lower
  command ceilings always win over runtime configuration.
- Retries after a provider success must reuse stable idempotency keys and must be investigated when
  the provider invoice differs from `usage_records`.
- New paid providers, model-quality upgrades or expected monthly cost increases require an entry in
  the cost comparison and owner approval before production use.

## Provider policy

- Default narration uses a licensed built-in provider voice and must not imitate a real person.
- Every generated image and voiceover records provider, model, operation and estimated cost in
  both USD and BRL. Failed commands retain their conservative reservation for 24 hours.
- Source discovery may read public RSS feeds, but article content and media licenses must still be
  verified before reuse in a publication.
- Publishing credentials are introduced only during the controlled publication phase.

## Incident response

1. Disable or rotate the affected credential.
2. Stop the affected worker without deleting PostgreSQL, Redis or object-storage volumes.
3. Preserve structured logs, message IDs and provider request IDs.
4. Compare provider billing with `usage_records` and identify duplicate paid attempts.
5. Restore the worker only after the root cause and idempotency path are validated.
