from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from packages.domain.enums import SourceType

TRACKING_QUERY_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


def _normalize_percentage(value: object) -> object:
    if isinstance(value, int | float) and 0 <= value <= 1:
        return value * 100
    return value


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
    supporting_excerpts: list[str] = Field(min_length=1, max_length=10)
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
        return _normalize_percentage(value)

    @field_validator("supporting_excerpts")
    @classmethod
    def supporting_excerpts_must_be_short(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value for value in normalized):
            raise ValueError("supporting excerpts cannot be blank")
        if any(len(value.split()) > 25 for value in normalized):
            raise ValueError("supporting excerpts must contain at most 25 words")
        return normalized

    @model_validator(mode="after")
    def validity_must_follow_access(self) -> ResearchedSource:
        if self.accessed_at.utcoffset() is None or self.valid_until.utcoffset() is None:
            raise ValueError("source access and validity timestamps must include a timezone")
        if self.valid_until <= self.accessed_at:
            raise ValueError("source validity must end after access time")
        return self


class ScriptHook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=15, max_length=220)
    angle: str = Field(min_length=10, max_length=200)
    score: float = Field(ge=0, le=100)

    @field_validator("score", mode="before")
    @classmethod
    def normalize_score(cls, value: object) -> object:
        return _normalize_percentage(value)


class HookEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hook: str = Field(min_length=15, max_length=220)
    score: float = Field(ge=0, le=100)
    justification: str = Field(min_length=20, max_length=500)

    @field_validator("score", mode="before")
    @classmethod
    def normalize_score(cls, value: object) -> object:
        return _normalize_percentage(value)


class HookSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected_hook: str = Field(min_length=15, max_length=220)
    justification: str = Field(min_length=30, max_length=800)
    evaluations: list[HookEvaluation] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def selected_hook_must_be_evaluated(self) -> HookSelection:
        evaluated = [evaluation.hook for evaluation in self.evaluations]
        if len(set(evaluated)) != 3:
            raise ValueError("hook evaluations must contain three distinct hooks")
        if self.selected_hook not in evaluated:
            raise ValueError("selected hook must be present in the independent evaluations")
        return self


class EntityRelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=200)
    predicate: str = Field(min_length=1, max_length=200)
    object: str = Field(min_length=1, max_length=200)


class FactualClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=10, max_length=500)
    evidence_urls: list[str] = Field(min_length=1, max_length=4)
    confidence_score: float = Field(ge=0, le=100)
    sensitive: bool = False
    kind: Literal["confirmed_fact", "inference"] = "confirmed_fact"
    risk_category: Literal[
        "none",
        "accusation",
        "medical_advice",
        "legal_advice",
        "financial_advice",
        "tragedy",
    ] = "none"
    requires_corroboration: bool = False
    verified_values: list[str] = Field(default_factory=list, max_length=12)
    verified_relations: list[EntityRelation] = Field(
        default_factory=list[EntityRelation],
        max_length=8,
    )
    inference_basis: str | None = Field(default=None, max_length=500)

    @field_validator("confidence_score", mode="before")
    @classmethod
    def normalize_confidence_score(cls, value: object) -> object:
        return _normalize_percentage(value)

    @model_validator(mode="after")
    def validate_classification(self) -> FactualClaim:
        if self.kind == "inference" and not self.inference_basis:
            raise ValueError("inferences must declare their evidence-based reasoning")
        if self.kind == "confirmed_fact" and self.inference_basis:
            raise ValueError("confirmed facts cannot carry an inference basis")
        if self.risk_category != "none":
            self.sensitive = True
        return self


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

    @field_validator("confidence_score", mode="before")
    @classmethod
    def normalize_confidence_score(cls, value: object) -> object:
        return _normalize_percentage(value)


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


class ResearchDossier(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=50, max_length=4_000)
    sources: list[ResearchedSource] = Field(min_length=2, max_length=10)
    contradictions_found: bool
    contradiction_notes: list[str] = Field(default_factory=list, max_length=10)
    factual_claims: list[FactualClaim] = Field(min_length=2, max_length=15)
    hooks: list[ScriptHook] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def evidence_must_be_traceable(self) -> ResearchDossier:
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
        referenced_urls = {url for claim in self.factual_claims for url in claim.evidence_urls}
        if not referenced_urls <= source_urls:
            raise ValueError("claims may reference only declared source URLs")
        if len({hook.text for hook in self.hooks}) != 3:
            raise ValueError("research must provide three distinct hook alternatives")
        if any(len(hook.text.split()) > 12 for hook in self.hooks):
            raise ValueError("hook alternatives must contain at most 12 words")
        if self.contradictions_found and not self.contradiction_notes:
            raise ValueError("material contradictions require explanatory notes")
        return self


class ScriptPackage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hook_selection: HookSelection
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
        return _normalize_percentage(value)

    @model_validator(mode="after")
    def script_must_match_scenes_and_selection(self) -> ScriptPackage:
        if [scene.position for scene in self.scenes] != list(range(1, len(self.scenes) + 1)):
            raise ValueError("scene positions must be sequential")
        if self.scenes[0].duration_seconds > 3:
            raise ValueError("opening scene must last no more than three seconds")
        scene_text = " ".join(scene.narration for scene in self.scenes)
        if not scene_text.casefold().startswith(self.hook_selection.selected_hook.casefold()):
            raise ValueError("approved scene narration must start with the selected hook")
        self.script = scene_text
        scene_duration = sum(scene.duration_seconds for scene in self.scenes)
        if abs(scene_duration - self.estimated_duration_seconds) > 3:
            raise ValueError("scene durations must match the estimated script duration")
        return self


class ResearchArtifact(ResearchDossier):
    hook_selection: HookSelection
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
        return _normalize_percentage(value)

    @model_validator(mode="after")
    def sources_must_span_distinct_domains(self) -> ResearchArtifact:
        source_urls = {source.url for source in self.sources}
        canonical_sources = {_canonical_evidence_url(url): url for url in source_urls}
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
        if self.hook_selection.selected_hook != self.selected_hook:
            raise ValueError("selected hook must match the independent hook selection")
        if {evaluation.hook for evaluation in self.hook_selection.evaluations} != {
            hook.text for hook in self.hooks
        }:
            raise ValueError("independent hook evaluations must cover all proposed hooks")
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
    operation: Literal["research_dossier", "hook_selection_script"]
    prompt_version: str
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
    usages: tuple[ProviderUsage, ...]


@dataclass(frozen=True, slots=True)
class ProviderCharge:
    usage: ProviderUsage
    cost_usd: Decimal
    cost_brl: Decimal
