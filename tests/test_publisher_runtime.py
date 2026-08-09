import hashlib
import uuid
from datetime import UTC, datetime

import pytest

from packages.contracts.messages import (
    MessageEnvelope,
    MessageType,
    PublicationPublishRequested,
)
from packages.domain.enums import Platform
from packages.publication.execution import PublicationExecutionService
from packages.publication.provider import PublicationProcessingError, PublicationProviderError
from packages.publication.schemas import (
    ProviderPublicationResult,
    PublicationExecutionResult,
    PublicationJob,
)
from packages.runtime.publisher import (
    PUBLISHER_COMMAND_STREAM,
    _finalize_failure,
    command_batches,
    handle_command,
)
from packages.runtime.streams import MESSAGE_FIELD


def command(platform: Platform = Platform.YOUTUBE):
    publication_id = uuid.uuid4()
    media_asset_id = uuid.uuid4()
    return MessageEnvelope[PublicationPublishRequested](
        message_type=MessageType.PUBLICATION_PUBLISH_REQUESTED,
        producer="test",
        idempotency_key=f"publish:{publication_id}",
        payload=PublicationPublishRequested(
            publication_id=publication_id,
            media_asset_id=media_asset_id,
            platform=platform.value,
        ),
    )


def job_for(command_envelope, video: bytes, platform: Platform = Platform.YOUTUBE):
    return PublicationJob(
        publication_id=command_envelope.payload.publication_id,
        media_asset_id=command_envelope.payload.media_asset_id,
        platform=platform,
        scheduled_at=datetime(2026, 8, 8, 12, tzinfo=UTC),
        storage_key="ready/video.mp4",
        mime_type="video/mp4",
        checksum_sha256=hashlib.sha256(video).hexdigest(),
        title="Título",
        description="Descrição",
        hashtags=("#IA",),
        ai_disclosure="IA declarada",
        duration_seconds=60,
        quality_score=95,
    )


class FakeRepository:
    def __init__(self, job):
        self.job = job
        self.calls: list[tuple[object, ...]] = []

    async def acquire(self, command_envelope):
        self.calls.append(("acquire", command_envelope.message_id))
        return self.job

    async def release(self, command_envelope, *, error_code):
        self.calls.append(("release", error_code))

    async def record_pending(self, command_envelope, result):
        self.calls.append(("pending", result.external_id, result.provider_status))

    async def complete(self, command_envelope, result):
        self.calls.append(("complete", result.external_id))

    async def defer(self, command_envelope, *, reason_code, action_required):
        self.calls.append(("defer", reason_code, action_required))

    async def fail(
        self,
        command_envelope,
        *,
        error_code,
        error_message,
        retryable,
    ):
        self.calls.append(("fail", error_code, error_message, retryable))


class FakeStorage:
    def __init__(self, video: bytes):
        self.video = video
        self.downloaded: list[str] = []

    async def download(self, storage_key: str) -> bytes:
        self.downloaded.append(storage_key)
        return self.video


class FakeProvider:
    platform = Platform.YOUTUBE

    def __init__(self, result: ProviderPublicationResult):
        self.result = result
        self.calls = 0

    async def publish(self, job, video):
        self.calls += 1
        return self.result


@pytest.mark.asyncio
async def test_execution_defers_traceably_when_credentials_are_missing() -> None:
    envelope = command()
    video = b"video"
    repository = FakeRepository(job_for(envelope, video))
    storage = FakeStorage(video)
    service = PublicationExecutionService(repository, storage, {})

    result = await service.execute(envelope)

    assert result.deferred is True
    assert repository.calls[-1] == ("defer", "youtube_credentials_unavailable", True)
    assert storage.downloaded == []


@pytest.mark.asyncio
async def test_execution_verifies_checksum_and_completes_before_returning() -> None:
    envelope = command()
    video = b"video"
    repository = FakeRepository(job_for(envelope, video))
    storage = FakeStorage(video)
    provider = FakeProvider(
        ProviderPublicationResult(
            external_id="external-id",
            external_url="https://example.test/video",
            provider_status="uploaded",
            completed=True,
        )
    )
    service = PublicationExecutionService(
        repository,
        storage,
        {Platform.YOUTUBE: provider},
    )

    result = await service.execute(envelope)

    assert result.external_id == "external-id"
    assert storage.downloaded == ["ready/video.mp4"]
    assert provider.calls == 1
    assert repository.calls[-1] == ("complete", "external-id")


@pytest.mark.asyncio
async def test_execution_persists_external_processing_without_reupload_success() -> None:
    envelope = command()
    video = b"video"
    repository = FakeRepository(job_for(envelope, video))
    provider = FakeProvider(
        ProviderPublicationResult(
            external_id="publish-id",
            external_url="https://example.test/profile",
            provider_status="PROCESSING_UPLOAD",
            completed=False,
        )
    )
    service = PublicationExecutionService(
        repository,
        FakeStorage(video),
        {Platform.YOUTUBE: provider},
    )

    with pytest.raises(PublicationProcessingError):
        await service.execute(envelope)

    assert repository.calls[-1] == ("pending", "publish-id", "PROCESSING_UPLOAD")


@pytest.mark.asyncio
async def test_execution_releases_lease_on_checksum_mismatch() -> None:
    envelope = command()
    repository = FakeRepository(job_for(envelope, b"expected"))
    provider = FakeProvider(
        ProviderPublicationResult(
            external_id="unused",
            external_url="https://example.test/unused",
            provider_status="unused",
            completed=True,
        )
    )
    service = PublicationExecutionService(
        repository,
        FakeStorage(b"different"),
        {Platform.YOUTUBE: provider},
    )

    with pytest.raises(PublicationProviderError) as caught:
        await service.execute(envelope)

    assert caught.value.code == "publication_media_checksum_mismatch"
    assert repository.calls[-1] == ("release", "publication_media_checksum_mismatch")
    assert provider.calls == 0


class FakeRedis:
    def __init__(self, sequence: list[str]):
        self.sequence = sequence

    async def xack(self, stream, group, stream_id):
        self.sequence.append("ack")

    async def eval(self, *args):
        self.sequence.extend(("dlq", "ack"))
        return "dead-letter-id"


class FakeRuntimeService:
    def __init__(self, sequence: list[str]):
        self.sequence = sequence

    async def execute(self, command_envelope):
        self.sequence.append("execute")
        return PublicationExecutionResult(
            publication_id=command_envelope.payload.publication_id,
        )

    async def fail(self, command_envelope, exc):
        self.sequence.append("persist-failure")


class FakeLogger:
    def info(self, event, *, extra):
        return None


class FakeQueueRedis:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def xautoclaim(self, *args, **kwargs):
        self.calls.append(("claim", kwargs["min_idle_time"]))
        return "0-0", [("1-0", {MESSAGE_FIELD: "recovered"})], []

    async def xreadgroup(self, *args, **kwargs):
        self.calls.append(("read", kwargs["block"]))
        return [(PUBLISHER_COMMAND_STREAM, [("2-0", {MESSAGE_FIELD: "new"})])]


@pytest.mark.asyncio
async def test_recovered_commands_do_not_prevent_reading_new_commands() -> None:
    redis = FakeQueueRedis()

    batches = [
        batch
        async for batch in command_batches(
            redis,  # pyright: ignore[reportArgumentType]
            "replacement-publisher",
        )
    ]

    assert batches == [
        (PUBLISHER_COMMAND_STREAM, [("1-0", {MESSAGE_FIELD: "recovered"})]),
        (PUBLISHER_COMMAND_STREAM, [("2-0", {MESSAGE_FIELD: "new"})]),
    ]
    assert redis.calls == [("claim", 30_000), ("read", None)]


@pytest.mark.asyncio
async def test_runtime_acknowledges_only_after_service_transaction_returns() -> None:
    sequence: list[str] = []
    envelope = command()
    await handle_command(
        FakeRedis(sequence),
        FakeRuntimeService(sequence),
        FakeLogger(),
        "1-0",
        {MESSAGE_FIELD: envelope.model_dump_json()},
    )

    assert sequence == ["execute", "ack"]


@pytest.mark.asyncio
async def test_runtime_persists_terminal_failure_before_dlq_and_ack() -> None:
    sequence: list[str] = []
    envelope = command()
    await _finalize_failure(
        FakeRedis(sequence),
        FakeRuntimeService(sequence),
        "2-0",
        {MESSAGE_FIELD: envelope.model_dump_json()},
        PublicationProviderError(
            "provider_rejected",
            "provider rejected publication",
            retryable=False,
        ),
    )

    assert sequence == ["persist-failure", "dlq", "ack"]


@pytest.mark.asyncio
async def test_runtime_dead_letters_malformed_message_without_crashing() -> None:
    sequence: list[str] = []
    await _finalize_failure(
        FakeRedis(sequence),
        FakeRuntimeService(sequence),
        "3-0",
        {MESSAGE_FIELD: "not-json"},
        ValueError("malformed message"),
    )

    assert sequence == ["dlq", "ack"]
