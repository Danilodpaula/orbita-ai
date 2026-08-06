# Visual asset policy

## Sinal Futuro identity

The `sinal-futuro-v3` theme is the canonical vertical-video identity:

- deep green-black background `#071A18`, warm ivory foreground `#FFF9EE`;
- cobalt `#105DFF`, violet `#9D75FF` and coral `#FF5A36` accents;
- Montserrat SemiBold typography for overlays and word-aligned captions;
- safe zones of 180 px at the top, 120 px at the right and 360 px at the bottom of the
  1080x1920 canvas;
- fast cuts and assertive template-specific pan/zoom motion;
- a visually assertive opener in the first three seconds.

The research plan supports 14–18 evidence-linked beats; the renderer compacts them into twelve
opener, context, list, comparison, data/graph, timeline, map and conclusion scenes. It rotates five art-direction families: halftone
editorial print, textile relief, macro material photography, archival collage and luminous
landscape. Each uses a limited palette, tactile texture, negative space and one focal point.
Generic AI clichés such as humanoid robots, glowing brains, neon circuits, holograms, floating
interfaces and glossy plastic 3D are forbidden. Generated imagery must leave a clear caption
region and cannot contain embedded text, copied interfaces, logos or watermarks.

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
- Policy failures or high visual similarity use the matching text-free procedural illustration.
- Image-provider failure uses a local component for only the affected scene. Local editorial
  illustrations are also the standard zero-cost source for non-hero scenes; they are not counted
  as unverified generated fallbacks.
- Inspection-provider failure replaces every unverified generated scene locally.
- Storage readiness is checked before any paid generation.

These rules keep delivery idempotent and observable while ensuring that provider degradation
cannot silently publish unsafe or unverified media.
