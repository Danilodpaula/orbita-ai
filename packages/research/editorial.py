from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from packages.research.schemas import ResearchArtifact


class EditorialDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class EditorialThresholds(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    minimum_source_count: int = Field(default=2, ge=2, le=10)
    minimum_confidence_score: float = Field(default=85, ge=0, le=100)
    minimum_quality_score: float = Field(default=85, ge=0, le=100)


class EditorialAuditReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = 1
    evaluated_at: datetime
    thresholds: EditorialThresholds
    decision: EditorialDecision
    confidence_score: float = Field(ge=0, le=100)
    source_score: float = Field(ge=0, le=100)
    factual_score: float = Field(ge=0, le=100)
    safety_score: float = Field(ge=0, le=100)
    rejection_reasons: list[str] = Field(default_factory=list, max_length=20)
    warnings: list[str] = Field(default_factory=list, max_length=20)


def _source_text(artifact: ResearchArtifact, evidence_url: str) -> str:
    source = next((item for item in artifact.sources if item.url == evidence_url), None)
    if source is None:
        return ""
    return " ".join((*source.claims, *source.supporting_excerpts)).casefold()


def audit_artifact(
    artifact: ResearchArtifact,
    *,
    thresholds: EditorialThresholds,
    evaluated_at: datetime | None = None,
) -> EditorialAuditReport:
    evaluated_at = evaluated_at or datetime.now(UTC)
    reasons: list[str] = []
    warnings: list[str] = []

    source_domains = {urlparse(source.url).netloc.casefold() for source in artifact.sources}
    if (
        len(artifact.sources) < thresholds.minimum_source_count
        or len(source_domains) < thresholds.minimum_source_count
    ):
        reasons.append("minimum independent source count was not met")
    if artifact.quality_score < thresholds.minimum_quality_score:
        reasons.append("research quality score is below the configured minimum")
    expired_sources = [
        source.url for source in artifact.sources if source.valid_until <= evaluated_at
    ]
    if expired_sources:
        reasons.append("research contains one or more expired source validity windows")
    if artifact.contradictions_found:
        reasons.append("material contradictions were reported")
    if not artifact.editorial_gate.approved:
        reasons.append("provider editorial gate rejected the artifact")
    if artifact.editorial_gate.confidence_score < thresholds.minimum_confidence_score:
        reasons.append("provider confidence is below the configured minimum")

    excerpt_coverage = sum(bool(source.supporting_excerpts) for source in artifact.sources)
    source_score = 70.0 + 30.0 * excerpt_coverage / max(len(artifact.sources), 1)
    if excerpt_coverage < len(artifact.sources):
        warnings.append("one or more sources do not include a supporting excerpt")

    supported_claims = 0
    for index, claim in enumerate(artifact.factual_claims, start=1):
        if claim.confidence_score < thresholds.minimum_confidence_score:
            reasons.append(f"claim {index} is below the confidence threshold")
        if claim.sensitive or claim.risk_category != "none":
            category = claim.risk_category if claim.risk_category != "none" else "sensitive"
            reasons.append(f"claim {index} belongs to blocked risk category {category}")

        evidence_domains = {
            urlparse(url).netloc.casefold() for url in claim.evidence_urls if urlparse(url).netloc
        }
        if claim.requires_corroboration and len(evidence_domains) < 2:
            reasons.append(f"claim {index} requires two independent evidence domains")
        if not evidence_domains <= source_domains:
            reasons.append(f"claim {index} references an undeclared source domain")

        values_supported = True
        for value in claim.verified_values:
            normalized = value.casefold()
            if normalized not in claim.text.casefold() or not any(
                normalized in _source_text(artifact, url) for url in claim.evidence_urls
            ):
                values_supported = False
                reasons.append(f"claim {index} has an unsupported verified value")
                break
        relations_supported = True
        for relation in claim.verified_relations:
            components = (
                relation.subject.casefold(),
                relation.predicate.casefold(),
                relation.object.casefold(),
            )
            claim_text = claim.text.casefold()
            if not all(component in claim_text for component in components) or not any(
                all(component in _source_text(artifact, url) for component in components)
                for url in claim.evidence_urls
            ):
                relations_supported = False
                reasons.append(f"claim {index} has an unsupported entity relation")
                break
        if evidence_domains and values_supported and relations_supported:
            supported_claims += 1

    factual_score = 100.0 * supported_claims / max(len(artifact.factual_claims), 1)
    safety_score = 0.0 if any(claim.sensitive for claim in artifact.factual_claims) else 100.0
    confidence_score = min(
        artifact.editorial_gate.confidence_score,
        min((claim.confidence_score for claim in artifact.factual_claims), default=0.0),
    )
    decision = EditorialDecision.REJECT if reasons else EditorialDecision.APPROVE
    return EditorialAuditReport(
        evaluated_at=evaluated_at,
        thresholds=thresholds,
        decision=decision,
        confidence_score=confidence_score,
        source_score=round(source_score, 2),
        factual_score=round(factual_score, 2),
        safety_score=safety_score,
        rejection_reasons=reasons,
        warnings=warnings,
    )
