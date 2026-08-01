import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Literal, cast

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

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

settings = get_settings()
logger = configure_logging("api", settings.log_level)


class SmokeMediaRenderCreated(BaseModel):
    status: Literal["queued"]
    command_stream: str
    command_stream_id: str
    command_message_id: uuid.UUID
    correlation_id: uuid.UUID


class SmokeMediaRenderStatus(BaseModel):
    status: Literal["pending", "completed"]
    correlation_id: uuid.UUID
    event_stream: str
    event_stream_id: str | None = None
    event_message_id: uuid.UUID | None = None
    media_asset_id: uuid.UUID | None = None
    checksum_sha256: str | None = None


def smoke_enabled() -> bool:
    return settings.app_env != "production" or settings.ops_smoke_enabled


def ensure_smoke_enabled() -> None:
    if not smoke_enabled():
        raise HTTPException(
            status_code=403,
            detail="Operational smoke endpoints are disabled.",
        )


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    logger.info("service_started")
    yield
    logger.info("service_stopped")


app = FastAPI(
    title="ORBITA AI API",
    version="0.1.0",
    description="Control plane for the autonomous content pipeline.",
    lifespan=lifespan,
)


@app.get("/health/live", tags=["health"])
async def live() -> dict[str, str]:
    return {"status": "ok", "service": "api"}


@app.get("/health/ready", tags=["health"])
async def ready() -> dict[str, str]:
    # Database, Redis and object-storage checks will be added with the adapters.
    return {"status": "ready", "service": "api"}


@app.post(
    "/ops/smoke/media-render",
    response_model=SmokeMediaRenderCreated,
    tags=["operations"],
)
async def create_media_render_smoke_job() -> SmokeMediaRenderCreated:
    ensure_smoke_enabled()

    topic_id = uuid.uuid4()
    script_id = uuid.uuid4()
    correlation_id = uuid.uuid4()
    message = MessageEnvelope[MediaRenderRequested](
        message_type=MessageType.MEDIA_RENDER_REQUESTED,
        producer="api",
        correlation_id=correlation_id,
        trace_id="ops-smoke-test",
        idempotency_key=f"{SMOKE_IDEMPOTENCY_PREFIX}{correlation_id}",
        payload=MediaRenderRequested(topic_id=topic_id, script_id=script_id),
    )
    client = redis_client()

    try:
        stream_id = await publish_envelope(client, MEDIA_COMMAND_STREAM, message)
    finally:
        await close_redis_client(client)

    logger.info(
        "smoke_media_render_queued",
        extra={
            "correlation_id": str(correlation_id),
            "message_id": str(message.message_id),
        },
    )

    return SmokeMediaRenderCreated(
        status="queued",
        command_stream=MEDIA_COMMAND_STREAM,
        command_stream_id=stream_id,
        command_message_id=message.message_id,
        correlation_id=correlation_id,
    )


@app.get(
    "/ops/smoke/media-render/{correlation_id}",
    response_model=SmokeMediaRenderStatus,
    tags=["operations"],
)
async def get_media_render_smoke_status(correlation_id: uuid.UUID) -> SmokeMediaRenderStatus:
    ensure_smoke_enabled()
    client = redis_client()

    try:
        events = cast(
            list[tuple[str, dict[str, object]]],
            await client.xrevrange(  # pyright: ignore[reportUnknownMemberType]
                EVENTS_STREAM,
                count=100,
            ),
        )
    finally:
        await close_redis_client(client)

    for stream_id, fields in events:
        message_json = message_json_from_stream_fields(fields)
        raw_event = json.loads(message_json)
        if raw_event.get("message_type") != MessageType.MEDIA_READY:
            continue
        if raw_event.get("correlation_id") != str(correlation_id):
            continue

        event = MessageEnvelope[MediaReady].model_validate(raw_event)

        return SmokeMediaRenderStatus(
            status="completed",
            correlation_id=correlation_id,
            event_stream=EVENTS_STREAM,
            event_stream_id=str(stream_id),
            event_message_id=event.message_id,
            media_asset_id=event.payload.media_asset_id,
            checksum_sha256=event.payload.checksum_sha256,
        )

    return SmokeMediaRenderStatus(
        status="pending",
        correlation_id=correlation_id,
        event_stream=EVENTS_STREAM,
    )
