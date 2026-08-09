# Publisher

The publisher is the only service allowed to hand a rendered video to a social platform. It
consumes `publication.publish.requested` from `orbita.commands.publisher`, acquires a PostgreSQL
lease for the `Publication`, downloads the ready video from object storage, verifies its SHA-256
checksum and calls the selected provider.

PostgreSQL remains the source of truth. A successful, failed or deferred terminal handoff writes
the business state, `ProcessedMessage` and its outbox event in one transaction. Redis is
acknowledged only after that transaction commits. Retryable failures remain pending with bounded
exponential backoff; exhausted or permanent failures are persisted and copied to
`orbita.dead-letter` before acknowledgement. An external processing state, such as TikTok still
processing a direct post, is persisted with the provider publish id and polled without uploading
the video again.

Planning and operator retries are HTTP-idempotent. A replay of `POST /publications/plan` returns
the schedule and metadata already persisted for the same key. Deferred or failed handoffs are
resumed with `POST /publications/{publication_id}/retry`; that endpoint writes a fresh command to
the outbox in the same transaction as the updated publication state. TikTok retries require an
explicit per-publication consent payload and never accept an access token in the request.

## YouTube

YouTube uses user OAuth credentials injected only into the publisher process. The service exchanges
the runtime refresh token for a short-lived access token, creates a resumable upload session and
uploads chunks that are multiples of 256 KiB. Refresh tokens, access tokens and resumable-session
URLs are persisted temporarily inside the PostgreSQL provider checkpoint so an interrupted upload
can query and resume the same session instead of creating a duplicate video. This ephemeral bearer
capability is never returned by the API or included in structured logs, and it is removed from the
publication metadata as soon as the final YouTube video id is committed.

The inserted video carries the adapted title, description, category and hashtags. It is created as
`private`, with `publishAt` set from the planned UTC timestamp,
`selfDeclaredMadeForKids=false` and `containsSyntheticMedia=true`. The persisted result includes
only the video id, watch URL, upload status and non-secret disclosure metadata.

Official references:

- [YouTube resumable uploads](https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol)
- [`videos.insert`](https://developers.google.com/youtube/v3/docs/videos/insert)
- [YouTube OAuth for server-side applications](https://developers.google.com/youtube/v3/guides/auth/server-side-web-apps)

## TikTok

TikTok direct posting uses the Content Posting API; browser automation is deliberately excluded.
Every new upload first queries `creator_info`, then checks that the selected privacy option and
creator still match the consent captured for this exact publication. The publication metadata must
contain:

- `tiktok_consent_granted: true`
- `tiktok_consent_at`: a non-empty timestamp or consent record identifier
- `tiktok_creator_username`: the creator that granted consent
- `tiktok_privacy_level`: one of the current creator privacy options

The provider initializes `FILE_UPLOAD`, uploads sequential chunks and records the `publish_id`.
Chunks use the platform's 5–64 MiB range, except a video smaller than 5 MiB, and the final chunk may
be larger according to TikTok's transfer rules. Status is queried through the API until
`PUBLISH_COMPLETE`; the returned post id/URL is then stored. `is_aigc=true` is always sent.
The first provider call persists `publish_id`, upload URL, chunk plan and confirmed offset before
any media bytes are sent. Retries query that same publish id and resume from the remote offset; the
upload URL is removed after completion.

Unaudited clients may only publish with `SELF_ONLY`. A missing token, missing explicit consent,
changed creator/privacy option or required audit does not trigger an unsafe workaround: the item is
returned to `scheduled`, annotated in `metadata_payload.fallback_queue`, and emits
`publication.deferred` with an operator-action reason.

Official references:

- [Content Posting API overview](https://developers.tiktok.com/doc/content-posting-api-get-started/)
- [Direct Post API](https://developers.tiktok.com/doc/content-posting-api-reference-direct-post)
- [Creator info](https://developers.tiktok.com/doc/content-posting-api-reference-query-creator-info)
- [Media transfer guide](https://developers.tiktok.com/doc/content-posting-api-media-transfer-guide)
- [Post status](https://developers.tiktok.com/doc/content-posting-api-reference-get-video-status)

## Runtime configuration

The credential fields below must come from runtime secret injection. Empty credentials keep the
publisher healthy and route affected publications to the traceable fallback queue.

| Variable | Purpose |
| --- | --- |
| `YOUTUBE_OAUTH_CLIENT_ID` | OAuth client id |
| `YOUTUBE_OAUTH_CLIENT_SECRET` | OAuth client secret |
| `YOUTUBE_OAUTH_REFRESH_TOKEN` | User refresh token with upload permission |
| `YOUTUBE_CATEGORY_ID` | Video category; defaults to technology (`28`) |
| `YOUTUBE_UPLOAD_CHUNK_BYTES` | Resumable chunk size; defaults to 8 MiB |
| `TIKTOK_ACCESS_TOKEN` | Creator user access token with Content Posting scopes |
| `TIKTOK_APP_AUDITED` | Enables non-`SELF_ONLY` choices only after TikTok audit |
| `TIKTOK_UPLOAD_CHUNK_BYTES` | Transfer chunk size; defaults to 10 MiB |

End-to-end publication remains blocked until the owner supplies valid user credentials, completes
the provider authorization flows and, for each TikTok publication, records explicit consent. Public
TikTok posting additionally requires the app audit. Local tests use mocked HTTP transports and make
no provider calls.
