import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from packages.database.models import OutboxMessage, Publication
from packages.domain.enums import Platform, PublicationStatus
from packages.publication.policy import (
    DistributionPolicy,
    PublishingPaused,
    adapt_metadata,
    choose_publication_slot,
)
from packages.publication.quality import (
    MediaQualitySignals,
    PublicationQualityReport,
    QualityDecision,
    score_publication_quality,
)
from packages.publication.repository import PublicationRepository
from packages.publication.service import (
    DuplicatePublicationError,
    PlannedPublication,
    PublicationContext,
    PublicationPlanningService,
)


def approved_report() -> PublicationQualityReport:
    return score_publication_quality(
        MediaQualitySignals(
            width=1080,
            height=1920,
            duration_seconds=60,
            video_codec="h264",
            audio_codec="aac",
            caption_zone_clear=True,
            visual_quality_score=94,
            visual_relevance_score=92,
            source_confidence_score=93,
            originality_score=95,
        )
    )


def test_final_quality_gate_approves_explainable_package() -> None:
    report = approved_report()

    assert report.decision == QualityDecision.APPROVE
    assert report.total_score >= 85
    assert report.technical_score == 100


def test_final_quality_gate_rejects_silence_and_watermark() -> None:
    report = score_publication_quality(
        MediaQualitySignals(
            width=1080,
            height=1920,
            duration_seconds=60,
            video_codec="h264",
            audio_codec="aac",
            has_audio=False,
            caption_zone_clear=True,
            visual_quality_score=95,
            visual_relevance_score=95,
            source_confidence_score=95,
            originality_score=95,
            contains_watermark_or_logo=True,
        )
    )

    assert report.decision == QualityDecision.REJECT
    assert any("audio" in reason for reason in report.reasons)
    assert any("watermark" in reason for reason in report.reasons)


def test_final_quality_gate_regenerates_bad_cuts_and_loudness_with_evidence() -> None:
    report = score_publication_quality(
        MediaQualitySignals(
            width=1080,
            height=1920,
            duration_seconds=60,
            video_codec="h264",
            audio_codec="aac",
            detected_scene_changes=2,
            expected_scene_changes=11,
            integrated_loudness_lufs=-21,
            true_peak_dbfs=-0.5,
            caption_zone_clear=True,
            visual_quality_score=95,
            visual_relevance_score=95,
            source_confidence_score=95,
            originality_score=95,
        )
    )

    assert report.decision == QualityDecision.REGENERATE
    assert report.signal_evidence["detected_scene_changes"] == 2
    assert any("scene changes" in reason for reason in report.reasons)
    assert any("loudness" in reason for reason in report.reasons)


def test_final_quality_gate_rejects_caption_drift_and_sensitive_facts() -> None:
    report = score_publication_quality(
        MediaQualitySignals(
            width=1080,
            height=1920,
            duration_seconds=60,
            video_codec="h264",
            audio_codec="aac",
            caption_zone_clear=True,
            caption_text_matches_script=False,
            visual_quality_score=95,
            visual_relevance_score=95,
            source_confidence_score=95,
            factual_safety_score=0,
            sensitive_claim_count=1,
            originality_score=95,
        )
    )

    assert report.decision == QualityDecision.REJECT
    assert any("approved script" in reason for reason in report.reasons)
    assert any("sensitive factual claims" in reason for reason in report.reasons)


def test_calendar_enforces_daily_limit_gap_and_failure_pause() -> None:
    earliest = datetime(2026, 8, 8, 12, tzinfo=UTC)
    scheduled = (
        datetime(2026, 8, 8, 16, 30, tzinfo=UTC),
        datetime(2026, 8, 8, 23, 30, tzinfo=UTC),
    )

    slot = choose_publication_slot(
        platform=Platform.YOUTUBE,
        earliest_at=earliest,
        scheduled_at=scheduled,
        consecutive_failures=0,
    )

    assert slot.date() == datetime(2026, 8, 9, tzinfo=UTC).date()
    with pytest.raises(PublishingPaused):
        choose_publication_slot(
            platform=Platform.YOUTUBE,
            earliest_at=earliest,
            scheduled_at=(),
            consecutive_failures=3,
        )


def test_platform_metadata_is_adapted_without_losing_disclosure() -> None:
    variant = adapt_metadata(
        platform=Platform.TIKTOK,
        title="Título " * 30,
        description="Descrição factual do conteúdo.",
        hashtags=("#IA", "#IA", "#Tecnologia", "invalida"),
        ai_disclosure="Produzido com apoio de IA e revisão editorial.",
        duration_seconds=60,
        checksum_sha256="a" * 64,
    )

    assert len(variant.title) <= 80
    assert variant.hashtags == ("#IA", "#Tecnologia")
    assert variant.ai_disclosure in variant.description


class FakePublicationRepository:
    def __init__(self) -> None:
        self.times: tuple[datetime, ...] = ()
        self.failures = 0
        self.checksums: set[str] = set()
        self.persisted = ()
        self.existing = {}

    async def existing_plan(
        self,
        platform,
        *,
        idempotency_key,
        media_asset_id,
    ):
        return self.existing.get((platform, idempotency_key, media_asset_id))

    async def scheduled_times(self, platform, *, since):
        return self.times

    async def consecutive_failures(self, platform):
        return self.failures

    async def published_checksums(self, platform):
        return self.checksums

    async def persist_plans(self, plans):
        self.persisted = tuple(plans)
        return self.persisted


def publication_context() -> PublicationContext:
    return PublicationContext(
        media_asset_id=uuid.uuid4(),
        title="Tecnologia brasileira ganha nova escala",
        description="Descrição factual com contexto e fontes verificadas.",
        hashtags=("#Tecnologia", "#IA", "#SinalFuturo"),
        ai_disclosure="Produzido com apoio de IA e revisão editorial.",
        duration_seconds=60,
        checksum_sha256="b" * 64,
        contains_watermark=False,
        quality_report=approved_report(),
    )


@pytest.mark.asyncio
async def test_planning_service_persists_traceable_platform_plans() -> None:
    repository = FakePublicationRepository()
    service = PublicationPlanningService(
        repository,
        policy=DistributionPolicy(minimum_gap=timedelta(hours=2)),
    )

    plans = await service.plan(
        publication_context(),
        platforms=(Platform.YOUTUBE, Platform.TIKTOK),
        earliest_at=datetime(2026, 8, 8, 12, tzinfo=UTC),
        idempotency_key="publication:test",
    )

    assert len(plans) == 2
    assert repository.persisted == plans
    assert {plan.platform for plan in plans} == {Platform.YOUTUBE, Platform.TIKTOK}
    assert all(plan.variant.scheduling_reason for plan in plans)


@pytest.mark.asyncio
async def test_planning_service_rejects_republication_by_checksum() -> None:
    repository = FakePublicationRepository()
    repository.checksums = {"b" * 64}

    with pytest.raises(DuplicatePublicationError):
        await PublicationPlanningService(repository).plan(
            publication_context(),
            platforms=(Platform.YOUTUBE,),
            earliest_at=datetime(2026, 8, 8, 12, tzinfo=UTC),
            idempotency_key="publication:duplicate",
        )


@pytest.mark.asyncio
async def test_planning_service_returns_persisted_ids_on_idempotent_replay() -> None:
    persisted_id = uuid.uuid4()
    context = publication_context()
    repository = FakePublicationRepository()
    persisted = PlannedPublication(
        publication_id=persisted_id,
        media_asset_id=context.media_asset_id,
        platform=Platform.YOUTUBE,
        scheduled_at=datetime(2026, 8, 10, 16, 30, tzinfo=UTC),
        variant=adapt_metadata(
            platform=Platform.YOUTUBE,
            title=context.title,
            description=context.description,
            hashtags=context.hashtags,
            ai_disclosure=context.ai_disclosure,
            duration_seconds=context.duration_seconds,
            checksum_sha256=context.checksum_sha256,
        ),
        idempotency_key="publication:replay:youtube",
    )
    repository.existing[
        (Platform.YOUTUBE, "publication:replay:youtube", context.media_asset_id)
    ] = persisted

    plans = await PublicationPlanningService(repository).plan(
        context,
        platforms=(Platform.YOUTUBE,),
        earliest_at=datetime(2026, 8, 8, 12, tzinfo=UTC),
        idempotency_key="publication:replay",
    )

    assert plans == (persisted,)
    assert plans[0].scheduled_at == datetime(2026, 8, 10, 16, 30, tzinfo=UTC)


class FakeRepositorySession:
    def __init__(self, publication: Publication) -> None:
        self.publication = publication
        self.added: list[object] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def begin(self):
        return self

    async def scalar(self, _statement):
        return self.publication

    def add(self, value: object) -> None:
        self.added.append(value)


class FakeRepositorySessionFactory:
    def __init__(self, session: FakeRepositorySession) -> None:
        self.session = session

    def __call__(self):
        return self.session


def deferred_publication(platform: Platform) -> Publication:
    return Publication(
        id=uuid.uuid4(),
        media_asset_id=uuid.uuid4(),
        platform=platform,
        status=PublicationStatus.FAILED,
        scheduled_at=datetime(2026, 8, 8, 12, tzinfo=UTC),
        idempotency_key=f"plan:{uuid.uuid4()}",
        metadata_payload={"fallback_queue": {"reason_code": "credentials_unavailable"}},
        last_error="credentials unavailable",
    )


@pytest.mark.asyncio
async def test_repository_requeues_tiktok_with_explicit_consent_and_outbox() -> None:
    publication = deferred_publication(Platform.TIKTOK)
    session = FakeRepositorySession(publication)
    repository = PublicationRepository(FakeRepositorySessionFactory(session))  # type: ignore[arg-type]

    duplicate = await repository.requeue(
        publication.id,
        idempotency_key="operator-retry-1",
        tiktok_consent={
            "consent_granted": True,
            "creator_username": "@sinalfuturo",
            "privacy_level": "SELF_ONLY",
            "disable_comment": True,
        },
    )

    assert duplicate is False
    assert publication.status == PublicationStatus.SCHEDULED
    assert publication.last_error is None
    assert "fallback_queue" not in publication.metadata_payload
    assert publication.metadata_payload["tiktok_creator_username"] == "sinalfuturo"
    assert publication.metadata_payload["tiktok_consent_granted"] is True
    outbox = next(value for value in session.added if isinstance(value, OutboxMessage))
    assert outbox.message_type == "publication.publish.requested"
    assert outbox.payload["payload"]["publication_id"] == str(publication.id)


@pytest.mark.asyncio
async def test_repository_requeue_is_idempotent_and_rejects_conflicting_consent() -> None:
    publication = deferred_publication(Platform.TIKTOK)
    consent = {
        "consent_granted": True,
        "creator_username": "sinalfuturo",
        "privacy_level": "SELF_ONLY",
        "disable_comment": False,
        "disable_duet": False,
        "disable_stitch": False,
    }
    raw_key = "operator-retry-same"
    retry_key = f"publication-retry:{publication.id}:{hashlib.sha256(raw_key.encode()).hexdigest()}"
    publication.metadata_payload = {
        "publication_retry_idempotency_key": retry_key,
        "publication_retry_consent": consent,
    }
    session = FakeRepositorySession(publication)
    repository = PublicationRepository(FakeRepositorySessionFactory(session))  # type: ignore[arg-type]

    assert (
        await repository.requeue(
            publication.id,
            idempotency_key=raw_key,
            tiktok_consent=consent,
        )
        is True
    )
    with pytest.raises(DuplicatePublicationError):
        await repository.requeue(
            publication.id,
            idempotency_key=raw_key,
            tiktok_consent={**consent, "privacy_level": "PUBLIC_TO_EVERYONE"},
        )
    assert session.added == []


@pytest.mark.asyncio
async def test_repository_does_not_requeue_tiktok_without_explicit_consent() -> None:
    publication = deferred_publication(Platform.TIKTOK)
    session = FakeRepositorySession(publication)
    repository = PublicationRepository(FakeRepositorySessionFactory(session))  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="explicit per-publication consent"):
        await repository.requeue(
            publication.id,
            idempotency_key="missing-consent",
            tiktok_consent=None,
        )

    assert session.added == []
