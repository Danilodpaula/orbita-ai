from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from packages.contracts.messages import MessageEnvelope, MessageType, TrendScanRequested
from packages.database.session import database_session_factory
from packages.observability.logging import configure_logging
from packages.runtime.retry import (
    DEFAULT_RETRY_POLICY,
    dead_letter_and_ack,
    stream_delivery_count,
)
from packages.runtime.streams import (
    DEAD_LETTER_STREAM,
    TREND_COMMAND_STREAM,
    close_redis_client,
    message_json_from_stream_fields,
    redis_client,
)
from packages.settings.config import Settings, get_settings
from packages.trends.collectors import (
    CachedCollector,
    GoogleTrendsProviderCollector,
    RssCollector,
    TrendCollector,
    YouTubeCollector,
)
from packages.trends.repository import TrendRepository
from packages.trends.scoring import TrendScoringWeights
from packages.trends.service import TrendScanService

SERVICE_NAME = "trend-worker"
CONSUMER_GROUP = "trend-worker"
READ_BLOCK_MILLISECONDS = 1_000
READ_COUNT = 5
STALE_MESSAGE_IDLE_MILLISECONDS = 30_000

StreamResponse = list[tuple[str, list[tuple[str, dict[str, object]]]]]


def build_collectors(settings: Settings) -> list[TrendCollector]:
    collectors: list[TrendCollector] = [
        CachedCollector(
            RssCollector(settings.rss_feed_urls()),
            settings.trend_cache_ttl_seconds,
        )
    ]
    youtube_api_key = settings.youtube_api_key.get_secret_value()
    if youtube_api_key:
        collectors.append(
            CachedCollector(
                YouTubeCollector(youtube_api_key),
                settings.trend_cache_ttl_seconds,
            )
        )
    if settings.google_trends_provider_url:
        collectors.append(
            CachedCollector(
                GoogleTrendsProviderCollector(settings.google_trends_provider_url),
                settings.trend_cache_ttl_seconds,
            )
        )
    return collectors


async def ensure_consumer_group(client: Redis) -> None:
    try:
        await client.xgroup_create(  # pyright: ignore[reportUnknownMemberType]
            TREND_COMMAND_STREAM,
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
            streams={TREND_COMMAND_STREAM: ">"},
            count=READ_COUNT,
            block=READ_BLOCK_MILLISECONDS,
        ),
    )


async def claim_stale(client: Redis, consumer_name: str) -> list[tuple[str, dict[str, object]]]:
    response = cast(
        tuple[str, list[tuple[str, dict[str, object]]], list[str]],
        await client.xautoclaim(  # pyright: ignore[reportUnknownMemberType]
            TREND_COMMAND_STREAM,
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
        TREND_COMMAND_STREAM,
        CONSUMER_GROUP,
        stream_id,
    )


async def delivery_count(client: Redis, stream_id: str) -> int:
    return await stream_delivery_count(
        client,
        TREND_COMMAND_STREAM,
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
        source_stream=TREND_COMMAND_STREAM,
        consumer_group=CONSUMER_GROUP,
        source_stream_id=stream_id,
        original_message=message_json_from_stream_fields(fields),
        error_type=type(exc).__name__,
    )


def is_permanent_failure(exc: Exception) -> bool:
    return isinstance(exc, (LookupError, ValueError))


async def handle_command(
    client: Redis,
    service: TrendScanService,
    logger: Any,
    stream_id: str,
    fields: Mapping[str, object],
) -> None:
    command = MessageEnvelope[TrendScanRequested].model_validate_json(
        message_json_from_stream_fields(fields)
    )
    if command.message_type != MessageType.TREND_SCAN_REQUESTED:
        raise ValueError(f"unexpected message type: {command.message_type}")
    await service.scan(command)
    await acknowledge(client, stream_id)
    logger.info(
        "trend_command_acknowledged",
        extra={"message_id": str(command.message_id), "stream_id": stream_id},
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
    repository = TrendRepository(database_session_factory())
    service = TrendScanService(
        build_collectors(settings),
        repository,
        logger,
        minimum_score=settings.trend_minimum_score,
        maximum_risk_score=settings.trend_maximum_risk_score,
        maximum_age_hours=settings.trend_maximum_age_hours,
        maximum_topics=settings.trend_publications_per_day,
        scoring_weights=TrendScoringWeights(
            velocity=settings.trend_weight_velocity,
            acceleration=settings.trend_weight_acceleration,
            engagement=settings.trend_weight_engagement,
            brazil_relevance=settings.trend_weight_brazil_relevance,
            niche_relevance=settings.trend_weight_niche_relevance,
            content_gap=settings.trend_weight_content_gap,
            freshness=settings.trend_weight_freshness,
        ),
    )
    try:
        await ensure_consumer_group(client)
        logger.info("service_started", extra={"collectors": len(build_collectors(settings))})
        while not stop_event.is_set():
            recovered = await claim_stale(client, consumer_name)
            batches = (
                [(TREND_COMMAND_STREAM, recovered)]
                if recovered
                else await read_commands(client, consumer_name)
            )
            for _, messages in batches:
                for stream_id, fields in messages:
                    try:
                        await handle_command(client, service, logger, str(stream_id), fields)
                    except Exception as exc:
                        deliveries = await delivery_count(client, str(stream_id))
                        should_dead_letter = is_permanent_failure(
                            exc
                        ) or DEFAULT_RETRY_POLICY.exhausted(deliveries)
                        if should_dead_letter:
                            await move_to_dead_letter(client, str(stream_id), fields, exc)
                        logger.exception(
                            "trend_command_failed",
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
    finally:
        await close_redis_client(client)
        logger.info("service_stopped")


def run() -> None:
    asyncio.run(serve())
