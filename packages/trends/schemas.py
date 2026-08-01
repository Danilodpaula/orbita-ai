from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from packages.domain.enums import TrendCandidateStatus, TrendSourceKind


class TrendModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TrendMetrics(TrendModel):
    views: int = Field(default=0, ge=0)
    likes: int = Field(default=0, ge=0)
    comments: int = Field(default=0, ge=0)
    shares: int = Field(default=0, ge=0)
    rank: int | None = Field(default=None, ge=1)
    raw: dict[str, Any] = Field(default_factory=dict)


class RawTrendSignal(TrendModel):
    source_kind: TrendSourceKind
    external_id: str | None = None
    title: str = Field(min_length=1, max_length=500)
    url: str = Field(pattern=r"^https?://")
    category: str = Field(min_length=1, max_length=100)
    captured_at: datetime
    published_at: datetime | None = None
    author: str | None = Field(default=None, max_length=255)
    description: str | None = None
    country: str = Field(default="BR", min_length=2, max_length=2)
    language: str = Field(default="pt-BR", min_length=2, max_length=10)
    metrics: TrendMetrics = Field(default_factory=TrendMetrics)
    keywords: tuple[str, ...] = ()
    risk_flags: tuple[str, ...] = ()


class NormalizedTrendSignal(TrendModel):
    source_kind: TrendSourceKind
    stable_key: str = Field(min_length=64, max_length=64)
    external_id: str | None
    title: str
    normalized_title: str
    canonical_url: str
    category: str
    captured_at: datetime
    published_at: datetime | None
    author: str | None
    description: str | None
    country: str
    language: str
    metrics: TrendMetrics
    keywords: tuple[str, ...]
    risk_flags: tuple[str, ...]
    entity_names: tuple[str, ...]


class TrendScore(TrendModel):
    total: float = Field(ge=0, le=100)
    risk: float = Field(ge=0, le=100)
    velocity_per_hour: float = Field(ge=0)
    acceleration_per_hour: float
    explanation: dict[str, float]


class EvaluatedTrend(TrendModel):
    signal: NormalizedTrendSignal
    cluster_key: str = Field(min_length=64, max_length=64)
    score: TrendScore
    status: TrendCandidateStatus
    rejection_reason: str | None = None
