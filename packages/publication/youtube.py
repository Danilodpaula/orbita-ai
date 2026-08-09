from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC
from typing import cast

import httpx

from packages.domain.enums import Platform
from packages.publication.provider import PublicationProviderError
from packages.publication.schemas import ProviderPublicationResult, PublicationJob

YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_WATCH_URL = "https://www.youtube.com/watch?v="
YOUTUBE_STUDIO_URL = "https://studio.youtube.com/"
YOUTUBE_CHUNK_GRANULARITY = 256 * 1024


def _json_mapping(response: httpx.Response) -> Mapping[str, object]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return cast(Mapping[str, object], payload) if isinstance(payload, dict) else {}


def _error_details(response: httpx.Response, prefix: str) -> tuple[str, str]:
    payload = _json_mapping(response)
    raw_error = payload.get("error")
    if isinstance(raw_error, str):
        return f"{prefix}_{raw_error}"[:120], raw_error[:500]
    if isinstance(raw_error, dict):
        error = cast(Mapping[str, object], raw_error)
        message = str(error.get("message") or prefix)
        reasons = error.get("errors")
        if isinstance(reasons, list) and reasons and isinstance(reasons[0], dict):
            reason = str(cast(Mapping[str, object], reasons[0]).get("reason") or prefix)
        else:
            reason = str(error.get("status") or prefix)
        return f"{prefix}_{reason.casefold()}"[:120], message[:500]
    return f"{prefix}_http_{response.status_code}", f"{prefix} request failed"


def _raise_http_error(response: httpx.Response, prefix: str) -> None:
    code, message = _error_details(response, prefix)
    retryable = response.status_code in {408, 409, 425, 429} or response.status_code >= 500
    raise PublicationProviderError(
        code,
        message,
        retryable=retryable,
        status_code=response.status_code,
    )


class YouTubePublicationProvider:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        category_id: str = "28",
        chunk_size: int = 8 * 1024 * 1024,
    ) -> None:
        if not client_id or not client_secret or not refresh_token:
            raise ValueError("complete YouTube OAuth refresh credentials are required")
        if chunk_size < YOUTUBE_CHUNK_GRANULARITY or chunk_size % YOUTUBE_CHUNK_GRANULARITY:
            raise ValueError("YouTube upload chunk size must be a positive multiple of 256 KiB")
        self._client = client
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._category_id = category_id
        self._chunk_size = chunk_size

    @property
    def platform(self) -> Platform:
        return Platform.YOUTUBE

    async def _access_token(self) -> str:
        response = await self._client.post(
            YOUTUBE_TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if response.status_code >= 400:
            _raise_http_error(response, "youtube_oauth")
        token = _json_mapping(response).get("access_token")
        if not isinstance(token, str) or not token:
            raise PublicationProviderError(
                "youtube_oauth_missing_access_token",
                "YouTube OAuth refresh response did not contain an access token",
                retryable=False,
            )
        return token

    def _resource(self, job: PublicationJob) -> dict[str, object]:
        if job.scheduled_at.tzinfo is None:
            raise PublicationProviderError(
                "youtube_schedule_timezone_missing",
                "YouTube publishAt must be timezone-aware",
                retryable=False,
            )
        hashtags = " ".join(job.hashtags)
        description = job.description.rstrip()
        if hashtags:
            description = f"{description}\n\n{hashtags}"[:5_000]
        publish_at = job.scheduled_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return {
            "snippet": {
                "title": job.title[:100],
                "description": description,
                "tags": [tag.lstrip("#") for tag in job.hashtags if tag.lstrip("#")],
                "categoryId": self._category_id,
                "defaultLanguage": "pt-BR",
                "defaultAudioLanguage": "pt-BR",
            },
            "status": {
                "privacyStatus": "private",
                "publishAt": publish_at,
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": True,
                "embeddable": True,
                "license": "youtube",
            },
        }

    async def publish(self, job: PublicationJob, video: bytes) -> ProviderPublicationResult:
        try:
            return await self._publish(job, video)
        except httpx.RequestError as exc:
            raise PublicationProviderError(
                "youtube_transport_error",
                "YouTube request failed before receiving a response",
                retryable=True,
            ) from exc

    def _checkpoint(self, job: PublicationJob, *, video_size: int) -> str:
        raw_result = job.metadata.get("provider_result")
        result: Mapping[str, object] = (
            cast(Mapping[str, object], raw_result) if isinstance(raw_result, dict) else {}
        )
        checkpoint_id = result.get("publish_id")
        if isinstance(checkpoint_id, str) and checkpoint_id != job.existing_external_id:
            raise PublicationProviderError(
                "youtube_checkpoint_id_mismatch",
                "YouTube upload checkpoint does not match the persisted publication id",
                retryable=False,
            )
        upload_url = result.get("upload_url")
        if not isinstance(upload_url, str) or not upload_url:
            raise PublicationProviderError(
                "youtube_upload_checkpoint_missing",
                "YouTube resumable upload checkpoint is missing its session URL",
                retryable=False,
            )
        if result.get("video_size") != video_size:
            raise PublicationProviderError(
                "youtube_upload_checkpoint_size_mismatch",
                "YouTube upload checkpoint belongs to a different video size",
                retryable=False,
            )
        return upload_url

    @staticmethod
    def _acknowledged_offset(response: httpx.Response, *, default: int) -> int:
        uploaded_range = response.headers.get("Range", "")
        if "-" not in uploaded_range:
            return default
        try:
            return int(uploaded_range.rsplit("-", 1)[1]) + 1
        except ValueError:
            return default

    def _completed_result(
        self,
        response: httpx.Response,
        resource: Mapping[str, object],
    ) -> ProviderPublicationResult:
        payload = _json_mapping(response)
        video_id = payload.get("id")
        if not isinstance(video_id, str) or not video_id:
            raise PublicationProviderError(
                "youtube_video_id_missing",
                "YouTube upload response did not contain a video id",
                retryable=True,
            )
        raw_status = payload.get("status")
        status: Mapping[str, object] = (
            cast(Mapping[str, object], raw_status) if isinstance(raw_status, dict) else {}
        )
        provider_status = str(
            status.get("uploadStatus") or status.get("privacyStatus") or "uploaded"
        )
        publish_at = cast(Mapping[str, object], resource["status"])["publishAt"]
        return ProviderPublicationResult(
            external_id=video_id,
            external_url=f"{YOUTUBE_WATCH_URL}{video_id}",
            provider_status=provider_status,
            completed=True,
            metadata={
                "privacy_status": "private",
                "publish_at": publish_at,
                "category_id": self._category_id,
                "self_declared_made_for_kids": False,
                "contains_synthetic_media": True,
            },
        )

    async def _publish(self, job: PublicationJob, video: bytes) -> ProviderPublicationResult:
        if not video:
            raise PublicationProviderError(
                "youtube_empty_video",
                "YouTube upload cannot send an empty video",
                retryable=False,
            )
        access_token = await self._access_token()
        resource = self._resource(job)
        authorization = {"Authorization": f"Bearer {access_token}"}
        if job.existing_external_id is None:
            initiation = await self._client.post(
                YOUTUBE_UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    **authorization,
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(len(video)),
                    "X-Upload-Content-Type": job.mime_type,
                },
                json=resource,
            )
            if initiation.status_code >= 400:
                _raise_http_error(initiation, "youtube_upload_init")
            upload_url = initiation.headers.get("Location")
            if not upload_url:
                raise PublicationProviderError(
                    "youtube_upload_location_missing",
                    "YouTube resumable upload did not return a session location",
                    retryable=True,
                )
            checkpoint_id = f"youtube-upload:{job.publication_id}"
            return ProviderPublicationResult(
                external_id=checkpoint_id,
                external_url=YOUTUBE_STUDIO_URL,
                provider_status="UPLOAD_SESSION_INITIALIZED",
                completed=False,
                metadata={
                    "publish_id": checkpoint_id,
                    "upload_url": upload_url,
                    "uploaded_bytes": 0,
                    "video_size": len(video),
                },
            )

        upload_url = self._checkpoint(job, video_size=len(video))
        status_response = await self._client.put(
            upload_url,
            headers={
                **authorization,
                "Content-Length": "0",
                "Content-Range": f"bytes */{len(video)}",
            },
            content=b"",
        )
        if status_response.status_code in {200, 201}:
            return self._completed_result(status_response, resource)
        if status_response.status_code != 308:
            _raise_http_error(status_response, "youtube_upload_status")
        offset = self._acknowledged_offset(status_response, default=0)
        if offset > len(video):
            raise PublicationProviderError(
                "youtube_upload_checkpoint_invalid",
                "YouTube upload checkpoint exceeds the video size",
                retryable=False,
            )
        final_response: httpx.Response | None = None
        while offset < len(video):
            end = min(offset + self._chunk_size, len(video))
            chunk = video[offset:end]
            response = await self._client.put(
                upload_url,
                headers={
                    **authorization,
                    "Content-Type": job.mime_type,
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end - 1}/{len(video)}",
                },
                content=chunk,
            )
            if response.status_code == 308:
                acknowledged = self._acknowledged_offset(response, default=offset)
                if acknowledged <= offset:
                    raise PublicationProviderError(
                        "youtube_upload_no_progress",
                        "YouTube resumable upload did not advance",
                        retryable=True,
                    )
                offset = acknowledged
                continue
            if response.status_code >= 400:
                _raise_http_error(response, "youtube_upload")
            final_response = response
            offset = end

        if final_response is None:
            raise PublicationProviderError(
                "youtube_upload_incomplete",
                "YouTube resumable upload did not return a final resource",
                retryable=True,
            )
        return self._completed_result(final_response, resource)
