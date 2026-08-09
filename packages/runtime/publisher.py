from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator, Mapping
from contextlib import suppress
from typing import Any, cast

import httpx
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from packages.contracts.messages import MessageEnvelope, MessageType, PublicationPublishRequested
from packages.database.session import database_session_factory
from packages.domain.enums import Platform
from packages.media.storage import ObjectStorage
from packages.observability.logging import configure_logging
from packages.publication.execution import PublicationExecutionService
from packages.publication.provider import (
    PublicationInProgressError,
    PublicationNotDueError,
    PublicationProcessingError,
    PublicationProvider,
    PublicationProviderError,
)
from packages.publication.repository import PublicationRepository
from packages.publication.tiktok import TikTokPublicationProvider
from packages.publication.youtube import YouTubePublicationProvider
from packages.runtime.retry import (
    DEFAULT_RETRY_POLICY,
    dead_letter_and_ack,
    stream_delivery_count,
)
from packages.runtime.streams import (
    DEAD_LETTER_STREAM,
    PUBLISHER_COMMAND_STREAM,
    close_redis_client,
    message_json_from_stream_fields,
    redis_client,
)
from packages.settings.config import Settings, get_settings

SERVICE_NAME = "publisher"
CONSUMER_GROUP = "publisher"
READ_BLOCK_MILLISECONDS = 1_000
READ_COUNT = 5
STALE_MESSAGE_IDLE_MILLISECONDS = 30_000

StreamResponse = list[tuple[str, list[tuple[str, dict[str, object]]]]]


def build_service(
    settings: Settings,
    http_client: httpx.AsyncClient,
) -> PublicationExecutionService:
    providers: dict[Platform, PublicationProvider] = {}
    youtube_credentials = (
        settings.youtube_oauth_client_id.get_secret_value(),
        settings.youtube_oauth_client_secret.get_secret_value(),
        settings.youtube_oauth_refresh_token.get_secret_value(),
    )
    if all(youtube_credentials):
        providers[Platform.YOUTUBE] = YouTubePublicationProvider(
            http_client,
            client_id=youtube_credentials[0],
            client_secret=youtube_credentials[1],
            refresh_token=youtube_credentials[2],
            category_id=settings.youtube_category_id,
            chunk_size=settings.youtube_upload_chunk_bytes,
        )
    tiktok_token = settings.tiktok_access_token.get_secret_value()
    if tiktok_token:
        providers[Platform.TIKTOK] = TikTokPublicationProvider(
            http_client,
            access_token=tiktok_token,
            app_audited=settings.tiktok_app_audited,
            chunk_size=settings.tiktok_upload_chunk_bytes,
        )
    storage = ObjectStorage(
        endpoint_url=settings.s3_endpoint,
        access_key=settings.s3_access_key.get_secret_value(),
        secret_key=settings.s3_secret_key.get_secret_value(),
        bucket=settings.s3_bucket,
        region=settings.s3_region,
        auto_create_bucket=settings.s3_auto_create_bucket,
    )
    return PublicationExecutionService(
        PublicationRepository(database_session_factory()),
        storage,
        providers,
    )


async def ensure_consumer_group(client: Redis) -> None:
    try:
        await client.xgroup_create(  # pyright: ignore[reportUnknownMemberType]
            PUBLISHER_COMMAND_STREAM,
            CONSUMER_GROUP,
            id="0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def read_commands(
    client: Redis,
    consumer_name: str,
    *,
    block_milliseconds: int | None = READ_BLOCK_MILLISECONDS,
) -> StreamResponse:
    return cast(
        StreamResponse,
        await client.xreadgroup(  # pyright: ignore[reportUnknownMemberType]
            groupname=CONSUMER_GROUP,
            consumername=consumer_name,
            streams={PUBLISHER_COMMAND_STREAM: ">"},
            count=READ_COUNT,
            block=block_milliseconds,
        ),
    )


async def claim_stale(client: Redis, consumer_name: str) -> list[tuple[str, dict[str, object]]]:
    response = cast(
        tuple[str, list[tuple[str, dict[str, object]]], list[str]],
        await client.xautoclaim(  # pyright: ignore[reportUnknownMemberType]
            PUBLISHER_COMMAND_STREAM,
            CONSUMER_GROUP,
            consumer_name,
            min_idle_time=STALE_MESSAGE_IDLE_MILLISECONDS,
            start_id="0-0",
            count=READ_COUNT,
        ),
    )
    return response[1]


async def command_batches(
    client: Redis, consumer_name: str
) -> AsyncIterator[tuple[str, list[tuple[str, dict[str, object]]]]]:
    recovered = await claim_stale(client, consumer_name)
    if recovered:
        yield PUBLISHER_COMMAND_STREAM, recovered
    new_batches = await read_commands(
        client,
        consumer_name,
        block_milliseconds=None if recovered else READ_BLOCK_MILLISECONDS,
    )
    for batch in new_batches:
        yield batch


async def acknowledge(client: Redis, stream_id: str) -> None:
    await client.xack(  # pyright: ignore[reportUnknownMemberType]
        PUBLISHER_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def delivery_count(client: Redis, stream_id: str) -> int:
    return await stream_delivery_count(
        client,
        PUBLISHER_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def move_to_dead_letter(
    client: Redis,
    stream_id: str,
    fields: Mapping[str, object],
    exc: Exception,
) -> None:
    try:
        serialized_message = message_json_from_stream_fields(fields)
    except ValueError:
        serialized_message = "{}"
    await dead_letter_and_ack(
        client,
        dead_letter_stream=DEAD_LETTER_STREAM,
        source_stream=PUBLISHER_COMMAND_STREAM,
        consumer_group=CONSUMER_GROUP,
        source_stream_id=stream_id,
        original_message=serialized_message,
        error_type=type(exc).__name__,
    )


def is_permanent_failure(exc: Exception) -> bool:
    if isinstance(exc, PublicationProviderError):
        return not exc.retryable
    return isinstance(exc, (LookupError, ValueError))


def command_from_fields(
    fields: Mapping[str, object],
) -> MessageEnvelope[PublicationPublishRequested]:
    return MessageEnvelope[PublicationPublishRequested].model_validate_json(
        message_json_from_stream_fields(fields)
    )


async def handle_command(
    client: Redis,
    service: PublicationExecutionService,
    logger: Any,
    stream_id: str,
    fields: Mapping[str, object],
) -> None:
    command = command_from_fields(fields)
    if command.message_type != MessageType.PUBLICATION_PUBLISH_REQUESTED:
        raise ValueError(f"unexpected message type: {command.message_type}")
    result = await service.execute(command)
    await acknowledge(client, stream_id)
    logger.info(
        "publication_command_acknowledged",
        extra={
            "message_id": str(command.message_id),
            "publication_id": str(command.payload.publication_id),
            "stream_id": stream_id,
            "duplicate": result.duplicate_message,
            "deferred": result.deferred,
        },
    )


async def _finalize_failure(
    client: Redis,
    service: PublicationExecutionService,
    stream_id: str,
    fields: Mapping[str, object],
    exc: Exception,
) -> None:
    try:
        command = command_from_fields(fields)
    except ValueError:
        await move_to_dead_letter(client, stream_id, fields, exc)
        return
    await service.fail(command, exc)
    await move_to_dead_letter(client, stream_id, fields, exc)


async def serve() -> None:
    settings = get_settings()
    logger = configure_logging(SERVICE_NAME, settings.log_level)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, stop_event.set)

    redis = redis_client()
    http_client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=20.0))
    service = build_service(settings, http_client)
    consumer_name = os.getenv("HOSTNAME", SERVICE_NAME)
    try:
        await ensure_consumer_group(redis)
        logger.info("service_started")
        while not stop_event.is_set():
            async for _, messages in command_batches(redis, consumer_name):
                for stream_id, fields in messages:
                    try:
                        await handle_command(redis, service, logger, str(stream_id), fields)
                    except (
                        PublicationInProgressError,
                        PublicationNotDueError,
                        PublicationProcessingError,
                    ) as exc:
                        logger.info(
                            "publication_command_waiting",
                            extra={
                                "stream_id": str(stream_id),
                                "reason": type(exc).__name__,
                            },
                        )
                    except Exception as exc:
                        deliveries = await delivery_count(redis, str(stream_id))
                        should_dead_letter = is_permanent_failure(
                            exc
                        ) or DEFAULT_RETRY_POLICY.exhausted(deliveries)
                        if should_dead_letter:
                            await _finalize_failure(
                                redis,
                                service,
                                str(stream_id),
                                fields,
                                exc,
                            )
                        logger.error(
                            "publication_command_failed",
                            extra={
                                "stream_id": str(stream_id),
                                "error_type": type(exc).__name__,
                                "deliveries": deliveries,
                                "dead_lettered": should_dead_letter,
                            },
                        )
                        if not should_dead_letter:
                            await asyncio.sleep(DEFAULT_RETRY_POLICY.delay_seconds(deliveries))
    finally:
        await http_client.aclose()
        await close_redis_client(redis)
        logger.info("service_stopped")


def run() -> None:
    asyncio.run(serve())
