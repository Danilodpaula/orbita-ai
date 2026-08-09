import hashlib
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from packages.domain.enums import Platform
from packages.publication.provider import PublicationDeferredError, PublicationProviderError
from packages.publication.schemas import ProviderPublicationResult, PublicationJob
from packages.publication.tiktok import TIKTOK_MIN_CHUNK_BYTES, TikTokPublicationProvider
from packages.publication.youtube import YOUTUBE_CHUNK_GRANULARITY, YouTubePublicationProvider


def publication_job(
    platform: Platform,
    *,
    metadata: dict[str, object] | None = None,
    existing_external_id: str | None = None,
) -> PublicationJob:
    return PublicationJob(
        publication_id=uuid.uuid4(),
        media_asset_id=uuid.uuid4(),
        platform=platform,
        scheduled_at=datetime(2026, 8, 9, 16, 30, tzinfo=UTC),
        storage_key="publication/video.mp4",
        mime_type="video/mp4",
        checksum_sha256=hashlib.sha256(b"video").hexdigest(),
        title="IA brasileira em movimento",
        description="Contexto factual e revisado.",
        hashtags=("#IA", "#SinalFuturo"),
        ai_disclosure="Produzido com apoio de IA e revisão editorial.",
        duration_seconds=60,
        quality_score=94,
        metadata=metadata or {},
        existing_external_id=existing_external_id,
    )


def with_checkpoint(
    job: PublicationJob,
    result: ProviderPublicationResult,
) -> PublicationJob:
    return replace(
        job,
        existing_external_id=result.external_id,
        metadata={**job.metadata, "provider_result": result.metadata},
    )


def youtube_provider(client: httpx.AsyncClient) -> YouTubePublicationProvider:
    return YouTubePublicationProvider(
        client,
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="refresh-token",
        category_id="28",
        chunk_size=YOUTUBE_CHUNK_GRANULARITY,
    )


@pytest.mark.asyncio
async def test_youtube_initializes_checkpoint_without_uploading_video() -> None:
    video = b"x" * (YOUTUBE_CHUNK_GRANULARITY + 17)
    inserted_resource: dict[str, object] = {}
    methods: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal inserted_resource
        methods.append((request.method, request.url.host))
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "short-lived-token"})
        if request.url.host == "www.googleapis.com" and request.method == "POST":
            inserted_resource = json.loads(request.content)
            return httpx.Response(
                200,
                headers={"Location": "https://upload.example/youtube-session"},
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        job = publication_job(Platform.YOUTUBE)
        result = await youtube_provider(client).publish(job, video)

    status = inserted_resource["status"]
    snippet = inserted_resource["snippet"]
    assert isinstance(status, dict)
    assert isinstance(snippet, dict)
    assert status == {
        "privacyStatus": "private",
        "publishAt": "2026-08-09T16:30:00Z",
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": True,
        "embeddable": True,
        "license": "youtube",
    }
    assert snippet["categoryId"] == "28"
    assert snippet["tags"] == ["IA", "SinalFuturo"]
    assert methods == [
        ("POST", "oauth2.googleapis.com"),
        ("POST", "www.googleapis.com"),
    ]
    assert result.completed is False
    assert result.provider_status == "UPLOAD_SESSION_INITIALIZED"
    assert result.metadata["upload_url"] == "https://upload.example/youtube-session"
    assert result.metadata["video_size"] == len(video)
    assert result.metadata["uploaded_bytes"] == 0


@pytest.mark.asyncio
async def test_youtube_retry_queries_remote_offset_and_resumes_without_new_init() -> None:
    video = b"x" * (YOUTUBE_CHUNK_GRANULARITY * 2 + 17)
    upload_ranges: list[str] = []
    init_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal init_calls
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "short-lived-token"})
        if request.url.host == "www.googleapis.com":
            init_calls += 1
            return httpx.Response(
                200,
                headers={"Location": "https://upload.example/youtube-session"},
            )
        if request.url.host != "upload.example":
            raise AssertionError(f"unexpected request: {request.method} {request.url}")
        content_range = request.headers["Content-Range"]
        upload_ranges.append(content_range)
        if content_range.startswith("bytes */"):
            return httpx.Response(
                308,
                headers={"Range": f"bytes=0-{YOUTUBE_CHUNK_GRANULARITY - 1}"},
            )
        if len(upload_ranges) == 2:
            return httpx.Response(
                308,
                headers={"Range": f"bytes=0-{YOUTUBE_CHUNK_GRANULARITY * 2 - 1}"},
            )
        return httpx.Response(
            201,
            json={"id": "youtube-video-id", "status": {"uploadStatus": "uploaded"}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = youtube_provider(client)
        initial_job = publication_job(Platform.YOUTUBE)
        initialized = await provider.publish(initial_job, video)
        completed = await provider.publish(with_checkpoint(initial_job, initialized), video)

    assert init_calls == 1
    assert upload_ranges == [
        f"bytes */{len(video)}",
        (f"bytes {YOUTUBE_CHUNK_GRANULARITY}-{YOUTUBE_CHUNK_GRANULARITY * 2 - 1}/{len(video)}"),
        f"bytes {YOUTUBE_CHUNK_GRANULARITY * 2}-{len(video) - 1}/{len(video)}",
    ]
    assert completed.completed is True
    assert completed.external_id == "youtube-video-id"
    assert completed.external_url.endswith("youtube-video-id")
    assert "upload_url" not in completed.metadata


@pytest.mark.asyncio
async def test_youtube_crash_after_upload_completes_from_status_without_reupload() -> None:
    video = b"video"
    upload_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "short-lived-token"})
        if request.url.host == "upload.example":
            upload_requests.append(request)
            return httpx.Response(
                200,
                json={"id": "already-uploaded-id", "status": {"uploadStatus": "uploaded"}},
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    checkpoint = ProviderPublicationResult(
        external_id="youtube-upload:publication-id",
        external_url="https://studio.youtube.com/",
        provider_status="UPLOAD_SESSION_INITIALIZED",
        completed=False,
        metadata={
            "publish_id": "youtube-upload:publication-id",
            "upload_url": "https://upload.example/youtube-session",
            "uploaded_bytes": 0,
            "video_size": len(video),
        },
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await youtube_provider(client).publish(
            with_checkpoint(publication_job(Platform.YOUTUBE), checkpoint),
            video,
        )

    assert len(upload_requests) == 1
    assert upload_requests[0].headers["Content-Range"] == f"bytes */{len(video)}"
    assert upload_requests[0].content == b""
    assert result.completed is True
    assert result.external_id == "already-uploaded-id"
    assert "upload_url" not in result.metadata


@pytest.mark.asyncio
async def test_youtube_transport_errors_are_sanitized() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("signed-session-secret", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(PublicationProviderError) as caught:
            await youtube_provider(client).publish(publication_job(Platform.YOUTUBE), b"video")

    assert caught.value.code == "youtube_transport_error"
    assert "secret" not in str(caught.value)


def tiktok_consent(*, privacy_level: str = "SELF_ONLY") -> dict[str, object]:
    return {
        "tiktok_consent_granted": True,
        "tiktok_consent_at": "2026-08-08T15:00:00Z",
        "tiktok_creator_username": "sinalfuturo",
        "tiktok_privacy_level": privacy_level,
    }


def tiktok_status(
    status: str,
    *,
    uploaded_bytes: int,
    post_id: str | None = None,
) -> httpx.Response:
    data: dict[str, object] = {
        "status": status,
        "uploaded_bytes": uploaded_bytes,
    }
    if post_id:
        data["publicaly_available_post_id"] = [post_id]
    return httpx.Response(
        200,
        json={"data": data, "error": {"code": "ok", "message": ""}},
    )


def tiktok_checkpoint(video: bytes) -> ProviderPublicationResult:
    return ProviderPublicationResult(
        external_id="publish-id",
        external_url="https://www.tiktok.com/@sinalfuturo",
        provider_status="UPLOAD_INITIALIZED",
        completed=False,
        metadata={
            "publish_id": "publish-id",
            "upload_url": "https://upload.example/tiktok-session",
            "video_size": len(video),
            "chunk_size": TIKTOK_MIN_CHUNK_BYTES,
            "total_chunk_count": 2,
            "uploaded_bytes": 0,
            "creator_username": "sinalfuturo",
            "privacy_level": "SELF_ONLY",
            "app_audited": False,
            "is_aigc": True,
        },
    )


@pytest.mark.asyncio
async def test_tiktok_initializes_checkpoint_without_uploading_video() -> None:
    video = b"v" * (TIKTOK_MIN_CHUNK_BYTES * 2 + 31)
    paths: list[str] = []
    initialization: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal initialization
        paths.append(request.url.path)
        if request.url.path.endswith("creator_info/query/"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "creator_username": "sinalfuturo",
                        "privacy_level_options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"],
                        "comment_disabled": False,
                        "duet_disabled": False,
                        "stitch_disabled": False,
                        "max_video_post_duration_sec": 300,
                    },
                    "error": {"code": "ok", "message": ""},
                },
            )
        if request.url.path.endswith("video/init/"):
            initialization = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "data": {
                        "publish_id": "publish-id",
                        "upload_url": "https://upload.example/tiktok-session",
                    },
                    "error": {"code": "ok", "message": ""},
                },
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TikTokPublicationProvider(
            client,
            access_token="runtime-access-token",
            app_audited=False,
            chunk_size=TIKTOK_MIN_CHUNK_BYTES,
        ).publish(publication_job(Platform.TIKTOK, metadata=tiktok_consent()), video)

    post_info = initialization["post_info"]
    source_info = initialization["source_info"]
    assert isinstance(post_info, dict)
    assert isinstance(source_info, dict)
    assert post_info["privacy_level"] == "SELF_ONLY"
    assert post_info["is_aigc"] is True
    assert source_info == {
        "source": "FILE_UPLOAD",
        "video_size": len(video),
        "chunk_size": TIKTOK_MIN_CHUNK_BYTES,
        "total_chunk_count": 2,
    }
    assert paths == [
        "/v2/post/publish/creator_info/query/",
        "/v2/post/publish/video/init/",
    ]
    assert result.completed is False
    assert result.external_id == "publish-id"
    assert result.metadata["upload_url"] == "https://upload.example/tiktok-session"
    assert result.metadata["uploaded_bytes"] == 0


@pytest.mark.asyncio
async def test_tiktok_retry_queries_offset_and_resumes_without_new_init() -> None:
    video = b"v" * (TIKTOK_MIN_CHUNK_BYTES * 2 + 31)
    status_calls = 0
    upload_ranges: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal status_calls
        if request.url.path.endswith("status/fetch/"):
            status_calls += 1
            if status_calls == 1:
                return tiktok_status(
                    "PROCESSING_UPLOAD",
                    uploaded_bytes=TIKTOK_MIN_CHUNK_BYTES,
                )
            return tiktok_status(
                "PUBLISH_COMPLETE",
                uploaded_bytes=len(video),
                post_id="post-id",
            )
        if request.url.host == "upload.example":
            upload_ranges.append(request.headers["Content-Range"])
            return httpx.Response(201)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    initial_job = publication_job(Platform.TIKTOK, metadata=tiktok_consent())
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TikTokPublicationProvider(
            client,
            access_token="runtime-access-token",
            app_audited=False,
            chunk_size=TIKTOK_MIN_CHUNK_BYTES,
        ).publish(with_checkpoint(initial_job, tiktok_checkpoint(video)), video)

    assert status_calls == 2
    assert upload_ranges == [f"bytes {TIKTOK_MIN_CHUNK_BYTES}-{len(video) - 1}/{len(video)}"]
    assert result.completed is True
    assert result.external_id == "post-id"
    assert result.external_url.endswith("/video/post-id")
    assert "upload_url" not in result.metadata


@pytest.mark.asyncio
async def test_tiktok_crash_after_upload_completes_from_status_without_reupload() -> None:
    video = b"v" * (TIKTOK_MIN_CHUNK_BYTES * 2 + 31)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("status/fetch/"):
            return tiktok_status(
                "PUBLISH_COMPLETE",
                uploaded_bytes=len(video),
                post_id="post-id",
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    initial_job = publication_job(Platform.TIKTOK, metadata=tiktok_consent())
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TikTokPublicationProvider(
            client,
            access_token="runtime-access-token",
            app_audited=False,
            chunk_size=TIKTOK_MIN_CHUNK_BYTES,
        ).publish(with_checkpoint(initial_job, tiktok_checkpoint(video)), video)

    assert len(requests) == 1
    assert requests[0].url.path.endswith("status/fetch/")
    assert result.completed is True
    assert result.external_id == "post-id"
    assert "upload_url" not in result.metadata


@pytest.mark.asyncio
async def test_tiktok_missing_consent_defers_without_network_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = TikTokPublicationProvider(
            client,
            access_token="runtime-access-token",
            app_audited=False,
        )
        with pytest.raises(PublicationDeferredError) as caught:
            await provider.publish(publication_job(Platform.TIKTOK), b"video")

    assert caught.value.reason_code == "tiktok_explicit_consent_required"


@pytest.mark.asyncio
async def test_tiktok_unaudited_public_post_is_deferred_before_init() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "data": {
                    "creator_username": "sinalfuturo",
                    "privacy_level_options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"],
                    "comment_disabled": False,
                    "duet_disabled": False,
                    "stitch_disabled": False,
                    "max_video_post_duration_sec": 300,
                },
                "error": {"code": "ok", "message": ""},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = TikTokPublicationProvider(
            client,
            access_token="runtime-access-token",
            app_audited=False,
        )
        with pytest.raises(PublicationDeferredError) as caught:
            await provider.publish(
                publication_job(
                    Platform.TIKTOK,
                    metadata=tiktok_consent(privacy_level="PUBLIC_TO_EVERYONE"),
                ),
                b"video",
            )

    assert caught.value.reason_code == "tiktok_audit_required"
    assert paths == ["/v2/post/publish/creator_info/query/"]
