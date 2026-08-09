from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone

from packages.domain.enums import Platform

BRAZIL_TIMEZONE = timezone(timedelta(hours=-4), "America/Manaus")


class PublishingPaused(RuntimeError):
    pass


class NoPublicationSlot(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class DistributionPolicy:
    maximum_daily_publications: int = 2
    minimum_gap: timedelta = timedelta(hours=3)
    pause_after_consecutive_failures: int = 3
    youtube_windows: tuple[time, ...] = (time(12, 30), time(19, 30))
    tiktok_windows: tuple[time, ...] = (time(13, 0), time(20, 0))
    planning_horizon_days: int = 14

    def windows(self, platform: Platform) -> tuple[time, ...]:
        return self.youtube_windows if platform == Platform.YOUTUBE else self.tiktok_windows


@dataclass(frozen=True, slots=True)
class PublicationVariant:
    platform: Platform
    title: str
    description: str
    hashtags: tuple[str, ...]
    ai_disclosure: str
    duration_seconds: int
    checksum_sha256: str
    source_checksum_sha256: str
    scheduling_reason: str


def adapt_metadata(
    *,
    platform: Platform,
    title: str,
    description: str,
    hashtags: tuple[str, ...],
    ai_disclosure: str,
    duration_seconds: int,
    checksum_sha256: str,
) -> PublicationVariant:
    clean_hashtags = tuple(dict.fromkeys(tag for tag in hashtags if tag.startswith("#")))
    if platform == Platform.YOUTUBE:
        adapted_title = title[:100].rstrip()
        adapted_description = f"{description.rstrip()}\n\n{ai_disclosure.rstrip()}"[:5_000]
        selected_hashtags = clean_hashtags[:5]
        reason = "janela de teste do YouTube; metadados completos e disclosure explícito"
    else:
        adapted_title = title[:80].rstrip()
        adapted_description = f"{description.rstrip()} {ai_disclosure.rstrip()}"[:2_200]
        selected_hashtags = clean_hashtags[:6]
        reason = "janela de teste do TikTok; descrição curta e hashtags específicas"
    return PublicationVariant(
        platform=platform,
        title=adapted_title,
        description=adapted_description,
        hashtags=selected_hashtags,
        ai_disclosure=ai_disclosure,
        duration_seconds=duration_seconds,
        checksum_sha256=checksum_sha256,
        source_checksum_sha256=checksum_sha256,
        scheduling_reason=reason,
    )


def choose_publication_slot(
    *,
    platform: Platform,
    earliest_at: datetime,
    scheduled_at: tuple[datetime, ...],
    consecutive_failures: int,
    policy: DistributionPolicy = DistributionPolicy(),
) -> datetime:
    if consecutive_failures >= policy.pause_after_consecutive_failures:
        raise PublishingPaused("publication calendar paused after consecutive failures")
    if earliest_at.tzinfo is None:
        raise ValueError("earliest publication time must be timezone-aware")

    local_earliest = earliest_at.astimezone(BRAZIL_TIMEZONE)
    local_scheduled = tuple(item.astimezone(BRAZIL_TIMEZONE) for item in scheduled_at)
    for day_offset in range(policy.planning_horizon_days + 1):
        candidate_date: date = local_earliest.date() + timedelta(days=day_offset)
        daily = tuple(item for item in local_scheduled if item.date() == candidate_date)
        if len(daily) >= policy.maximum_daily_publications:
            continue
        for window in policy.windows(platform):
            candidate = datetime.combine(candidate_date, window, tzinfo=BRAZIL_TIMEZONE)
            if candidate < local_earliest:
                continue
            if any(abs(candidate - existing) < policy.minimum_gap for existing in local_scheduled):
                continue
            return candidate.astimezone(UTC)
    raise NoPublicationSlot("no collision-free publication slot inside the planning horizon")
