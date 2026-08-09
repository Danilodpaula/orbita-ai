from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

import httpx

from packages.domain.enums import Platform
from packages.publication.provider import PublicationDeferredError, PublicationProviderError
from packages.publication.schemas import ProviderPublicationResult, PublicationJob

TIKTOK_API_BASE = "https://open.tiktokapis.com"
TIKTOK_CREATOR_INFO_PATH = "/v2/post/publish/creator_info/query/"
TIKTOK_DIRECT_POST_PATH = "/v2/post/publish/video/init/"
TIKTOK_STATUS_PATH = "/v2/post/publish/status/fetch/"
TIKTOK_MIN_CHUNK_BYTES = 5 * 1024 * 1024
TIKTOK_MAX_CHUNK_BYTES = 64 * 1024 * 1024
TIKTOK_MAX_CHUNKS = 1_000


def _json_mapping(response: httpx.Response) -> Mapping[str, object]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return cast(Mapping[str, object], payload) if isinstance(payload, dict) else {}


def _retryable_status(status_code: int) -> bool:
    return status_code in {408, 409, 425, 429} or status_code >= 500


def _integer(value: object, *, default: int = 0) -> int:
    if not isinstance(value, (int, float, str)):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _api_payload(response: httpx.Response, operation: str) -> Mapping[str, object]:
    payload = _json_mapping(response)
    raw_error = payload.get("error")
    error: Mapping[str, object] = (
        cast(Mapping[str, object], raw_error) if isinstance(raw_error, dict) else {}
    )
    error_code = str(error.get("code") or "")
    if response.status_code >= 400 or (error_code and error_code != "ok"):
        code = error_code or f"http_{response.status_code}"
        message = str(error.get("message") or f"TikTok {operation} request failed")
        raise PublicationProviderError(
            f"tiktok_{operation}_{code}"[:120],
            message,
            retryable=_retryable_status(response.status_code),
            status_code=response.status_code,
        )
    raw_data = payload.get("data")
    if not isinstance(raw_data, dict):
        raise PublicationProviderError(
            f"tiktok_{operation}_missing_data",
            f"TikTok {operation} response did not contain data",
            retryable=True,
        )
    return cast(Mapping[str, object], raw_data)


@dataclass(frozen=True, slots=True)
class TikTokCreatorInfo:
    username: str
    privacy_options: tuple[str, ...]
    comment_disabled: bool
    duet_disabled: bool
    stitch_disabled: bool
    maximum_duration_seconds: int


class TikTokPublicationProvider:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        access_token: str,
        app_audited: bool,
        chunk_size: int = 10 * 1024 * 1024,
    ) -> None:
        if not access_token:
            raise ValueError("TikTok user access token is required")
        if not TIKTOK_MIN_CHUNK_BYTES <= chunk_size <= TIKTOK_MAX_CHUNK_BYTES:
            raise ValueError("TikTok chunk size must be between 5 MiB and 64 MiB")
        self._client = client
        self._access_token = access_token
        self._app_audited = app_audited
        self._chunk_size = chunk_size

    @property
    def platform(self) -> Platform:
        return Platform.TIKTOK

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }

    async def _creator_info(self) -> TikTokCreatorInfo:
        response = await self._client.post(
            f"{TIKTOK_API_BASE}{TIKTOK_CREATOR_INFO_PATH}",
            headers=self._headers,
        )
        data = _api_payload(response, "creator_info")
        raw_options = data.get("privacy_level_options")
        options = (
            tuple(str(item) for item in cast(list[object], raw_options))
            if isinstance(raw_options, list)
            else ()
        )
        username = str(data.get("creator_username") or "")
        maximum_duration = _integer(data.get("max_video_post_duration_sec"))
        if not username or not options or maximum_duration <= 0:
            raise PublicationProviderError(
                "tiktok_creator_info_incomplete",
                "TikTok creator information is incomplete",
                retryable=True,
            )
        return TikTokCreatorInfo(
            username=username,
            privacy_options=options,
            comment_disabled=bool(data.get("comment_disabled", False)),
            duet_disabled=bool(data.get("duet_disabled", False)),
            stitch_disabled=bool(data.get("stitch_disabled", False)),
            maximum_duration_seconds=maximum_duration,
        )

    def _consent(self, job: PublicationJob) -> tuple[str, str]:
        consent_granted = job.metadata.get("tiktok_consent_granted") is True
        consent_at = job.metadata.get("tiktok_consent_at")
        privacy_level = job.metadata.get("tiktok_privacy_level")
        creator_username = job.metadata.get("tiktok_creator_username")
        if (
            not consent_granted
            or not isinstance(consent_at, str)
            or not consent_at.strip()
            or not isinstance(privacy_level, str)
            or not privacy_level
            or not isinstance(creator_username, str)
            or not creator_username
        ):
            raise PublicationDeferredError(
                "tiktok_explicit_consent_required",
                "TikTok direct post requires per-publication consent, creator and privacy choice",
            )
        return privacy_level, creator_username.lstrip("@")

    def _chunk_plan(self, video_size: int) -> tuple[int, int]:
        if video_size <= 0:
            raise PublicationProviderError(
                "tiktok_empty_video",
                "TikTok upload cannot send an empty video",
                retryable=False,
            )
        if video_size < TIKTOK_MIN_CHUNK_BYTES:
            return video_size, 1
        chunk_size = min(self._chunk_size, video_size)
        if video_size > TIKTOK_MAX_CHUNK_BYTES and video_size // chunk_size < 2:
            chunk_size = video_size // 2
        total_chunks = max(1, video_size // chunk_size)
        if total_chunks > TIKTOK_MAX_CHUNKS:
            raise PublicationProviderError(
                "tiktok_video_requires_too_many_chunks",
                "TikTok upload exceeds the maximum chunk count",
                retryable=False,
            )
        return chunk_size, total_chunks

    async def _status(
        self,
        publish_id: str,
        *,
        creator_username: str,
    ) -> ProviderPublicationResult:
        response = await self._client.post(
            f"{TIKTOK_API_BASE}{TIKTOK_STATUS_PATH}",
            headers=self._headers,
            json={"publish_id": publish_id},
        )
        data = _api_payload(response, "status")
        status = str(data.get("status") or "UNKNOWN")
        raw_post_ids = data.get("publicaly_available_post_id")
        post_ids = (
            tuple(str(item) for item in cast(list[object], raw_post_ids))
            if isinstance(raw_post_ids, list)
            else ()
        )
        if status == "FAILED":
            reason = str(data.get("fail_reason") or "unknown")
            raise PublicationProviderError(
                f"tiktok_publish_failed_{reason}"[:120],
                f"TikTok publication failed: {reason}",
                retryable=False,
            )
        completed = status == "PUBLISH_COMPLETE"
        external_id = post_ids[0] if post_ids else publish_id
        profile_url = f"https://www.tiktok.com/@{creator_username}"
        external_url = f"{profile_url}/video/{post_ids[0]}" if post_ids else profile_url
        metadata: dict[str, object] = {
            "publish_id": publish_id,
            "creator_username": creator_username,
            "uploaded_bytes": _integer(data.get("uploaded_bytes")),
        }
        return ProviderPublicationResult(
            external_id=external_id,
            external_url=external_url,
            provider_status=status,
            completed=completed,
            metadata=metadata,
        )

    async def publish(self, job: PublicationJob, video: bytes) -> ProviderPublicationResult:
        try:
            return await self._publish(job, video)
        except httpx.RequestError as exc:
            raise PublicationProviderError(
                "tiktok_transport_error",
                "TikTok request failed before receiving a response",
                retryable=True,
            ) from exc

    @staticmethod
    def _provider_checkpoint(job: PublicationJob) -> Mapping[str, object]:
        raw_result = job.metadata.get("provider_result")
        return cast(Mapping[str, object], raw_result) if isinstance(raw_result, dict) else {}

    def _completed_status(
        self,
        result: ProviderPublicationResult,
        *,
        privacy_level: str,
    ) -> ProviderPublicationResult:
        return ProviderPublicationResult(
            external_id=result.external_id,
            external_url=result.external_url,
            provider_status=result.provider_status,
            completed=True,
            metadata={
                **result.metadata,
                "privacy_level": privacy_level,
                "app_audited": self._app_audited,
                "is_aigc": True,
            },
        )

    def _pending_status(
        self,
        result: ProviderPublicationResult,
        *,
        upload_url: str,
        video_size: int,
        chunk_size: int,
        total_chunks: int,
        uploaded_bytes: int,
        privacy_level: str,
    ) -> ProviderPublicationResult:
        return ProviderPublicationResult(
            external_id=result.external_id,
            external_url=result.external_url,
            provider_status=result.provider_status,
            completed=False,
            metadata={
                **result.metadata,
                "publish_id": result.metadata.get("publish_id", result.external_id),
                "upload_url": upload_url,
                "video_size": video_size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunks,
                "uploaded_bytes": uploaded_bytes,
                "privacy_level": privacy_level,
                "app_audited": self._app_audited,
                "is_aigc": True,
            },
        )

    def _resume_checkpoint(
        self,
        job: PublicationJob,
        *,
        video_size: int,
    ) -> tuple[str, int, int, int]:
        checkpoint = self._provider_checkpoint(job)
        checkpoint_publish_id = checkpoint.get("publish_id")
        if (
            isinstance(checkpoint_publish_id, str)
            and checkpoint_publish_id != job.existing_external_id
        ):
            raise PublicationProviderError(
                "tiktok_checkpoint_id_mismatch",
                "TikTok upload checkpoint does not match the persisted publish id",
                retryable=False,
            )
        upload_url = checkpoint.get("upload_url")
        if not isinstance(upload_url, str) or not upload_url:
            raise PublicationProviderError(
                "tiktok_upload_checkpoint_missing",
                "TikTok upload checkpoint is missing its upload URL",
                retryable=False,
            )
        checkpoint_video_size = _integer(checkpoint.get("video_size"), default=-1)
        chunk_size = _integer(checkpoint.get("chunk_size"))
        total_chunks = _integer(checkpoint.get("total_chunk_count"))
        uploaded_bytes = _integer(checkpoint.get("uploaded_bytes"))
        if checkpoint_video_size != video_size:
            raise PublicationProviderError(
                "tiktok_upload_checkpoint_size_mismatch",
                "TikTok upload checkpoint belongs to a different video size",
                retryable=False,
            )
        if chunk_size <= 0 or total_chunks <= 0 or total_chunks > TIKTOK_MAX_CHUNKS:
            raise PublicationProviderError(
                "tiktok_upload_checkpoint_invalid",
                "TikTok upload checkpoint contains an invalid chunk plan",
                retryable=False,
            )
        return upload_url, chunk_size, total_chunks, uploaded_bytes

    async def _publish(self, job: PublicationJob, video: bytes) -> ProviderPublicationResult:
        privacy_level, consent_creator = self._consent(job)
        if job.existing_external_id:
            remote_status = await self._status(
                job.existing_external_id,
                creator_username=consent_creator,
            )
            if remote_status.completed:
                return self._completed_status(remote_status, privacy_level=privacy_level)
            upload_url, chunk_size, total_chunks, persisted_uploaded_bytes = (
                self._resume_checkpoint(job, video_size=len(video))
            )
            remote_uploaded_bytes = _integer(remote_status.metadata.get("uploaded_bytes"))
            uploaded_bytes = max(persisted_uploaded_bytes, remote_uploaded_bytes)
            if uploaded_bytes > len(video):
                raise PublicationProviderError(
                    "tiktok_upload_checkpoint_exceeds_video",
                    "TikTok upload checkpoint exceeds the video size",
                    retryable=False,
                )
            if uploaded_bytes < len(video):
                if uploaded_bytes % chunk_size:
                    raise PublicationProviderError(
                        "tiktok_upload_checkpoint_not_on_chunk_boundary",
                        "TikTok upload checkpoint is not on a chunk boundary",
                        retryable=True,
                    )
                first_chunk = uploaded_bytes // chunk_size
                for index in range(first_chunk, total_chunks):
                    start = index * chunk_size
                    end = len(video) if index == total_chunks - 1 else start + chunk_size
                    chunk = video[start:end]
                    response = await self._client.put(
                        upload_url,
                        headers={
                            "Content-Type": job.mime_type,
                            "Content-Length": str(len(chunk)),
                            "Content-Range": f"bytes {start}-{end - 1}/{len(video)}",
                        },
                        content=chunk,
                    )
                    expected_status = 201 if index == total_chunks - 1 else 206
                    if response.status_code != expected_status:
                        if response.status_code >= 400:
                            raise PublicationProviderError(
                                f"tiktok_upload_http_{response.status_code}",
                                "TikTok media chunk upload failed",
                                retryable=_retryable_status(response.status_code),
                                status_code=response.status_code,
                            )
                        raise PublicationProviderError(
                            "tiktok_upload_unexpected_status",
                            "TikTok media chunk upload returned an unexpected status",
                            retryable=True,
                            status_code=response.status_code,
                        )
                uploaded_bytes = len(video)
                remote_status = await self._status(
                    job.existing_external_id,
                    creator_username=consent_creator,
                )
                if remote_status.completed:
                    return self._completed_status(remote_status, privacy_level=privacy_level)
            return self._pending_status(
                remote_status,
                upload_url=upload_url,
                video_size=len(video),
                chunk_size=chunk_size,
                total_chunks=total_chunks,
                uploaded_bytes=max(
                    uploaded_bytes,
                    _integer(remote_status.metadata.get("uploaded_bytes")),
                ),
                privacy_level=privacy_level,
            )

        creator = await self._creator_info()
        if creator.username.lstrip("@") != consent_creator:
            raise PublicationDeferredError(
                "tiktok_creator_changed",
                "TikTok creator differs from the account that granted publication consent",
            )
        if privacy_level not in creator.privacy_options:
            raise PublicationDeferredError(
                "tiktok_privacy_option_unavailable",
                "TikTok creator no longer offers the consented privacy level",
            )
        if not self._app_audited and privacy_level != "SELF_ONLY":
            raise PublicationDeferredError(
                "tiktok_audit_required",
                "Unaudited TikTok clients may only direct-post with SELF_ONLY visibility",
            )
        if job.duration_seconds > creator.maximum_duration_seconds:
            raise PublicationDeferredError(
                "tiktok_video_too_long",
                "Video exceeds the creator account's current TikTok duration limit",
            )

        chunk_size, total_chunks = self._chunk_plan(len(video))
        caption = f"{job.title}\n\n{job.description}\n\n{' '.join(job.hashtags)}"[:2_200]
        initialization = await self._client.post(
            f"{TIKTOK_API_BASE}{TIKTOK_DIRECT_POST_PATH}",
            headers=self._headers,
            json={
                "post_info": {
                    "title": caption,
                    "privacy_level": privacy_level,
                    "disable_duet": bool(
                        creator.duet_disabled or job.metadata.get("tiktok_disable_duet", False)
                    ),
                    "disable_comment": bool(
                        creator.comment_disabled
                        or job.metadata.get("tiktok_disable_comment", False)
                    ),
                    "disable_stitch": bool(
                        creator.stitch_disabled or job.metadata.get("tiktok_disable_stitch", False)
                    ),
                    "video_cover_timestamp_ms": 1_000,
                    "brand_content_toggle": False,
                    "brand_organic_toggle": False,
                    "is_aigc": True,
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": len(video),
                    "chunk_size": chunk_size,
                    "total_chunk_count": total_chunks,
                },
            },
        )
        init_data = _api_payload(initialization, "init")
        publish_id = init_data.get("publish_id")
        upload_url = init_data.get("upload_url")
        if not isinstance(publish_id, str) or not publish_id:
            raise PublicationProviderError(
                "tiktok_publish_id_missing",
                "TikTok initialization did not return a publish id",
                retryable=True,
            )
        if not isinstance(upload_url, str) or not upload_url:
            raise PublicationProviderError(
                "tiktok_upload_url_missing",
                "TikTok initialization did not return an upload URL",
                retryable=True,
            )

        profile_url = f"https://www.tiktok.com/@{creator.username.lstrip('@')}"
        return self._pending_status(
            ProviderPublicationResult(
                external_id=publish_id,
                external_url=profile_url,
                provider_status="UPLOAD_INITIALIZED",
                completed=False,
                metadata={
                    "publish_id": publish_id,
                    "creator_username": creator.username.lstrip("@"),
                },
            ),
            upload_url=upload_url,
            video_size=len(video),
            chunk_size=chunk_size,
            total_chunks=total_chunks,
            uploaded_bytes=0,
            privacy_level=privacy_level,
        )
