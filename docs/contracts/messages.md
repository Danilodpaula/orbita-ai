# Queue message contracts

Messages use the envelope implemented in `packages/contracts/messages.py`.

Required metadata:

- `message_id`
- `message_type`
- `schema_version`
- `occurred_at`
- `producer`
- `correlation_id`
- `idempotency_key`
- `attempt`
- typed `payload`

Initial streams:

- `orbita.commands.trend`
- `orbita.commands.research`
- `orbita.commands.media`
- `orbita.commands.publisher`
- `orbita.commands.metrics`
- `orbita.events`
- `orbita.dead-letter`

Contract changes are additive within schema version 1. Breaking changes require a new schema
version and a compatibility period.

`topic.discovered` includes `topic_id`, title, category and trend score. Schema version 1 also
supports the additive `source_count` and `score_explanation` fields so downstream research can
inspect why a topic was selected.

The scheduler records `script.ready` but does not create paid media work unless the owner enables
automatic rendering. Normally an operator submits `media.render.requested` through the control
plane. Its additive approval fields require explicit paid-media and semantic-storyboard approval,
cap provider cost at US$ 0.50 and cap newly generated images at one. `media.ready` identifies the
final video
`MediaAsset` and carries its SHA-256 checksum; voiceover, source image and subtitles remain
associated with the same script in PostgreSQL.
