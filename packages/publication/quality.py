from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class QualityDecision(StrEnum):
    APPROVE = "approve"
    REGENERATE = "regenerate"
    REJECT = "reject"


class MediaQualitySignals(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    duration_seconds: float = Field(gt=0)
    video_codec: str
    audio_codec: str
    has_audio: bool = True
    duration_variance_seconds: float = Field(default=0, ge=0)
    black_frame_ratio: float = Field(default=0, ge=0, le=1)
    silent_ratio: float = Field(default=0, ge=0, le=1)
    freeze_ratio: float = Field(default=0, ge=0, le=1)
    detected_scene_changes: int = Field(default=0, ge=0)
    expected_scene_changes: int = Field(default=0, ge=0)
    integrated_loudness_lufs: float = Field(default=-16, ge=-99, le=10)
    true_peak_dbfs: float = Field(default=-1.5, ge=-99, le=10)
    caption_zone_clear: bool
    caption_text_matches_script: bool = True
    caption_legibility_score: float = Field(default=100, ge=0, le=100)
    visual_quality_score: float = Field(ge=0, le=100)
    visual_relevance_score: float = Field(ge=0, le=100)
    visual_narration_match_ratio: float = Field(default=1, ge=0, le=1)
    unwanted_text_scene_ratio: float = Field(default=0, ge=0, le=1)
    source_confidence_score: float = Field(ge=0, le=100)
    factual_safety_score: float = Field(default=100, ge=0, le=100)
    sensitive_claim_count: int = Field(default=0, ge=0)
    originality_score: float = Field(ge=0, le=100)
    contains_watermark_or_logo: bool = False


class PublicationQualityReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: QualityDecision
    total_score: float = Field(ge=0, le=100)
    technical_score: float = Field(ge=0, le=100)
    editorial_score: float = Field(ge=0, le=100)
    visual_score: float = Field(ge=0, le=100)
    authorial_score: float = Field(ge=0, le=100)
    reasons: list[str] = Field(default_factory=list, max_length=20)
    signal_evidence: dict[str, bool | float | int | str] = Field(default_factory=dict)


def score_publication_quality(
    signals: MediaQualitySignals,
    *,
    minimum_score: float = 85.0,
) -> PublicationQualityReport:
    technical = 100.0
    reasons: list[str] = []
    hard_reject = False

    if (signals.width, signals.height) != (1080, 1920):
        technical -= 30
        reasons.append("render dimensions are not 1080x1920")
    if signals.video_codec.casefold() != "h264" or signals.audio_codec.casefold() != "aac":
        technical -= 25
        reasons.append("render codecs are not H.264/AAC")
    if signals.duration_variance_seconds > 3:
        technical = 0
        hard_reject = True
        reasons.append("render duration materially differs from the approved timeline")
    elif signals.duration_variance_seconds > 0.75:
        technical -= 25
        reasons.append("render duration requires timeline regeneration")
    if not signals.has_audio or signals.silent_ratio > 0.25:
        technical = 0
        hard_reject = True
        reasons.append("audio is absent or materially silent")
    elif signals.silent_ratio > 0.08:
        technical -= 20
        reasons.append("audio contains excessive silence")
    if signals.black_frame_ratio > 0.1:
        technical = 0
        hard_reject = True
        reasons.append("black frames exceed the allowed ratio")
    elif signals.black_frame_ratio > 0.02:
        technical -= 25
        reasons.append("black frames require regeneration")
    if signals.freeze_ratio > 0.35:
        technical -= 25
        reasons.append("long frozen sections indicate poor cuts or stalled motion")
    if signals.expected_scene_changes:
        cut_coverage = min(
            signals.detected_scene_changes / signals.expected_scene_changes,
            1.0,
        )
        if cut_coverage < 0.35:
            technical -= 30
            reasons.append("too few scene changes were detected in the final render")
        elif cut_coverage < 0.65:
            technical -= 15
            reasons.append("scene-change coverage is below the expected edit rhythm")
    else:
        cut_coverage = 1.0
    if not -18 <= signals.integrated_loudness_lufs <= -14:
        if signals.integrated_loudness_lufs < -24 or signals.integrated_loudness_lufs > -8:
            technical = 0
            hard_reject = True
            reasons.append("integrated loudness is outside the safe listening range")
        else:
            technical -= 20
            reasons.append("integrated loudness misses the -16 LUFS delivery target")
    if signals.true_peak_dbfs > -1:
        technical -= 20
        reasons.append("true peak exceeds the -1 dBFS safety ceiling")

    coherence_score = signals.visual_narration_match_ratio * 100
    visual = min(
        signals.visual_quality_score,
        signals.visual_relevance_score,
        coherence_score,
        signals.caption_legibility_score,
    )
    if not signals.caption_zone_clear:
        visual = min(visual, 60)
        reasons.append("captions are not legible in the platform safe zone")
    if not signals.caption_text_matches_script:
        visual = 0
        hard_reject = True
        reasons.append("captions do not preserve the approved script")
    if signals.unwanted_text_scene_ratio > 0.2:
        visual = 0
        hard_reject = True
        reasons.append("unwanted or illegible text appears in multiple scenes")
    elif signals.unwanted_text_scene_ratio > 0:
        visual = min(visual, 70)
        reasons.append("unwanted or illegible text appears in the visual package")
    if signals.visual_narration_match_ratio < 0.75:
        reasons.append("multimodal scene inspections do not consistently match narration")
    if signals.contains_watermark_or_logo:
        visual = 0
        hard_reject = True
        reasons.append("watermark or unapproved logo detected")

    editorial = min(signals.source_confidence_score, signals.factual_safety_score)
    if signals.sensitive_claim_count:
        hard_reject = True
        reasons.append("research package contains blocked sensitive factual claims")
    if editorial < 70:
        hard_reject = True
        reasons.append("source confidence or factual safety is below the safety floor")
    authorial = signals.originality_score
    if authorial < 25:
        hard_reject = True
        reasons.append("visual package is effectively duplicated from prior material")
    if authorial < 70:
        reasons.append("visual package is too similar to recent publications")

    total = round(
        max(0.0, technical) * 0.30 + editorial * 0.30 + visual * 0.25 + authorial * 0.15,
        2,
    )
    if hard_reject:
        decision = QualityDecision.REJECT
    elif total < minimum_score:
        decision = QualityDecision.REGENERATE
    else:
        decision = QualityDecision.APPROVE
    return PublicationQualityReport(
        decision=decision,
        total_score=total,
        technical_score=max(0.0, technical),
        editorial_score=editorial,
        visual_score=visual,
        authorial_score=authorial,
        reasons=reasons,
        signal_evidence={
            "black_frame_ratio": signals.black_frame_ratio,
            "silent_ratio": signals.silent_ratio,
            "freeze_ratio": signals.freeze_ratio,
            "detected_scene_changes": signals.detected_scene_changes,
            "expected_scene_changes": signals.expected_scene_changes,
            "scene_change_coverage": round(cut_coverage, 3),
            "integrated_loudness_lufs": signals.integrated_loudness_lufs,
            "true_peak_dbfs": signals.true_peak_dbfs,
            "caption_zone_clear": signals.caption_zone_clear,
            "caption_text_matches_script": signals.caption_text_matches_script,
            "visual_narration_match_ratio": signals.visual_narration_match_ratio,
            "unwanted_text_scene_ratio": signals.unwanted_text_scene_ratio,
            "source_confidence_score": signals.source_confidence_score,
            "factual_safety_score": signals.factual_safety_score,
            "sensitive_claim_count": signals.sensitive_claim_count,
            "originality_score": signals.originality_score,
        },
    )
