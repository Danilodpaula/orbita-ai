from __future__ import annotations

import json
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RegressionThresholds(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    minimum_citation_score: float = Field(ge=0, le=100)
    minimum_factual_score: float = Field(ge=0, le=100)
    minimum_clarity_score: float = Field(ge=0, le=100)
    minimum_originality_score: float = Field(ge=0, le=100)
    minimum_utility_score: float = Field(ge=0, le=100)
    minimum_duration_score: float = Field(ge=0, le=100)
    minimum_duration_seconds: int = Field(ge=1)
    maximum_duration_seconds: int = Field(ge=1)

    @model_validator(mode="after")
    def duration_range_must_be_ordered(self) -> RegressionThresholds:
        if self.maximum_duration_seconds < self.minimum_duration_seconds:
            raise ValueError("maximum duration must be greater than or equal to minimum duration")
        return self


class PromptVersions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    research_dossier: str = Field(min_length=1)
    hook_selection_script: str = Field(min_length=1)


class ModelVersions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    research_dossier: str = Field(min_length=1)
    hook_selection_script: str = Field(min_length=1)


class EditorialReferenceCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(min_length=1)
    text: str = Field(min_length=40)
    source_urls: list[str] = Field(min_length=1)
    evidence_urls: list[str] = Field(min_length=1)
    source_text: str = Field(min_length=20)
    verified_values: list[str] = Field(default_factory=list)
    similarity_reference: str = ""
    utility_requirements: list[str] = Field(min_length=1)
    estimated_duration_seconds: int = Field(ge=1)
    expected_approved: bool


class EditorialReferenceSuite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    suite_version: str = Field(min_length=1)
    prompt_versions: PromptVersions
    baseline_models: ModelVersions
    thresholds: RegressionThresholds
    cases: list[EditorialReferenceCase] = Field(min_length=1)

    @model_validator(mode="after")
    def case_ids_must_be_unique(self) -> EditorialReferenceSuite:
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("editorial reference case IDs must be unique")
        return self


@dataclass(frozen=True, slots=True)
class EditorialRegressionResult:
    case_id: str
    approved: bool
    citation_score: float
    factual_score: float
    clarity_score: float
    originality_score: float
    utility_score: float
    duration_score: float
    rejection_reasons: tuple[str, ...]


def evaluate_reference_case(
    case: EditorialReferenceCase,
    thresholds: RegressionThresholds,
) -> EditorialRegressionResult:
    reasons: list[str] = []
    declared = set(case.source_urls)
    cited = set(case.evidence_urls)
    citation_score = 100.0 if cited <= declared else 0.0
    if citation_score < thresholds.minimum_citation_score:
        reasons.append("citation references a source that does not exist")

    unsupported_values = [
        value
        for value in case.verified_values
        if value.casefold() not in case.text.casefold()
        or value.casefold() not in case.source_text.casefold()
    ]
    factual_score = 100.0 if not unsupported_values else 0.0
    if factual_score < thresholds.minimum_factual_score:
        reasons.append("date, number or named value is not supported by the source text")

    sentences = [part.split() for part in case.text.replace("!", ".").replace("?", ".").split(".")]
    sentence_lengths = [len(sentence) for sentence in sentences if sentence]
    average_sentence = sum(sentence_lengths) / max(len(sentence_lengths), 1)
    clarity_score = max(0.0, min(100.0, 120.0 - average_sentence * 4.0))
    if clarity_score < thresholds.minimum_clarity_score:
        reasons.append("sentence structure is too dense for short-form narration")

    similarity = (
        SequenceMatcher(None, case.text.casefold(), case.similarity_reference.casefold()).ratio()
        if case.similarity_reference
        else 0.0
    )
    originality_score = round(100.0 * (1.0 - similarity), 2)
    if originality_score < thresholds.minimum_originality_score:
        reasons.append("text is excessively similar to the reference material")

    matched_requirements = sum(
        requirement.casefold() in case.text.casefold() for requirement in case.utility_requirements
    )
    utility_score = round(100.0 * matched_requirements / len(case.utility_requirements), 2)
    if utility_score < thresholds.minimum_utility_score:
        reasons.append("script does not cover the required useful takeaways")

    duration_score = (
        100.0
        if thresholds.minimum_duration_seconds
        <= case.estimated_duration_seconds
        <= thresholds.maximum_duration_seconds
        else 0.0
    )
    if duration_score < thresholds.minimum_duration_score:
        reasons.append("estimated duration is outside the production target")

    return EditorialRegressionResult(
        case_id=case.case_id,
        approved=not reasons,
        citation_score=citation_score,
        factual_score=factual_score,
        clarity_score=round(clarity_score, 2),
        originality_score=originality_score,
        utility_score=utility_score,
        duration_score=duration_score,
        rejection_reasons=tuple(reasons),
    )


def load_reference_suite(path: Path) -> EditorialReferenceSuite:
    payload = cast(object, json.loads(path.read_text(encoding="utf-8")))
    if not isinstance(payload, dict):
        raise ValueError("editorial reference fixture must contain an object")
    return EditorialReferenceSuite.model_validate(payload)
