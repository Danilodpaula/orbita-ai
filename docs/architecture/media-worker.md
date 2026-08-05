# Media worker

The media pipeline turns a validated script into a complete vertical video package. ORBITA
AI owns coordination, policy, retries, storage, accounting and state; provider APIs only
generate bounded assets.

## Flow

1. The pipeline coordinator consumes `script.ready` and atomically stores one idempotent
   `media.render.requested` command and its `processed_messages` marker.
2. The media worker acquires a PostgreSQL processing lease and verifies object storage before
   making paid calls.
3. The approved script is expanded into 14–18 scene plans. Template selection is deterministic
   and uses the opener, context, list, comparison, data, timeline, map and conclusion families.
4. Each plan is resolved from the reusable visual catalog or generated as a portrait editorial
   image. Paid image calls have bounded concurrency.
5. Local image validation checks decoding, minimum dimensions, aspect ratio and caption-zone
   contrast. A single batched model inspection then checks unwanted text, gibberish, logos,
   watermarks, recognizable people, protected characters and content safety.
6. Rejected, duplicate, malformed or unavailable generated images are replaced with a branded
   procedural graphic. A provider or inspection outage therefore degrades quality safely
   instead of publishing an unchecked asset or failing the whole render.
7. A Portuguese voiceover is generated before paid visual calls so an audio failure cannot
   duplicate an entire scene batch. Its returned transcript must preserve the approved script
   exactly. Long narration receives a five-minute request budget, and the approved Cedar
   treatment receives a deterministic 1.16 tempo adjustment. Audio outside the safe 0.75–1.25
   timeline-adjustment range is rejected before any scene generation.
8. Whisper word timestamps align short Montserrat captions to the adjusted voice before visual
   calls. FFmpeg creates a 1080x1920 H.264/AAC timeline with fast cuts, scene-aware camera motion,
   a high-motion opening, a low-volume procedural music bed and a separate thumbnail. Caption
   margins are expressed in ASS play-resolution units so the platform safe zone remains visible.
9. Scene images, voiceover, subtitles, thumbnail and video are uploaded under stable keys.
   Asset rows, usage records, cost, `media.ready` and the processed command commit atomically;
   Redis is acknowledged only after that commit.

Permanent provider or payload failures move to `orbita.dead-letter`. Transient work is tried
at most three times, and the PostgreSQL lease prevents concurrent paid generation for the same
command.

## Providers and accounting

- `MEDIA_TTS_MODEL`: the production default is the pinned speech-endpoint snapshot
  `gpt-4o-mini-tts-2025-12-15`. This route accepts the approved Cedar voice and style
  instructions while preserving the supplied script as direct TTS input.
- `MEDIA_TTS_VOICE` and `MEDIA_TTS_SPEED`: default to the approved `cedar` and `1.16`.
- `MEDIA_TTS_INSTRUCTIONS`: runtime Sinal Futuro voice direction.
- `MEDIA_IMAGE_MODEL` and `MEDIA_IMAGE_QUALITY`: portrait scene generation settings.
- `MEDIA_VISION_MODEL`: batched visual-policy inspection.
- `MEDIA_IMAGE_CONCURRENCY`: upper bound on concurrent paid image calls.
- `MEDIA_VISUAL_CACHE_RETENTION_DAYS`: reusable-catalog window.
- `MEDIA_VISUAL_SIMILARITY_DISTANCE`: perceptual-hash duplicate threshold.
- `MEDIA_*_COST_*` and `MEDIA_USD_TO_BRL`: operational accounting rates.

Every provider operation has a separate `usage_records` entry. Image cost is also retained by
scene position so an operator can identify expensive assets. Actual provider billing and the
OpenAI project hard limit remain authoritative.

## Storage and rendering

Stable keys follow:

```text
topics/<topic-id>/scripts/<script-id>/voiceover.mp3
topics/<topic-id>/scripts/<script-id>/scenes/01.png
topics/<topic-id>/scripts/<script-id>/scenes/02.png
...
topics/<topic-id>/scripts/<script-id>/captions.srt
topics/<topic-id>/scripts/<script-id>/thumbnail.png
topics/<topic-id>/scripts/<script-id>/video.mp4
```

Local render intermediates live in a command-scoped temporary directory and are removed when
the job exits. Catalog objects remain available for provenance; an expired entry is
automatically evicted from reuse queries. See
[`visual-asset-policy.md`](../operations/visual-asset-policy.md).

## Validation

A successful production smoke requires:

- 14–18 ready scene assets plus voice, word-aligned subtitle, thumbnail and video checksums;
- origin, license, prompt hash, perceptual hash, theme and inspection evidence per image;
- a decodable 1080x1920 H.264/AAC video between the command duration bounds;
- a thumbnail, changing scenes, captions and an audible but subordinate music bed;
- `media.ready` through the transactional outbox and no pending Redis delivery;
- visual inspection of rendered frames and audio playback of the final MP4.
