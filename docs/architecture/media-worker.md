# Media worker

The media pipeline turns a validated script into a complete vertical video package. ORBITA
AI owns coordination, policy, retries, storage, accounting and state; provider APIs only
generate bounded assets.

## Flow

1. The pipeline coordinator consumes `script.ready` and records its `processed_messages` marker.
   Automatic paid rendering is disabled by default. An operator queues `media.render.requested`
   through `POST /commands/media-render` with explicit spending and semantic-storyboard approval,
   a per-video ceiling and at most twelve newly generated scene images.
2. The media worker validates approval, acquires a PostgreSQL processing lease, verifies object
   storage and atomically reserves budget before making any paid call. The default ceilings are
   US$ 3.50 per video and US$ 3.50 in rolling 24-hour reservations. A full twelve-image package
   reserves US$ 3.25: US$ 0.20 for voice, US$ 3.00 for images and US$ 0.05 for inspection.
3. The research artifact retains 14–18 short narration beats, but the media planner compacts them
   into twelve editorial scenes. This keeps average visual dwell time close to five seconds while
   preserving a distinct opener, explanation beats and conclusion. Every scene stores its exact narration span, a concrete
   factual visual brief, anchors such as entities and values, and a semantic cache key. A local
   storyboard can therefore be reviewed before provider spending. Template selection is
   deterministic and uses the opener, context, list, comparison, data, timeline, map and
   conclusion families.
4. Each plan is resolved from the reusable visual catalog. Up to twelve missing scene images are
   generated at high quality; cache hits reduce paid work, and any remaining gaps use
   deterministic local editorial cards at zero provider cost.
5. Local image validation checks decoding, minimum dimensions, aspect ratio and caption-zone
   contrast. A single batched model inspection then checks unwanted text, gibberish, logos,
   watermarks, recognizable people, protected characters, content safety and semantic relevance
   against the narration and factual brief. A visually polished image below 80 relevance or not
   recognizably connected to the narration is rejected.
6. Rejected, duplicate, malformed or unavailable generated images are replaced locally and are
   never regenerated automatically, so a quality retry cannot exceed the approved image count.
7. A Portuguese voiceover is generated before paid visual calls so an audio failure cannot
   duplicate an entire scene batch. Its returned transcript must preserve the approved script
   exactly. Long narration receives a five-minute request budget. Post-generation speed defaults
   to 1.0 to preserve expression. A controlled pt-BR lexicon is added only to provider
   instructions; the TTS input remains byte-for-byte the approved script. FFmpeg trims leading
   and trailing silence, normalizes the voice, measures LUFS/true peak/silence, and the reconciled
   word timeline is persisted in bounded segments with timestamps and pronunciation metadata.
   Audio outside the safe 0.75–1.25 timeline-adjustment range is rejected before scene generation.
   The voice asset records the built-in provider voice, active-terms license basis and an explicit
   non-imitative flag. Cedar remains the configured default; no real-person voice is referenced.
8. Whisper supplies timing only. Those timestamps are projected onto the exact approved script,
   restoring punctuation, spelling and numbers. Scene cuts use the same reconciled word timeline,
   so each visual starts with its matching narration. FFmpeg creates a 1080x1920 H.264/AAC
   timeline with scene-aware camera motion, voice presence processing, an original local rhythmic
   music bed and a separate thumbnail. Real side-chain compression ducks that bed under speech,
   and the final mix is normalized again. Captions use phrase-sized groups of up to six words,
   rebalance one-word orphans and highlight at most one controlled technical term per block.
   Their text, timing, line estimate and ASS-scaled margins are validated against the approved
   script and the mobile platform safe zone before publication.
9. A local final gate measures black frames, silence, frozen sections, edit changes, integrated
   loudness and true peak from the rendered file. It combines those measurements with caption
   validation, existing multimodal scene inspections, source/factual safety and perceptual-hash
   originality. The explainable decision is `approve`, `regenerate` or `reject`. No additional
   paid model call is made. Failed video assets retain the complete report even when the render is
   rejected before upload.
10. Scene images, voiceover, subtitles, thumbnail and video are uploaded under stable keys.
   Asset rows, usage records, cost, `media.ready` and the processed command commit atomically;
   Redis is acknowledged only after that commit.

Permanent provider or payload failures move to `orbita.dead-letter`. Transient work is tried
at most three times, and the PostgreSQL lease prevents concurrent paid generation for the same
command.

## Providers and accounting

- `MEDIA_TTS_MODEL`: the production default is the pinned speech-endpoint snapshot
  `gpt-4o-mini-tts-2025-12-15`. This route accepts the approved Cedar voice and style
  instructions while preserving the supplied script as direct TTS input. The local lexicon only
  augments pronunciation instructions.
- `MEDIA_TTS_VOICE` and `MEDIA_TTS_SPEED`: default to `cedar` and `1.0`.
- `MEDIA_TTS_INSTRUCTIONS`: runtime Sinal Futuro voice direction.
- `MEDIA_IMAGE_MODEL` and `MEDIA_IMAGE_QUALITY`: portrait scene generation settings.
- `MEDIA_VISION_MODEL`: batched visual-policy inspection.
- `MEDIA_IMAGE_CONCURRENCY`: upper bound on concurrent paid image calls.
- `MEDIA_VISUAL_CACHE_RETENTION_DAYS`: reusable-catalog window.
- `MEDIA_VISUAL_SIMILARITY_DISTANCE`: perceptual-hash duplicate threshold.
- `MEDIA_AUTOMATIC_RENDER_ENABLED`: defaults to `false`; enabling it is an owner-level spending
  approval.
- `MEDIA_DAILY_BUDGET_USD`, `MEDIA_PER_VIDEO_BUDGET_USD` and reservation settings: hard preflight
  ceilings evaluated before provider calls.
- `MEDIA_MAX_GENERATED_IMAGES`: hard upper bound of twelve new images per video.
- `MEDIA_*_COST_*` and `MEDIA_USD_TO_BRL`: operational accounting rates.

Every approved command first creates a conservative `media_budget_reservation` usage row. Every
provider operation has a separate `usage_records` entry, including image cost in USD and BRL by
scene position. Actual provider billing and the
OpenAI project hard limit remain authoritative.

## Storage and rendering

Stable keys follow:

```text
topics/<topic-id>/scripts/<script-id>/renders/<message-id>/voiceover.mp3
topics/<topic-id>/scripts/<script-id>/renders/<message-id>/scenes/01.png
topics/<topic-id>/scripts/<script-id>/renders/<message-id>/scenes/02.png
...
topics/<topic-id>/scripts/<script-id>/renders/<message-id>/captions.srt
topics/<topic-id>/scripts/<script-id>/renders/<message-id>/thumbnail.png
topics/<topic-id>/scripts/<script-id>/renders/<message-id>/video.mp4
```

The message identifier versions every persisted render, while replaying the same command keeps
the same object keys. Local render intermediates live in a command-scoped temporary directory
and are removed when the job exits. Catalog objects remain available for provenance; an expired entry is
automatically evicted from reuse queries. See
[`visual-asset-policy.md`](../operations/visual-asset-policy.md).

A zero-cost local preview can be rendered from an approved context, an existing voiceover and
its timing file without calling provider APIs:

```bash
uv run python -m scripts.render_media_preview \
  --context context.json \
  --voiceover voiceover.mp3 \
  --timing-srt timing.srt \
  --output .data/media-preview
```

## Validation

A successful production smoke requires:

- twelve ready scene assets plus voice, exact-script word-aligned subtitle, thumbnail and video
  checksums;
- origin, license, prompt hash, semantic key, factual brief, perceptual hash, theme and inspection
  evidence per image;
- a decodable 1080x1920 H.264/AAC video between the command duration bounds;
- measured black/silence/freeze ratios, scene-change coverage, approximately -16 LUFS and a safe
  true peak;
- exact caption text, no more than one controlled highlight per block and validated mobile
  safe-zone margins;
- Cedar voice provenance, non-imitative evidence, timestamped narration segments and a measured
  normalization report;
- a thumbnail, changing scenes, captions and a side-chain-ducked subordinate music bed;
- `media.ready` through the transactional outbox and no pending Redis delivery;
- visual inspection of rendered frames and audio playback of the final MP4.
