from __future__ import annotations

import asyncio
import os
import signal
import uuid
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from packages.contracts.messages import (
    MediaReady,
    MediaRenderRequested,
    MessageEnvelope,
    MessageType,
)
from packages.observability.logging import configure_logging
from packages.runtime.streams import (
    EVENTS_STREAM,
    MEDIA_COMMAND_STREAM,
    SMOKE_IDEMPOTENCY_PREFIX,
    close_redis_client,
    message_json_from_stream_fields,
    publish_envelope,
    redis_client,
)
from packages.settings.config import get_settings

SERVICE_NAME = "media-worker"
CONSUMER_GROUP = "media-worker"
READ_BLOCK_MILLISECONDS = 1_000
READ_COUNT = 5
SMOKE_CHECKSUM_SHA256 = "0" * 64

StreamResponse = list[tuple[str, list[tuple[str, dict[str, object]]]]]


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


async def acknowledge(client: Redis, stream_id: str) -> None:
    await client.xack(  # pyright: ignore[reportUnknownMemberType]
        MEDIA_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def publish_smoke_result(
    client: Redis,
    command: MessageEnvelope[MediaRenderRequested],
) -> str:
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
    return await publish_envelope(client, EVENTS_STREAM, event)


async def handle_command(
    client: Redis,
    logger: Any,
    stream_id: str,
    fields: Mapping[str, object],
) -> None:
    command = MessageEnvelope[MediaRenderRequested].model_validate_json(
        message_json_from_stream_fields(fields)
    )

    if (
        command.message_type != MessageType.MEDIA_RENDER_REQUESTED
        or not command.idempotency_key.startswith(SMOKE_IDEMPOTENCY_PREFIX)
    ):
        logger.info(
            "media_command_left_pending",
            extra={
                "correlation_id": str(command.correlation_id),
                "message_id": str(command.message_id),
            },
        )
        return

    event_stream_id = await publish_smoke_result(client, command)
    await acknowledge(client, stream_id)

    logger.info(
        "smoke_media_render_completed",
        extra={
            "correlation_id": str(command.correlation_id),
            "message_id": str(command.message_id),
            "stream_id": event_stream_id,
        },
    )


async def serve() -> None:
    settings = get_settings()
    logger = configure_logging(SERVICE_NAME, settings.log_level)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, stop_event.set)

    client = redis_client()
    consumer_name = os.getenv("HOSTNAME", SERVICE_NAME)

    try:
        await ensure_consumer_group(client)
        logger.info("service_started")

        while not stop_event.is_set():
            for _, messages in await read_commands(client, consumer_name):
                for stream_id, fields in messages:
                    await handle_command(client, logger, str(stream_id), fields)
    finally:
        await close_redis_client(client)
        logger.info("service_stopped")


def run() -> None:
    asyncio.run(serve())
