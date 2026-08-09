from __future__ import annotations

import asyncio
import os
import signal
import uuid
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, cast

from openai import (
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PermissionDeniedError,
)
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from packages.contracts.messages import (
    MediaReady,
    MediaRenderRequested,
    MessageEnvelope,
    MessageType,
)
from packages.database.session import database_session_factory
from packages.media.provider import OpenAIMediaProvider
from packages.media.renderer import FFmpegRenderer
from packages.media.repository import MediaInProgressError, MediaRepository
from packages.media.service import MediaService
from packages.media.storage import ObjectStorage
from packages.observability.logging import configure_logging
from packages.runtime.retry import (
    DEFAULT_RETRY_POLICY,
    dead_letter_and_ack,
    stream_delivery_count,
)
from packages.runtime.streams import (
    DEAD_LETTER_STREAM,
    EVENTS_STREAM,
    MEDIA_COMMAND_STREAM,
    SMOKE_IDEMPOTENCY_PREFIX,
    close_redis_client,
    message_json_from_stream_fields,
    publish_envelope,
    redis_client,
)
from packages.settings.config import Settings, get_settings

SERVICE_NAME = "media-worker"
CONSUMER_GROUP = "media-worker"
READ_BLOCK_MILLISECONDS = 1_000
READ_COUNT = 5
STALE_MESSAGE_IDLE_MILLISECONDS = 30_000
SMOKE_CHECKSUM_SHA256 = "0" * 64

StreamResponse = list[tuple[str, list[tuple[str, dict[str, object]]]]]


def build_service(settings: Settings, client: AsyncOpenAI, logger: Any) -> MediaService:
    return MediaService(
        OpenAIMediaProvider(
            client,
            tts_model=settings.media_tts_model,
            tts_voice=settings.media_tts_voice,
            tts_speed=settings.media_tts_speed,
            tts_instructions=settings.media_tts_instructions,
            image_model=settings.media_image_model,
            image_quality=settings.media_image_quality,
            vision_model=settings.media_vision_model,
        ),
        MediaRepository(database_session_factory()),
        ObjectStorage(
            endpoint_url=settings.s3_endpoint,
            access_key=settings.s3_access_key.get_secret_value(),
            secret_key=settings.s3_secret_key.get_secret_value(),
            bucket=settings.s3_bucket,
            region=settings.s3_region,
            auto_create_bucket=settings.s3_auto_create_bucket,
        ),
        FFmpegRenderer(
            ffmpeg_path=settings.media_ffmpeg_path,
            ffprobe_path=settings.media_ffprobe_path,
        ),
        logger,
        tts_cost_usd_per_million_characters=settings.media_tts_cost_usd_per_million_characters,
        tts_text_input_cost_usd_per_million=settings.media_tts_text_input_cost_usd_per_million,
        tts_audio_output_cost_usd_per_million=settings.media_tts_audio_output_cost_usd_per_million,
        image_text_input_cost_usd_per_million=settings.media_image_text_input_cost_usd_per_million,
        image_input_cost_usd_per_million=settings.media_image_input_cost_usd_per_million,
        image_output_cost_usd_per_million=settings.media_image_output_cost_usd_per_million,
        inspection_input_cost_usd_per_million=(settings.media_vision_input_cost_usd_per_million),
        inspection_output_cost_usd_per_million=(settings.media_vision_output_cost_usd_per_million),
        usd_to_brl=settings.media_usd_to_brl,
        tts_speed=settings.media_tts_speed,
        image_concurrency=settings.media_image_concurrency,
        cache_retention_days=settings.media_cache_retention_days,
        similarity_distance=settings.media_similarity_distance,
        daily_budget_usd=settings.media_daily_budget_usd,
        per_video_budget_usd=settings.media_per_video_budget_usd,
        voice_reservation_usd=settings.media_voice_reservation_usd,
        image_reservation_usd=settings.media_image_reservation_usd,
        inspection_reservation_usd=settings.media_inspection_reservation_usd,
        maximum_generated_images=settings.media_max_generated_images,
    )


async def ensure_consumer_group(client: Redis) -> None:
    try:
        await client.xgroup_create(  # pyright: ignore[reportUnknownMemberType]
            MEDIA_COMMAND_STREAM,
            CONSUMER_GROUP,
            id="0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def read_commands(client: Redis, consumer_name: str) -> StreamResponse:
    return cast(
        StreamResponse,
        await client.xreadgroup(  # pyright: ignore[reportUnknownMemberType]
            groupname=CONSUMER_GROUP,
            consumername=consumer_name,
            streams={MEDIA_COMMAND_STREAM: ">"},
            count=READ_COUNT,
            block=READ_BLOCK_MILLISECONDS,
        ),
    )


async def claim_stale(client: Redis, consumer_name: str) -> list[tuple[str, dict[str, object]]]:
    response = cast(
        tuple[str, list[tuple[str, dict[str, object]]], list[str]],
        await client.xautoclaim(  # pyright: ignore[reportUnknownMemberType]
            MEDIA_COMMAND_STREAM,
            CONSUMER_GROUP,
            consumer_name,
            min_idle_time=STALE_MESSAGE_IDLE_MILLISECONDS,
            start_id="0-0",
            count=READ_COUNT,
        ),
    )
    return response[1]


async def acknowledge(client: Redis, stream_id: str) -> None:
    await client.xack(  # pyright: ignore[reportUnknownMemberType]
        MEDIA_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def delivery_count(client: Redis, stream_id: str) -> int:
    return await stream_delivery_count(
        client,
        MEDIA_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def move_to_dead_letter(
    client: Redis,
    stream_id: str,
    fields: Mapping[str, object],
    exc: Exception,
) -> None:
    await dead_letter_and_ack(
        client,
        dead_letter_stream=DEAD_LETTER_STREAM,
        source_stream=MEDIA_COMMAND_STREAM,
        consumer_group=CONSUMER_GROUP,
        source_stream_id=stream_id,
        original_message=message_json_from_stream_fields(fields),
        error_type=type(exc).__name__,
    )


async def publish_smoke_result(
    client: Redis,
    command: MessageEnvelope[MediaRenderRequested],
) -> None:
    event = MessageEnvelope[MediaReady](
        message_type=MessageType.MEDIA_READY,
        producer=SERVICE_NAME,
        correlation_id=command.correlation_id,
        causation_id=command.message_id,
        trace_id=command.trace_id,
        idempotency_key=f"smoke:media-ready:{command.correlation_id}",
        payload=MediaReady(
            topic_id=command.payload.topic_id,
            script_id=command.payload.script_id,
            media_asset_id=uuid.uuid4(),
            checksum_sha256=SMOKE_CHECKSUM_SHA256,
        ),
    )
    await publish_envelope(client, EVENTS_STREAM, event)


async def handle_command(
    client: Redis,
    service: MediaService,
    logger: Any,
    stream_id: str,
    fields: Mapping[str, object],
) -> None:
    command = MessageEnvelope[MediaRenderRequested].model_validate_json(
        message_json_from_stream_fields(fields)
    )
    if command.message_type != MessageType.MEDIA_RENDER_REQUESTED:
        raise ValueError(f"unexpected message type: {command.message_type}")
    if command.idempotency_key.startswith(SMOKE_IDEMPOTENCY_PREFIX):
        await publish_smoke_result(client, command)
        duplicate = False
    else:
        result = await service.render(command)
        duplicate = result.duplicate_message
    await acknowledge(client, stream_id)
    logger.info(
        "media_command_acknowledged",
        extra={
            "message_id": str(command.message_id),
            "stream_id": stream_id,
            "duplicate": duplicate,
        },
    )


def is_permanent_failure(exc: Exception) -> bool:
    return isinstance(
        exc,
        (
            AuthenticationError,
            BadRequestError,
            NotFoundError,
            PermissionDeniedError,
            LookupError,
            ValueError,
        ),
    )


async def serve() -> None:
    settings = get_settings()
    logger = configure_logging(SERVICE_NAME, settings.log_level)
    api_key = settings.openai_api_key.get_secret_value()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required by media-worker")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, stop_event.set)

    redis = redis_client()
    openai_client = AsyncOpenAI(api_key=api_key, max_retries=2, timeout=120.0)
    service = build_service(settings, openai_client, logger)
    consumer_name = os.getenv("HOSTNAME", SERVICE_NAME)
    try:
        await ensure_consumer_group(redis)
        logger.info(
            "service_started",
            extra={
                "tts_model": settings.media_tts_model,
                "image_model": settings.media_image_model,
            },
        )
        while not stop_event.is_set():
            recovered = await claim_stale(redis, consumer_name)
            batches = (
                [(MEDIA_COMMAND_STREAM, recovered)]
                if recovered
                else await read_commands(redis, consumer_name)
            )
            for _, messages in batches:
                for stream_id, fields in messages:
                    try:
                        await handle_command(redis, service, logger, str(stream_id), fields)
                    except Exception as exc:
                        deliveries = await delivery_count(redis, str(stream_id))
                        should_dead_letter = not isinstance(exc, MediaInProgressError) and (
                            is_permanent_failure(exc) or DEFAULT_RETRY_POLICY.exhausted(deliveries)
                        )
                        if should_dead_letter:
                            await move_to_dead_letter(redis, str(stream_id), fields, exc)
                        retry_delay = (
                            1.0
                            if isinstance(exc, MediaInProgressError)
                            else DEFAULT_RETRY_POLICY.delay_seconds(deliveries)
                        )
                        logger.exception(
                            "media_command_failed",
                            extra={
                                "stream_id": str(stream_id),
                                "error_type": type(exc).__name__,
                                "deliveries": deliveries,
                                "dead_lettered": should_dead_letter,
                                "next_retry_seconds": (None if should_dead_letter else retry_delay),
                            },
                        )
                        if not should_dead_letter:
                            await asyncio.sleep(retry_delay)
    finally:
        await openai_client.close()
        await close_redis_client(redis)
        logger.info("service_stopped")


def run() -> None:
    asyncio.run(serve())
