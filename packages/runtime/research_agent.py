from __future__ import annotations

import asyncio
import os
import signal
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

from packages.contracts.messages import MessageEnvelope, MessageType, ResearchTopicRequested
from packages.database.session import database_session_factory
from packages.observability.logging import configure_logging
from packages.research.provider import OpenAIResearchProvider
from packages.research.repository import ResearchInProgressError, ResearchRepository
from packages.research.service import ResearchPricing, ResearchQualityError, ResearchService
from packages.runtime.retry import (
    DEFAULT_RETRY_POLICY,
    dead_letter_and_ack,
    stream_delivery_count,
)
from packages.runtime.streams import (
    DEAD_LETTER_STREAM,
    RESEARCH_COMMAND_STREAM,
    close_redis_client,
    message_json_from_stream_fields,
    redis_client,
)
from packages.settings.config import Settings, get_settings

SERVICE_NAME = "research-agent"
CONSUMER_GROUP = "research-agent"
READ_BLOCK_MILLISECONDS = 1_000
READ_COUNT = 5
STALE_MESSAGE_IDLE_MILLISECONDS = 30_000

StreamResponse = list[tuple[str, list[tuple[str, dict[str, object]]]]]


def build_service(
    settings: Settings,
    openai_client: AsyncOpenAI,
    logger: Any,
) -> ResearchService:
    return ResearchService(
        OpenAIResearchProvider(
            openai_client,
            model=settings.openai_model,
            hook_selector_model=(settings.research_hook_selector_model or settings.openai_model),
            max_output_tokens=settings.research_max_output_tokens,
            hook_selector_max_output_tokens=(settings.research_hook_selector_max_output_tokens),
            max_web_search_calls=settings.research_max_web_search_calls,
        ),
        ResearchRepository(database_session_factory()),
        logger,
        pricing=ResearchPricing(
            input_usd_per_million=settings.openai_input_cost_usd_per_million,
            output_usd_per_million=settings.openai_output_cost_usd_per_million,
            web_search_usd_per_call=settings.openai_web_search_cost_usd,
            usd_to_brl=settings.openai_usd_to_brl,
            hook_selector_input_usd_per_million=(
                settings.research_hook_selector_input_cost_usd_per_million
            ),
            hook_selector_output_usd_per_million=(
                settings.research_hook_selector_output_cost_usd_per_million
            ),
        ),
        minimum_quality_score=settings.research_min_quality_score,
        minimum_confidence_score=settings.research_min_confidence_score,
    )


async def ensure_consumer_group(client: Redis) -> None:
    try:
        await client.xgroup_create(  # pyright: ignore[reportUnknownMemberType]
            RESEARCH_COMMAND_STREAM,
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
            streams={RESEARCH_COMMAND_STREAM: ">"},
            count=READ_COUNT,
            block=READ_BLOCK_MILLISECONDS,
        ),
    )


async def claim_stale(client: Redis, consumer_name: str) -> list[tuple[str, dict[str, object]]]:
    response = cast(
        tuple[str, list[tuple[str, dict[str, object]]], list[str]],
        await client.xautoclaim(  # pyright: ignore[reportUnknownMemberType]
            RESEARCH_COMMAND_STREAM,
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
        RESEARCH_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def delivery_count(client: Redis, stream_id: str) -> int:
    return await stream_delivery_count(
        client,
        RESEARCH_COMMAND_STREAM,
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
        source_stream=RESEARCH_COMMAND_STREAM,
        consumer_group=CONSUMER_GROUP,
        source_stream_id=stream_id,
        original_message=message_json_from_stream_fields(fields),
        error_type=type(exc).__name__,
    )


def is_permanent_failure(exc: Exception) -> bool:
    return isinstance(
        exc,
        (
            AuthenticationError,
            BadRequestError,
            NotFoundError,
            PermissionDeniedError,
            ResearchQualityError,
        ),
    )


async def handle_command(
    client: Redis,
    service: ResearchService,
    logger: Any,
    stream_id: str,
    fields: Mapping[str, object],
) -> None:
    command = MessageEnvelope[ResearchTopicRequested].model_validate_json(
        message_json_from_stream_fields(fields)
    )
    if command.message_type != MessageType.RESEARCH_TOPIC_REQUESTED:
        raise ValueError(f"unexpected message type: {command.message_type}")
    result = await service.research(command)
    await acknowledge(client, stream_id)
    logger.info(
        "research_command_acknowledged",
        extra={
            "message_id": str(command.message_id),
            "stream_id": stream_id,
            "duplicate": result.duplicate_message,
        },
    )


async def serve() -> None:
    settings = get_settings()
    logger = configure_logging(SERVICE_NAME, settings.log_level)
    api_key = settings.openai_api_key.get_secret_value()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required by research-agent")
    if not settings.openai_model:
        raise RuntimeError("OPENAI_MODEL is required by research-agent")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, stop_event.set)

    redis = redis_client()
    openai_client = AsyncOpenAI(api_key=api_key, max_retries=2, timeout=90.0)
    service = build_service(settings, openai_client, logger)
    consumer_name = os.getenv("HOSTNAME", SERVICE_NAME)
    try:
        await ensure_consumer_group(redis)
        logger.info(
            "service_started",
            extra={
                "research_model": settings.openai_model,
                "hook_selector_model": (
                    settings.research_hook_selector_model or settings.openai_model
                ),
            },
        )
        while not stop_event.is_set():
            recovered = await claim_stale(redis, consumer_name)
            pending_messages = {stream_id: fields for stream_id, fields in recovered}
            batches = (
                [(RESEARCH_COMMAND_STREAM, list(pending_messages.items()))]
                if pending_messages
                else await read_commands(redis, consumer_name)
            )
            for _, messages in batches:
                for stream_id, fields in messages:
                    try:
                        await handle_command(redis, service, logger, str(stream_id), fields)
                    except Exception as exc:
                        deliveries = await delivery_count(redis, str(stream_id))
                        should_dead_letter = not isinstance(exc, ResearchInProgressError) and (
                            is_permanent_failure(exc) or DEFAULT_RETRY_POLICY.exhausted(deliveries)
                        )
                        if should_dead_letter:
                            await move_to_dead_letter(redis, str(stream_id), fields, exc)
                        retry_delay = (
                            1.0
                            if isinstance(exc, ResearchInProgressError)
                            else DEFAULT_RETRY_POLICY.delay_seconds(deliveries)
                        )
                        logger.exception(
                            "research_command_failed",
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
