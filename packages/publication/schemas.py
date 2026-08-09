from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from packages.domain.enums import Platform


def _metadata_factory() -> dict[str, object]:
    return {}


@dataclass(frozen=True, slots=True)
class PublicationJob:
    publication_id: uuid.UUID
    media_asset_id: uuid.UUID
    platform: Platform
    scheduled_at: datetime
    storage_key: str
    mime_type: str
    checksum_sha256: str
    title: str
    description: str
    hashtags: tuple[str, ...]
    ai_disclosure: str
    duration_seconds: int
    quality_score: float
    metadata: dict[str, object] = field(default_factory=_metadata_factory)
    existing_external_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderPublicationResult:
    external_id: str
    external_url: str
    provider_status: str
    completed: bool
    metadata: dict[str, object] = field(default_factory=_metadata_factory)


@dataclass(frozen=True, slots=True)
class PublicationExecutionResult:
    publication_id: uuid.UUID | None
    duplicate_message: bool = False
    deferred: bool = False
    external_pending: bool = False
    external_id: str | None = None
