import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.database.base import Base
from packages.domain.enums import (
    MediaStatus,
    MediaType,
    Platform,
    PublicationStatus,
    ScriptStatus,
    SourceType,
    TopicStatus,
    TrendCandidateStatus,
    TrendSourceKind,
)

trend_candidate_entities = Table(
    "trend_candidate_entities",
    Base.metadata,
    Column(  # pyright: ignore[reportUnknownArgumentType]
        "candidate_id",
        Uuid,
        ForeignKey("trend_candidates.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(  # pyright: ignore[reportUnknownArgumentType]
        "entity_id",
        Uuid,
        ForeignKey("trend_entities.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Topic(TimestampMixin, Base):
    __tablename__ = "topics"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[TopicStatus] = mapped_column(
        Enum(TopicStatus, name="topic_status"),
        default=TopicStatus.DISCOVERED,
        nullable=False,
    )
    trend_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    risk_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    desired_publish_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accumulated_cost_brl: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        default=Decimal("0.00"),
        nullable=False,
    )
    extra_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    sources: Mapped[list["Source"]] = relationship(back_populates="topic")
    scripts: Mapped[list["Script"]] = relationship(back_populates="topic")


class TrendCluster(TimestampMixin, Base):
    __tablename__ = "trend_clusters"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    cluster_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    representative_title: Mapped[str] = mapped_column(String(500), nullable=False)

    candidates: Mapped[list["TrendCandidate"]] = relationship(back_populates="cluster")


class TrendEntity(TimestampMixin, Base):
    __tablename__ = "trend_entities"
    __table_args__ = (UniqueConstraint("normalized_name", "entity_type"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(50), default="keyword", nullable=False)

    candidates: Mapped[list["TrendCandidate"]] = relationship(
        secondary=trend_candidate_entities,
        back_populates="entities",
    )


class TrendCandidate(TimestampMixin, Base):
    __tablename__ = "trend_candidates"
    __table_args__ = (UniqueConstraint("source_kind", "stable_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("trend_clusters.id", ondelete="SET NULL"),
        index=True,
    )
    topic_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("topics.id", ondelete="SET NULL"),
        unique=True,
        index=True,
    )
    source_kind: Mapped[TrendSourceKind] = mapped_column(
        Enum(TrendSourceKind, name="trend_source_kind"),
        nullable=False,
    )
    stable_key: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    normalized_title: Mapped[str] = mapped_column(String(500), nullable=False, index=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    country: Mapped[str] = mapped_column(String(2), default="BR", nullable=False)
    language: Mapped[str] = mapped_column(String(10), default="pt-BR", nullable=False)
    status: Mapped[TrendCandidateStatus] = mapped_column(
        Enum(TrendCandidateStatus, name="trend_candidate_status"),
        default=TrendCandidateStatus.CANDIDATE,
        nullable=False,
        index=True,
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trend_score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    risk_score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    score_explanation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    transformation_version: Mapped[str] = mapped_column(String(50), nullable=False)
    extra_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    cluster: Mapped[TrendCluster | None] = relationship(back_populates="candidates")
    topic: Mapped[Topic | None] = relationship()
    snapshots: Mapped[list["TrendSnapshot"]] = relationship(back_populates="candidate")
    entities: Mapped[list[TrendEntity]] = relationship(
        secondary=trend_candidate_entities,
        back_populates="candidates",
    )


class TrendSnapshot(Base):
    __tablename__ = "trend_snapshots"
    __table_args__ = (UniqueConstraint("candidate_id", "captured_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trend_candidates.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    views: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    likes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    comments: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    shares: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rank: Mapped[int | None] = mapped_column(Integer)
    velocity_per_hour: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    acceleration_per_hour: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    raw_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    candidate: Mapped[TrendCandidate] = relationship(back_populates="snapshots")


class Source(TimestampMixin, Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("topic_id", "content_hash"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    topic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    source_type: Mapped[SourceType] = mapped_column(
        Enum(SourceType, name="source_type"),
        nullable=False,
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    credibility_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    extracted_claims: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        default=list,
        nullable=False,
    )

    topic: Mapped[Topic] = relationship(back_populates="sources")


class Script(TimestampMixin, Base):
    __tablename__ = "scripts"
    __table_args__ = (UniqueConstraint("topic_id", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    topic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ScriptStatus] = mapped_column(
        Enum(ScriptStatus, name="script_status"),
        default=ScriptStatus.DRAFT,
        nullable=False,
    )
    language: Mapped[str] = mapped_column(String(10), default="pt-BR", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    quality_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    gate_result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    topic: Mapped[Topic] = relationship(back_populates="scripts")
    media_assets: Mapped[list["MediaAsset"]] = relationship(back_populates="script")


class MediaAsset(TimestampMixin, Base):
    __tablename__ = "media_assets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    script_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scripts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    media_type: Mapped[MediaType] = mapped_column(
        Enum(MediaType, name="media_type"),
        nullable=False,
    )
    status: Mapped[MediaStatus] = mapped_column(
        Enum(MediaStatus, name="media_status"),
        default=MediaStatus.PENDING,
        nullable=False,
    )
    storage_key: Mapped[str | None] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(String(100))
    checksum_sha256: Mapped[str | None] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    license_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    generation_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    script: Mapped[Script] = relationship(back_populates="media_assets")
    publications: Mapped[list["Publication"]] = relationship(back_populates="media_asset")


class Publication(TimestampMixin, Base):
    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint("platform", "idempotency_key"),
        UniqueConstraint("platform", "external_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    media_asset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("media_assets.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    platform: Mapped[Platform] = mapped_column(
        Enum(Platform, name="platform"),
        nullable=False,
    )
    status: Mapped[PublicationStatus] = mapped_column(
        Enum(PublicationStatus, name="publication_status"),
        default=PublicationStatus.SCHEDULED,
        nullable=False,
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_id: Mapped[str | None] = mapped_column(String(255))
    external_url: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    metadata_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)

    media_asset: Mapped[MediaAsset] = relationship(back_populates="publications")
    metrics: Mapped[list["Metric"]] = relationship(back_populates="publication")


class Metric(Base):
    __tablename__ = "metrics"
    __table_args__ = (UniqueConstraint("publication_id", "captured_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    publication_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("publications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    views: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    likes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    comments: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    shares: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    followers_gained: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    retention_3s: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    average_percentage_viewed: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    raw_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    publication: Mapped[Publication] = relationship(back_populates="metrics")


class OutboxMessage(Base):
    __tablename__ = "outbox_messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    message_type: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    correlation_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)


class ProcessedMessage(Base):
    __tablename__ = "processed_messages"

    message_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    consumer: Mapped[str] = mapped_column(String(100), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class UsageRecord(Base):
    __tablename__ = "usage_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    topic_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("topics.id", ondelete="SET NULL"),
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    operation: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit: Mapped[str] = mapped_column(String(50), nullable=False)
    cost_brl: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    extra_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
