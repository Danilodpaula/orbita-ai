from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from packages.domain.enums import SourceType

TRACKING_QUERY_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


def _canonical_evidence_url(value: str) -> str:
    parsed = urlparse(value.strip())
    host = parsed.netloc.casefold()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/") or "/"
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_") and key.casefold() not in TRACKING_QUERY_KEYS
        )
    )
    return f"{host}{path}?{query}" if query else f"{host}{path}"


class ResearchedSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=12, max_length=2_000)
    title: str = Field(min_length=3, max_length=500)
    source_type: SourceType
    published_at: datetime | None = None
    claims: list[str] = Field(min_length=1, max_length=10)
    credibility_score: float = Field(
        ge=0,
        le=100,
        description="Pontuação de credibilidade entre 0 e 100.",
    )
    accessed_at: datetime
    valid_until: datetime

    @field_validator("url")
    @classmethod
    def validate_http_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("source URL must use HTTP or HTTPS")
        return value

    @field_validator("credibility_score", mode="before")
    @classmethod
    def normalize_credibility_score(cls, value: object) -> object:
        if isinstance(value, int | float) and 0 <= value <= 1:
            return value * 100
        return value

    @model_validator(mode="after")
    def validity_must_follow_access(self) -> ResearchedSource:
        if self.valid_until <= self.accessed_at:
            raise ValueError("source validity must end after access time")
        return self


class ScriptHook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=15, max_length=220)
    angle: str = Field(min_length=10, max_length=200)
    score: float = Field(ge=0, le=100)


class FactualClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=10, max_length=500)
    evidence_urls: list[str] = Field(min_length=1, max_length=4)
    confidence_score: float = Field(ge=0, le=100)
    sensitive: bool = False


class ScriptScene(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1, le=18)
    narration: str = Field(min_length=15, max_length=800)
    visual_direction: str = Field(min_length=20, max_length=600)
    evidence_urls: list[str] = Field(min_length=1, max_length=4)
    on_screen_text: str = Field(default="", max_length=80)
    duration_seconds: int = Field(ge=2, le=6)


class EditorialGate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool
    confidence_score: float = Field(ge=0, le=100)
    rejection_reasons: list[str] = Field(default_factory=list, max_length=10)


class PublicationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=20, max_length=100)
    description: str = Field(min_length=50, max_length=1_000)
    hashtags: list[str] = Field(min_length=3, max_length=8)
    ai_disclosure: str = Field(min_length=20, max_length=240)

    @field_validator("hashtags")
    @classmethod
    def validate_hashtags(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if len({value.casefold() for value in normalized}) != len(normalized):
            raise ValueError("hashtags must be unique")
        if any(not value.startswith("#") or " " in value for value in normalized):
            raise ValueError("hashtags must start with # and contain no spaces")
        return normalized


class ResearchArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=50, max_length=4_000)
    sources: list[ResearchedSource] = Field(min_length=2, max_length=10)
    contradictions_found: bool
    contradiction_notes: list[str] = Field(default_factory=list, max_length=10)
    factual_claims: list[FactualClaim] = Field(min_length=2, max_length=15)
    hooks: list[ScriptHook] = Field(min_length=3, max_length=3)
    selected_hook: str = Field(min_length=15, max_length=220)
    script: str = Field(min_length=240, max_length=3_000)
    scenes: list[ScriptScene] = Field(min_length=14, max_length=18)
    publication_metadata: PublicationMetadata
    estimated_duration_seconds: int = Field(ge=50, le=65)
    quality_score: float = Field(
        ge=0,
        le=100,
        description="Pontuação de qualidade editorial entre 0 e 100.",
    )
    editorial_gate: EditorialGate

    @field_validator("quality_score", mode="before")
    @classmethod
    def normalize_quality_score(cls, value: object) -> object:
        if isinstance(value, int | float) and 0 <= value <= 1:
            return value * 100
        return value

    @model_validator(mode="after")
    def sources_must_span_distinct_domains(self) -> ResearchArtifact:
        domains = {urlparse(source.url).netloc.casefold() for source in self.sources}
        if len(domains) < 2:
            raise ValueError("research must use at least two distinct source domains")
        source_urls = {source.url for source in self.sources}
        canonical_sources = {_canonical_evidence_url(url): url for url in source_urls}
        for claim in self.factual_claims:
            claim.evidence_urls = [
                canonical_sources.get(_canonical_evidence_url(url), url)
                for url in claim.evidence_urls
            ]
        for scene in self.scenes:
            scene.evidence_urls = [
                canonical_sources.get(_canonical_evidence_url(url), url)
                for url in scene.evidence_urls
            ]
        referenced_urls = {url for claim in self.factual_claims for url in claim.evidence_urls} | {
            url for scene in self.scenes for url in scene.evidence_urls
        }
        if not referenced_urls <= source_urls:
            raise ValueError("claims and scenes may reference only declared source URLs")
        if self.selected_hook not in {hook.text for hook in self.hooks}:
            raise ValueError("selected hook must be one of the proposed hooks")
        if len(self.selected_hook.split()) > 12:
            raise ValueError("selected hook must contain at most 12 words")
        if [scene.position for scene in self.scenes] != list(range(1, len(self.scenes) + 1)):
            raise ValueError("scene positions must be sequential")
        if self.scenes[0].duration_seconds > 3:
            raise ValueError("opening scene must last no more than three seconds")
        scene_text = " ".join(scene.narration for scene in self.scenes)
        if not scene_text.casefold().startswith(self.selected_hook.casefold()):
            raise ValueError("approved scene narration must start with the selected hook")
        self.script = scene_text
        scene_duration = sum(scene.duration_seconds for scene in self.scenes)
        if abs(scene_duration - self.estimated_duration_seconds) > 3:
            raise ValueError("scene durations must match the estimated script duration")
        return self


@dataclass(frozen=True, slots=True)
class TopicContext:
    id: uuid.UUID
    title: str
    description: str | None
    category: str
    trend_score: Decimal | None
    risk_score: Decimal | None


@dataclass(frozen=True, slots=True)
class ProviderUsage:
    response_id: str
    request_id: str | None
    model: str
    input_tokens: int
    output_tokens: int
    web_search_calls: int

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class ProviderResult:
    artifact: ResearchArtifact
    usage: ProviderUsage
