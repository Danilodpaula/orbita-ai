from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from packages.domain.enums import MediaType


class SceneTemplate(StrEnum):
    OPENER = "opener"
    CONTEXT = "context"
    LIST = "list"
    COMPARISON = "comparison"
    DATA = "data"
    TIMELINE = "timeline"
    MAP = "map"
    CONCLUSION = "conclusion"


@dataclass(frozen=True, slots=True)
class SceneContext:
    position: int
    narration: str
    visual_direction: str
    evidence_urls: tuple[str, ...]
    on_screen_text: str
    duration_seconds: int


@dataclass(frozen=True, slots=True)
class ScenePlan:
    position: int
    template: SceneTemplate
    narration: str
    visual_direction: str
    evidence_urls: tuple[str, ...]
    on_screen_text: str
    duration_seconds: int
    visual_brief: str
    factual_anchors: tuple[str, ...]
    semantic_key: str
    prompt: str
    prompt_hash: str
    style_profile: str
    accent_color: str
    motion: str


@dataclass(frozen=True, slots=True)
class MediaContext:
    topic_id: uuid.UUID
    topic_title: str
    topic_summary: str
    script_id: uuid.UUID
    script: str
    video_asset_id: uuid.UUID
    scenes: tuple[SceneContext, ...] = ()
    publication_title: str = ""
    publication_description: str = ""
    publication_hashtags: tuple[str, ...] = ()
    ai_disclosure: str = ""
    source_confidence_score: float = 85.0
    factual_safety_score: float = 100.0
    sensitive_claim_count: int = 0


@dataclass(frozen=True, slots=True)
class ImageUsage:
    text_input_tokens: int = 0
    image_input_tokens: int = 0
    image_output_tokens: int = 0

    def __add__(self, other: ImageUsage) -> ImageUsage:
        return ImageUsage(
            text_input_tokens=self.text_input_tokens + other.text_input_tokens,
            image_input_tokens=self.image_input_tokens + other.image_input_tokens,
            image_output_tokens=self.image_output_tokens + other.image_output_tokens,
        )


@dataclass(frozen=True, slots=True)
class SpeechUsage:
    text_input_tokens: int = 0
    audio_output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class TimedWord:
    text: str
    start_seconds: float
    end_seconds: float


class SceneInspection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1, le=18)
    approved: bool
    quality_score: float = Field(ge=0, le=100)
    semantic_relevance_score: float = Field(ge=0, le=100)
    matches_narration: bool
    contains_text_or_gibberish: bool
    contains_watermark_or_logo: bool
    contains_real_person_or_protected_character: bool
    caption_zone_clear: bool
    rejection_reasons: list[str] = Field(default_factory=list, max_length=5)


class VisualInspectionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenes: list[SceneInspection] = Field(min_length=1, max_length=18)


@dataclass(frozen=True, slots=True)
class InspectionUsage:
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class GeneratedVoiceover:
    content: bytes
    model: str
    voice: str
    usage: SpeechUsage = SpeechUsage()
    license_data: dict[str, object] = field(default_factory=lambda: dict[str, object]())


@dataclass(frozen=True, slots=True)
class GeneratedSceneVisual:
    plan: ScenePlan
    content: bytes
    model: str
    revised_prompt: str | None
    usage: ImageUsage = ImageUsage()
    inspection: SceneInspection | None = None
    perceptual_hash: str = ""
    cache_hit: bool = False
    source_asset_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class GeneratedMedia:
    voiceover: GeneratedVoiceover
    visuals: tuple[GeneratedSceneVisual, ...]
    inspection_usage: InspectionUsage = InspectionUsage()

    @property
    def image_usage(self) -> ImageUsage:
        usage = ImageUsage()
        for visual in self.visuals:
            usage += visual.usage
        return usage


@dataclass(frozen=True, slots=True)
class CachedVisual:
    asset_id: uuid.UUID
    storage_key: str
    checksum_sha256: str
    perceptual_hash: str
    model: str
    revised_prompt: str | None


@dataclass(frozen=True, slots=True)
class StoredAsset:
    media_type: MediaType
    storage_key: str
    mime_type: str
    checksum_sha256: str
    width: int | None = None
    height: int | None = None
    duration_seconds: int | None = None
    license_data: dict[str, object] = field(default_factory=lambda: dict[str, object]())
    generation_data: dict[str, object] = field(default_factory=lambda: dict[str, object]())


@dataclass(frozen=True, slots=True)
class MediaCosts:
    tts_usd: Decimal
    image_usd: Decimal
    inspection_usd: Decimal
    tts_brl: Decimal
    image_brl: Decimal
    inspection_brl: Decimal
    total_brl: Decimal
    image_brl_by_position: tuple[tuple[int, Decimal], ...] = ()
    image_usd_by_position: tuple[tuple[int, Decimal], ...] = ()


@dataclass(frozen=True, slots=True)
class MediaPersistenceResult:
    video_asset_id: uuid.UUID | None
    duplicate_message: bool = False
