import uuid
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field


class MessageType(StrEnum):
    TREND_SCAN_REQUESTED = "trend.scan.requested"
    TOPIC_DISCOVERED = "topic.discovered"
    RESEARCH_TOPIC_REQUESTED = "research.topic.requested"
    RESEARCH_COMPLETED = "research.completed"
    SCRIPT_READY = "script.ready"
    MEDIA_RENDER_REQUESTED = "media.render.requested"
    MEDIA_READY = "media.ready"
    PUBLICATION_PUBLISH_REQUESTED = "publication.publish.requested"
    PUBLICATION_COMPLETED = "publication.completed"
    PUBLICATION_FAILED = "publication.failed"
    PUBLICATION_DEFERRED = "publication.deferred"
    METRICS_COLLECT_REQUESTED = "metrics.collect.requested"
    METRICS_CAPTURED = "metrics.captured"


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TrendScanRequested(ContractModel):
    categories: list[str] = Field(min_length=1)
    country: str = "BR"
    language: str = "pt-BR"
    limit: int = Field(default=20, ge=1, le=100)


class TopicDiscovered(ContractModel):
    topic_id: uuid.UUID
    title: str
    category: str
    trend_score: float = Field(ge=0, le=100)
    source_count: int = Field(default=1, ge=1)
    score_explanation: dict[str, float] = Field(default_factory=dict)


class ResearchTopicRequested(ContractModel):
    topic_id: uuid.UUID
    minimum_sources: int = Field(default=2, ge=2, le=10)
    preferred_sources: int = Field(default=3, ge=2, le=10)


class ResearchCompleted(ContractModel):
    topic_id: uuid.UUID
    source_ids: list[uuid.UUID] = Field(min_length=2)
    contradictions_found: bool = False


class ScriptReady(ContractModel):
    topic_id: uuid.UUID
    script_id: uuid.UUID
    quality_score: float = Field(ge=0, le=100)


class MediaRenderRequested(ContractModel):
    topic_id: uuid.UUID
    script_id: uuid.UUID
    width: int = 1080
    height: int = 1920
    minimum_duration_seconds: int = 50
    maximum_duration_seconds: int = 65
    paid_media_approved: bool = False
    storyboard_approved: bool = False
    maximum_provider_cost_usd: Decimal = Field(
        default=Decimal("3.50"),
        ge=Decimal("0.01"),
        le=Decimal("3.50"),
    )
    maximum_generated_images: int = Field(default=12, ge=0, le=12)


class MediaReady(ContractModel):
    topic_id: uuid.UUID
    script_id: uuid.UUID
    media_asset_id: uuid.UUID
    checksum_sha256: str = Field(min_length=64, max_length=64)


class PublicationPublishRequested(ContractModel):
    publication_id: uuid.UUID
    media_asset_id: uuid.UUID
    platform: Literal["youtube", "tiktok"]
    minimum_quality_score: int = Field(default=85, ge=0, le=100)


class PublicationCompleted(ContractModel):
    publication_id: uuid.UUID
    platform: Literal["youtube", "tiktok"]
    external_id: str
    external_url: str
    provider_status: str | None = None


class PublicationFailed(ContractModel):
    publication_id: uuid.UUID
    platform: Literal["youtube", "tiktok"]
    retryable: bool
    error_code: str


class PublicationDeferred(ContractModel):
    publication_id: uuid.UUID
    platform: Literal["youtube", "tiktok"]
    reason_code: str
    action_required: bool = True


class MetricsCollectRequested(ContractModel):
    publication_id: uuid.UUID
    platform: Literal["youtube", "tiktok"]


class MetricsCaptured(ContractModel):
    publication_id: uuid.UUID
    metric_id: uuid.UUID
    captured_at: datetime


PayloadT = TypeVar("PayloadT", bound=ContractModel)


class MessageEnvelope(ContractModel, Generic[PayloadT]):
    message_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    message_type: MessageType
    schema_version: Literal[1] = 1
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    producer: str = Field(min_length=1, max_length=100)
    correlation_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    causation_id: uuid.UUID | None = None
    trace_id: str | None = Field(default=None, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=255)
    attempt: int = Field(default=1, ge=1)
    payload: PayloadT
