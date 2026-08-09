from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from packages.domain.enums import Platform
from packages.publication.policy import (
    DistributionPolicy,
    PublicationVariant,
    adapt_metadata,
    choose_publication_slot,
)
from packages.publication.quality import PublicationQualityReport, QualityDecision


class PublicationQualityError(ValueError):
    pass


class DuplicatePublicationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PublicationContext:
    media_asset_id: uuid.UUID
    title: str
    description: str
    hashtags: tuple[str, ...]
    ai_disclosure: str
    duration_seconds: int
    checksum_sha256: str
    contains_watermark: bool
    quality_report: PublicationQualityReport


@dataclass(frozen=True, slots=True)
class PlannedPublication:
    publication_id: uuid.UUID
    media_asset_id: uuid.UUID
    platform: Platform
    scheduled_at: datetime
    variant: PublicationVariant
    idempotency_key: str


class PublicationPlanningRepository(Protocol):
    async def existing_plan(
        self,
        platform: Platform,
        *,
        idempotency_key: str,
        media_asset_id: uuid.UUID,
    ) -> PlannedPublication | None: ...

    async def scheduled_times(
        self, platform: Platform, *, since: datetime
    ) -> tuple[datetime, ...]: ...

    async def consecutive_failures(self, platform: Platform) -> int: ...

    async def published_checksums(self, platform: Platform) -> set[str]: ...

    async def persist_plans(
        self,
        plans: Sequence[PlannedPublication],
    ) -> tuple[PlannedPublication, ...]: ...


class PublicationPlanningService:
    def __init__(
        self,
        repository: PublicationPlanningRepository,
        *,
        policy: DistributionPolicy = DistributionPolicy(),
    ) -> None:
        self._repository = repository
        self._policy = policy

    async def plan(
        self,
        context: PublicationContext,
        *,
        platforms: tuple[Platform, ...],
        earliest_at: datetime,
        idempotency_key: str,
    ) -> tuple[PlannedPublication, ...]:
        if context.quality_report.decision != QualityDecision.APPROVE:
            raise PublicationQualityError("media package did not pass the final publication gate")
        if context.contains_watermark:
            raise PublicationQualityError("watermarked media cannot enter the publication queue")
        if not platforms or len(set(platforms)) != len(platforms):
            raise ValueError("publication platforms must be unique and non-empty")

        plans: list[PlannedPublication] = []
        for platform in platforms:
            platform_idempotency_key = f"{idempotency_key}:{platform.value}"
            existing_plan = await self._repository.existing_plan(
                platform,
                idempotency_key=platform_idempotency_key,
                media_asset_id=context.media_asset_id,
            )
            if existing_plan is not None:
                plans.append(existing_plan)
                continue
            used_checksums = await self._repository.published_checksums(platform)
            if context.checksum_sha256 in used_checksums:
                raise DuplicatePublicationError(
                    f"media checksum was already published on {platform.value}"
                )
            existing = list(await self._repository.scheduled_times(platform, since=earliest_at))
            existing.extend(plan.scheduled_at for plan in plans if plan.platform == platform)
            slot = choose_publication_slot(
                platform=platform,
                earliest_at=earliest_at,
                scheduled_at=tuple(existing),
                consecutive_failures=await self._repository.consecutive_failures(platform),
                policy=self._policy,
            )
            variant = adapt_metadata(
                platform=platform,
                title=context.title,
                description=context.description,
                hashtags=context.hashtags,
                ai_disclosure=context.ai_disclosure,
                duration_seconds=context.duration_seconds,
                checksum_sha256=context.checksum_sha256,
            )
            plans.append(
                PlannedPublication(
                    publication_id=uuid.uuid4(),
                    media_asset_id=context.media_asset_id,
                    platform=platform,
                    scheduled_at=slot,
                    variant=variant,
                    idempotency_key=platform_idempotency_key,
                )
            )
        persisted_plans = await self._repository.persist_plans(plans)
        if len(persisted_plans) != len(plans):
            raise RuntimeError("publication repository returned an incomplete plan set")
        return persisted_plans
