import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Protocol, cast

from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.messages import (
    MediaReady,
    MediaRenderRequested,
    MessageEnvelope,
    MessageType,
    ResearchTopicRequested,
    TrendScanRequested,
)
from packages.database.models import OutboxMessage, Script, Topic
from packages.database.session import database_session_factory
from packages.domain.enums import Platform
from packages.observability.logging import configure_logging
from packages.publication.policy import NoPublicationSlot, PublishingPaused
from packages.publication.repository import PublicationRepository
from packages.publication.service import (
    DuplicatePublicationError,
    PublicationPlanningService,
    PublicationQualityError,
)
from packages.runtime.streams import (
    EVENTS_STREAM,
    MEDIA_COMMAND_STREAM,
    RESEARCH_COMMAND_STREAM,
    SMOKE_IDEMPOTENCY_PREFIX,
    TREND_COMMAND_STREAM,
    close_redis_client,
    message_json_from_stream_fields,
    publish_envelope,
    redis_client,
)
from packages.settings.config import get_settings
from packages.trends.repository import TrendRepository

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


class TrendScanCreated(BaseModel):
    status: Literal["queued"]
    command_stream: str
    command_message_id: uuid.UUID
    correlation_id: uuid.UUID
    duplicate: bool = False


class ResearchTopicCreated(BaseModel):
    status: Literal["queued"]
    command_stream: str
    command_message_id: uuid.UUID
    correlation_id: uuid.UUID
    duplicate: bool = False


class MediaRenderCreated(BaseModel):
    status: Literal["queued"]
    command_stream: str
    command_message_id: uuid.UUID
    correlation_id: uuid.UUID
    duplicate: bool = False


class PublicationPlanRequest(BaseModel):
    media_asset_id: uuid.UUID
    platforms: list[Literal["youtube", "tiktok"]]
    earliest_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PublicationPlanSummary(BaseModel):
    publication_id: uuid.UUID
    platform: Literal["youtube", "tiktok"]
    scheduled_at: datetime
    scheduling_reason: str


class TikTokPublicationConsentRequest(BaseModel):
    consent_granted: Literal[True]
    creator_username: str = Field(min_length=1, max_length=64)
    privacy_level: Literal[
        "PUBLIC_TO_EVERYONE",
        "FOLLOWER_OF_CREATOR",
        "MUTUAL_FOLLOW_FRIENDS",
        "SELF_ONLY",
    ]
    disable_comment: bool = False
    disable_duet: bool = False
    disable_stitch: bool = False


class PublicationRetryCreated(BaseModel):
    status: Literal["queued"]
    publication_id: uuid.UUID
    duplicate: bool = False


class PublicationRetryRepository(Protocol):
    async def requeue(
        self,
        publication_id: uuid.UUID,
        *,
        idempotency_key: str,
        tiktok_consent: dict[str, object] | None,
    ) -> bool: ...


class TrendCandidateSummary(BaseModel):
    id: uuid.UUID
    title: str
    category: str
    status: str
    source: str
    trend_score: Decimal
    risk_score: Decimal
    last_seen_at: datetime
    score_explanation: dict[str, object]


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
    try:
        session_factory = database_session_factory()
        async with session_factory() as session:
            await session.execute(text("SELECT 1"))
        client = redis_client()
        try:
            await client.ping()  # pyright: ignore[reportUnknownMemberType]
        finally:
            await close_redis_client(client)
    except Exception as exc:
        logger.warning("readiness_check_failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Required infrastructure is unavailable.",
        ) from exc
    return {"status": "ready", "service": "api"}


@app.post(
    "/commands/trend-scan",
    response_model=TrendScanCreated,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["commands"],
)
async def create_trend_scan(
    request: TrendScanRequested,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ],
) -> TrendScanCreated:
    correlation_id = uuid.uuid4()
    command = MessageEnvelope[TrendScanRequested](
        message_type=MessageType.TREND_SCAN_REQUESTED,
        producer="api",
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        payload=request,
    )
    session_factory = database_session_factory()
    async with session_factory() as session, session.begin():
        inserted_id = await session.scalar(
            insert(OutboxMessage)
            .values(
                id=uuid.uuid4(),
                message_type=command.message_type.value,
                idempotency_key=idempotency_key,
                payload=command.model_dump(mode="json"),
                correlation_id=correlation_id,
                attempt=0,
            )
            .on_conflict_do_nothing(index_elements=[OutboxMessage.idempotency_key])
            .returning(OutboxMessage.id)
        )
        if inserted_id is None:
            existing = await session.scalar(
                select(OutboxMessage).where(OutboxMessage.idempotency_key == idempotency_key)
            )
            if existing is None:
                raise RuntimeError("idempotent command insert did not return the existing row")
            if existing.message_type != MessageType.TREND_SCAN_REQUESTED:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key is already used by another command.",
                )
            existing_command = MessageEnvelope[TrendScanRequested].model_validate(existing.payload)
            return TrendScanCreated(
                status="queued",
                command_stream=TREND_COMMAND_STREAM,
                command_message_id=existing_command.message_id,
                correlation_id=existing_command.correlation_id,
                duplicate=True,
            )

    logger.info(
        "trend_scan_queued",
        extra={
            "correlation_id": str(correlation_id),
            "message_id": str(command.message_id),
        },
    )
    return TrendScanCreated(
        status="queued",
        command_stream=TREND_COMMAND_STREAM,
        command_message_id=command.message_id,
        correlation_id=correlation_id,
    )


@app.post(
    "/commands/research-topic",
    response_model=ResearchTopicCreated,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["commands"],
)
async def create_topic_research(
    request: ResearchTopicRequested,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ],
) -> ResearchTopicCreated:
    correlation_id = uuid.uuid4()
    command = MessageEnvelope[ResearchTopicRequested](
        message_type=MessageType.RESEARCH_TOPIC_REQUESTED,
        producer="api",
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        payload=request,
    )
    session_factory = database_session_factory()
    async with session_factory() as session, session.begin():
        topic_exists = await session.scalar(select(Topic.id).where(Topic.id == request.topic_id))
        if topic_exists is None:
            raise HTTPException(status_code=404, detail="Topic not found.")
        inserted_id = await session.scalar(
            insert(OutboxMessage)
            .values(
                id=uuid.uuid4(),
                message_type=command.message_type.value,
                idempotency_key=idempotency_key,
                payload=command.model_dump(mode="json"),
                correlation_id=correlation_id,
                attempt=0,
            )
            .on_conflict_do_nothing(index_elements=[OutboxMessage.idempotency_key])
            .returning(OutboxMessage.id)
        )
        if inserted_id is None:
            existing = await session.scalar(
                select(OutboxMessage).where(OutboxMessage.idempotency_key == idempotency_key)
            )
            if existing is None:
                raise RuntimeError("idempotent command insert did not return the existing row")
            if existing.message_type != MessageType.RESEARCH_TOPIC_REQUESTED:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key is already used by another command.",
                )
            existing_command = MessageEnvelope[ResearchTopicRequested].model_validate(
                existing.payload
            )
            return ResearchTopicCreated(
                status="queued",
                command_stream=RESEARCH_COMMAND_STREAM,
                command_message_id=existing_command.message_id,
                correlation_id=existing_command.correlation_id,
                duplicate=True,
            )

    logger.info(
        "topic_research_queued",
        extra={
            "correlation_id": str(correlation_id),
            "message_id": str(command.message_id),
            "topic_id": str(request.topic_id),
        },
    )
    return ResearchTopicCreated(
        status="queued",
        command_stream=RESEARCH_COMMAND_STREAM,
        command_message_id=command.message_id,
        correlation_id=correlation_id,
    )


@app.post(
    "/commands/media-render",
    response_model=MediaRenderCreated,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["commands"],
)
async def create_media_render(
    request: MediaRenderRequested,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ],
) -> MediaRenderCreated:
    if not request.paid_media_approved:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Paid media rendering requires explicit approval.",
        )
    if not request.storyboard_approved:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Media rendering requires an approved semantic storyboard.",
        )
    correlation_id = uuid.uuid4()
    command = MessageEnvelope[MediaRenderRequested](
        message_type=MessageType.MEDIA_RENDER_REQUESTED,
        producer="api",
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        payload=request,
    )
    session_factory = database_session_factory()
    async with session_factory() as session, session.begin():
        script = await session.get(Script, request.script_id)
        if script is None or script.topic_id != request.topic_id:
            raise HTTPException(status_code=404, detail="Topic/script pair not found.")
        inserted_id = await session.scalar(
            insert(OutboxMessage)
            .values(
                id=uuid.uuid4(),
                message_type=command.message_type.value,
                idempotency_key=idempotency_key,
                payload=command.model_dump(mode="json"),
                correlation_id=correlation_id,
                attempt=0,
            )
            .on_conflict_do_nothing(index_elements=[OutboxMessage.idempotency_key])
            .returning(OutboxMessage.id)
        )
        if inserted_id is None:
            existing = await session.scalar(
                select(OutboxMessage).where(OutboxMessage.idempotency_key == idempotency_key)
            )
            if existing is None:
                raise RuntimeError("idempotent command insert did not return the existing row")
            if existing.message_type != MessageType.MEDIA_RENDER_REQUESTED:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key is already used by another command.",
                )
            existing_command = MessageEnvelope[MediaRenderRequested].model_validate(
                existing.payload
            )
            return MediaRenderCreated(
                status="queued",
                command_stream=MEDIA_COMMAND_STREAM,
                command_message_id=existing_command.message_id,
                correlation_id=existing_command.correlation_id,
                duplicate=True,
            )

    logger.info(
        "media_render_queued",
        extra={
            "correlation_id": str(correlation_id),
            "message_id": str(command.message_id),
            "topic_id": str(request.topic_id),
            "script_id": str(request.script_id),
            "maximum_provider_cost_usd": str(request.maximum_provider_cost_usd),
            "maximum_generated_images": request.maximum_generated_images,
        },
    )
    return MediaRenderCreated(
        status="queued",
        command_stream=MEDIA_COMMAND_STREAM,
        command_message_id=command.message_id,
        correlation_id=correlation_id,
    )


@app.post(
    "/publications/plan",
    response_model=list[PublicationPlanSummary],
    status_code=status.HTTP_201_CREATED,
    tags=["publications"],
)
async def plan_publications(
    request: PublicationPlanRequest,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=200),
    ],
) -> list[PublicationPlanSummary]:
    repository = PublicationRepository(database_session_factory())
    try:
        context = await repository.load_context(request.media_asset_id)
        plans = await PublicationPlanningService(repository).plan(
            context,
            platforms=tuple(Platform(value) for value in request.platforms),
            earliest_at=request.earliest_at,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (DuplicatePublicationError, PublishingPaused, NoPublicationSlot) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PublicationQualityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return [
        PublicationPlanSummary(
            publication_id=plan.publication_id,
            platform=plan.platform.value,
            scheduled_at=plan.scheduled_at,
            scheduling_reason=plan.variant.scheduling_reason,
        )
        for plan in plans
    ]


@app.post(
    "/publications/{publication_id}/retry",
    response_model=PublicationRetryCreated,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["publications"],
)
async def retry_publication(
    publication_id: uuid.UUID,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=200),
    ],
    consent: TikTokPublicationConsentRequest | None = None,
) -> PublicationRetryCreated:
    repository = cast(
        PublicationRetryRepository,
        PublicationRepository(database_session_factory()),
    )
    try:
        duplicate = await repository.requeue(
            publication_id,
            idempotency_key=idempotency_key,
            tiktok_consent=(consent.model_dump(mode="json") if consent is not None else None),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DuplicatePublicationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PublicationRetryCreated(
        status="queued",
        publication_id=publication_id,
        duplicate=duplicate,
    )


@app.get(
    "/trends/candidates",
    response_model=list[TrendCandidateSummary],
    tags=["trends"],
)
async def list_trend_candidates(limit: int = 20) -> list[TrendCandidateSummary]:
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="Limit must be between 1 and 100.")
    repository = TrendRepository(database_session_factory())
    candidates = await repository.promising_candidates(limit)
    return [
        TrendCandidateSummary(
            id=candidate.id,
            title=candidate.title,
            category=candidate.category,
            status=candidate.status.value,
            source=candidate.source_kind.value,
            trend_score=candidate.trend_score,
            risk_score=candidate.risk_score,
            last_seen_at=candidate.last_seen_at,
            score_explanation=candidate.score_explanation,
        )
        for candidate in candidates
    ]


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
