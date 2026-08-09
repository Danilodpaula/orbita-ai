from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from collections.abc import Mapping
from typing import cast

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.contracts.messages import (
    MediaRenderRequested,
    MessageEnvelope,
    MessageType,
    ScriptReady,
)
from packages.database.models import OutboxMessage, ProcessedMessage
from packages.runtime.retry import (
    DEFAULT_RETRY_POLICY,
    dead_letter_and_ack,
    stream_delivery_count,
)
from packages.runtime.streams import (
    DEAD_LETTER_STREAM,
    EVENTS_STREAM,
    message_json_from_stream_fields,
)

CONSUMER_GROUP = "pipeline-coordinator"
CONSUMER_NAME = "pipeline-coordinator"
READ_BLOCK_MILLISECONDS = 1_000
STALE_MESSAGE_IDLE_MILLISECONDS = 30_000

StreamMessages = list[tuple[str, dict[str, object]]]
StreamResponse = list[tuple[str, StreamMessages]]


class PipelineCoordinator:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        redis: Redis,
        logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
        *,
        automatic_media_enabled: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._redis = redis
        self._logger = logger
        self._automatic_media_enabled = automatic_media_enabled
        self._consumer_name = os.getenv("HOSTNAME", CONSUMER_NAME)

    async def ensure_group(self) -> None:
        try:
            await self._redis.xgroup_create(  # pyright: ignore[reportUnknownMemberType]
                EVENTS_STREAM,
                CONSUMER_GROUP,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def read(self) -> StreamResponse:
        return cast(
            StreamResponse,
            await self._redis.xreadgroup(  # pyright: ignore[reportUnknownMemberType]
                groupname=CONSUMER_GROUP,
                consumername=self._consumer_name,
                streams={EVENTS_STREAM: ">"},
                count=10,
                block=READ_BLOCK_MILLISECONDS,
            ),
        )

    async def claim_stale(self) -> StreamMessages:
        response = cast(
            tuple[str, StreamMessages, list[str]],
            await self._redis.xautoclaim(  # pyright: ignore[reportUnknownMemberType]
                EVENTS_STREAM,
                CONSUMER_GROUP,
                self._consumer_name,
                min_idle_time=STALE_MESSAGE_IDLE_MILLISECONDS,
                start_id="0-0",
                count=10,
            ),
        )
        return response[1]

    async def acknowledge(self, stream_id: str) -> None:
        await self._redis.xack(  # pyright: ignore[reportUnknownMemberType]
            EVENTS_STREAM,
            CONSUMER_GROUP,
            stream_id,
        )

    async def delivery_count(self, stream_id: str) -> int:
        return await stream_delivery_count(
            self._redis,
            EVENTS_STREAM,
            CONSUMER_GROUP,
            stream_id,
        )

    async def move_to_dead_letter(
        self,
        stream_id: str,
        fields: Mapping[str, object],
        exc: Exception,
    ) -> None:
        await dead_letter_and_ack(
            self._redis,
            dead_letter_stream=DEAD_LETTER_STREAM,
            source_stream=EVENTS_STREAM,
            consumer_group=CONSUMER_GROUP,
            source_stream_id=stream_id,
            original_message=message_json_from_stream_fields(fields),
            error_type=type(exc).__name__,
        )

    async def coordinate_script(
        self,
        event: MessageEnvelope[ScriptReady],
    ) -> bool:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": event.message_id, "consumer": CONSUMER_NAME},
            )
            if processed is not None:
                return False
            session.add(ProcessedMessage(message_id=event.message_id, consumer=CONSUMER_NAME))
            if not self._automatic_media_enabled:
                return False
            command = MessageEnvelope[MediaRenderRequested](
                message_type=MessageType.MEDIA_RENDER_REQUESTED,
                producer=CONSUMER_NAME,
                correlation_id=event.correlation_id,
                causation_id=event.message_id,
                trace_id=event.trace_id,
                idempotency_key=f"media-render:{event.message_id}",
                payload=MediaRenderRequested(
                    topic_id=event.payload.topic_id,
                    script_id=event.payload.script_id,
                    paid_media_approved=True,
                    storyboard_approved=True,
                ),
            )
            session.add(
                OutboxMessage(
                    id=uuid.uuid4(),
                    message_type=command.message_type.value,
                    idempotency_key=command.idempotency_key,
                    payload=command.model_dump(mode="json"),
                    correlation_id=command.correlation_id,
                )
            )
            return True

    async def handle(self, stream_id: str, fields: Mapping[str, object]) -> None:
        message_json = message_json_from_stream_fields(fields)
        raw = json.loads(message_json)
        if raw.get("message_type") != MessageType.SCRIPT_READY:
            await self.acknowledge(stream_id)
            return
        event = MessageEnvelope[ScriptReady].model_validate(raw)
        created = await self.coordinate_script(event)
        await self.acknowledge(stream_id)
        self._logger.info(
            "script_ready_coordinated",
            extra={
                "message_id": str(event.message_id),
                "script_id": str(event.payload.script_id),
                "media_command_created": created,
            },
        )

    async def serve(self, stop_event: asyncio.Event) -> None:
        await self.ensure_group()
        while not stop_event.is_set():
            try:
                stale = await self.claim_stale()
                batches = [(EVENTS_STREAM, stale)] if stale else await self.read()
                for _, messages in batches:
                    for stream_id, fields in messages:
                        try:
                            await self.handle(str(stream_id), fields)
                        except Exception as exc:
                            deliveries = await self.delivery_count(str(stream_id))
                            should_dead_letter = isinstance(
                                exc, (LookupError, ValueError)
                            ) or DEFAULT_RETRY_POLICY.exhausted(deliveries)
                            if should_dead_letter:
                                await self.move_to_dead_letter(str(stream_id), fields, exc)
                            self._logger.exception(
                                "pipeline_coordinator_message_failed",
                                extra={
                                    "stream_id": str(stream_id),
                                    "error_type": type(exc).__name__,
                                    "deliveries": deliveries,
                                    "dead_lettered": should_dead_letter,
                                    "next_retry_seconds": (
                                        None
                                        if should_dead_letter
                                        else DEFAULT_RETRY_POLICY.delay_seconds(deliveries)
                                    ),
                                },
                            )
                            if not should_dead_letter:
                                await asyncio.sleep(DEFAULT_RETRY_POLICY.delay_seconds(deliveries))
            except Exception as exc:
                self._logger.exception(
                    "pipeline_coordinator_iteration_failed",
                    extra={"error_type": type(exc).__name__},
                )
                await asyncio.sleep(1)
