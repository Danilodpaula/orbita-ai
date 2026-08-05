# Visual asset policy

## Sinal Futuro identity

The `sinal-futuro-v1` theme is the canonical vertical-video identity:

- dark background `#080B14`, white foreground `#F7FAFF`;
- cyan `#2DE2E6`, violet `#7A5CFF` and amber `#FFB347` accents;
- DejaVu Sans typography in the renderer;
- safe zones of 180 px at the top, 120 px at the right and 360 px at the bottom of the
  1080x1920 canvas;
- restrained 0.35-second fades and template-specific pan/zoom motion;
- a visually assertive opener in the first three seconds.

The planner supports opener, context, list, comparison, data/graph, timeline, map and
conclusion structures. It selects a template from scene meaning and position and maintains at
least six visual structures in a normal eight-scene package. Generated imagery must leave a
clear caption region and cannot contain embedded text, copied interfaces, logos or watermarks.

## Safety and rights

Prompts redact named protected franchises and explicitly forbid recognizable real people,
celebrities, protected characters, copied brands, logos and watermarks. The remote inspection
gate enforces the same policy. Failure to inspect is a rejection, never an approval.

Every image asset records:

- originating provider or local fallback and model;
- generation date, source prompt hash and revised prompt where available;
- source evidence URLs and scene position;
- license basis (`provider-generated-output`, `orbita-original-procedural` or cache reuse);
- SHA-256 checksum and perceptual hash;
- theme, template, motion, cache status and inspection result;
- estimated/recorded provider cost through the matching usage record.

No downloaded web image is accepted by this pipeline. Introducing external stock or archive
media requires an additive source adapter that records a verifiable license URL and rights
scope before the asset becomes eligible.

## Catalog, similarity and retention

An exact prompt hash and checksum avoid regenerating an identical scene. Perceptual hashes
block near-duplicates against recent published assets and other scenes in the same video.

Generated catalog assets are reusable for `MEDIA_VISUAL_CACHE_RETENTION_DAYS` (30 days by
default). Expired entries are automatically excluded from cache queries but retained as final
publication provenance. Command-scoped files used during rendering are automatically deleted
with the temporary workspace. Deleting published catalog objects is a separate destructive
retention operation and must not be coupled to routine cache eviction.

## Failure behavior

- Corrupt, undersized or wrongly shaped images are rejected locally.
- Policy failures or high visual similarity use the matching branded procedural component.
- Image-provider failure uses a local component for only the affected scene.
- Inspection-provider failure replaces every unverified generated scene locally.
- Storage readiness is checked before any paid generation.

These rules keep delivery idempotent and observable while ensuring that provider degradation
cannot silently publish unsafe or unverified media.
