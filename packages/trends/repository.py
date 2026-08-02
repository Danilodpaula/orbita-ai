import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from packages.contracts.messages import (
    MessageEnvelope,
    MessageType,
    TopicDiscovered,
    TrendScanRequested,
)
from packages.database.models import (
    OutboxMessage,
    ProcessedMessage,
    Topic,
    TrendCandidate,
    TrendCluster,
    TrendEntity,
    TrendSnapshot,
)
from packages.domain.enums import TopicStatus, TrendCandidateStatus
from packages.trends.normalization import TRANSFORMATION_VERSION
from packages.trends.schemas import EvaluatedTrend, TrendMetrics


@dataclass(frozen=True, slots=True)
class PreviousObservation:
    metrics: TrendMetrics
    captured_at: datetime


@dataclass(frozen=True, slots=True)
class PersistenceResult:
    persisted: int
    approved: int
    duplicate_message: bool = False


class TrendRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def promising_candidates(self, limit: int = 20) -> list[TrendCandidate]:
        async with self._session_factory() as session:
            return list(
                (
                    await session.scalars(
                        select(TrendCandidate)
                        .where(
                            TrendCandidate.status.in_(
                                [
                                    TrendCandidateStatus.CANDIDATE,
                                    TrendCandidateStatus.APPROVED,
                                ]
                            )
                        )
                        .order_by(
                            TrendCandidate.trend_score.desc(),
                            TrendCandidate.last_seen_at.desc(),
                        )
                        .limit(limit)
                    )
                ).all()
            )

    async def previous_observations(
        self,
        stable_keys: list[str],
    ) -> dict[str, PreviousObservation]:
        if not stable_keys:
            return {}
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(TrendCandidate.stable_key, TrendSnapshot)
                    .join(TrendSnapshot, TrendSnapshot.candidate_id == TrendCandidate.id)
                    .where(TrendCandidate.stable_key.in_(stable_keys))
                    .order_by(TrendCandidate.stable_key, TrendSnapshot.captured_at.desc())
                )
            ).all()
        observations: dict[str, PreviousObservation] = {}
        for stable_key, snapshot in rows:
            if stable_key in observations:
                continue
            observations[stable_key] = PreviousObservation(
                metrics=TrendMetrics(
                    views=snapshot.views,
                    likes=snapshot.likes,
                    comments=snapshot.comments,
                    shares=snapshot.shares,
                    rank=snapshot.rank,
                    raw=snapshot.raw_metrics,
                ),
                captured_at=snapshot.captured_at,
            )
        return observations

    async def persist_scan(
        self,
        results: list[EvaluatedTrend],
        command: MessageEnvelope[TrendScanRequested],
        maximum_age_hours: int,
    ) -> PersistenceResult:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": "trend-worker"},
            )
            if processed is not None:
                return PersistenceResult(persisted=0, approved=0, duplicate_message=True)

            approved_count = 0
            for result in results:
                cluster = await session.scalar(
                    select(TrendCluster).where(TrendCluster.cluster_key == result.cluster_key)
                )
                if cluster is None:
                    cluster = TrendCluster(
                        id=uuid.uuid4(),
                        cluster_key=result.cluster_key,
                        representative_title=result.signal.title,
                    )
                    session.add(cluster)

                candidate = await session.scalar(
                    select(TrendCandidate)
                    .options(selectinload(TrendCandidate.entities))
                    .where(
                        TrendCandidate.source_kind == result.signal.source_kind,
                        TrendCandidate.stable_key == result.signal.stable_key,
                    )
                )
                if candidate is None:
                    candidate = TrendCandidate(
                        id=uuid.uuid4(),
                        source_kind=result.signal.source_kind,
                        stable_key=result.signal.stable_key,
                        first_seen_at=result.signal.captured_at,
                        entities=[],
                    )
                    session.add(candidate)

                candidate.cluster = cluster
                candidate.external_id = result.signal.external_id
                candidate.title = result.signal.title
                candidate.normalized_title = result.signal.normalized_title
                candidate.url = result.signal.canonical_url
                candidate.author = result.signal.author
                candidate.description = result.signal.description
                candidate.category = result.signal.category
                candidate.country = result.signal.country
                candidate.language = result.signal.language
                candidate.status = result.status
                candidate.published_at = result.signal.published_at
                candidate.last_seen_at = result.signal.captured_at
                expiration_base = result.signal.published_at or result.signal.captured_at
                candidate.expires_at = expiration_base + timedelta(hours=maximum_age_hours)
                candidate.trend_score = Decimal(str(result.score.total))
                candidate.risk_score = Decimal(str(result.score.risk))
                candidate.score_explanation = result.score.explanation
                candidate.rejection_reason = result.rejection_reason
                candidate.transformation_version = TRANSFORMATION_VERSION
                candidate.extra_data = {
                    "keywords": list(result.signal.keywords),
                    "risk_flags": list(result.signal.risk_flags),
                }

                existing_snapshot = await session.scalar(
                    select(TrendSnapshot.id).where(
                        TrendSnapshot.candidate_id == candidate.id,
                        TrendSnapshot.captured_at == result.signal.captured_at,
                    )
                )
                if existing_snapshot is None:
                    session.add(
                        TrendSnapshot(
                            candidate_id=candidate.id,
                            captured_at=result.signal.captured_at,
                            views=result.signal.metrics.views,
                            likes=result.signal.metrics.likes,
                            comments=result.signal.metrics.comments,
                            shares=result.signal.metrics.shares,
                            rank=result.signal.metrics.rank,
                            velocity_per_hour=Decimal(str(result.score.velocity_per_hour)),
                            acceleration_per_hour=Decimal(str(result.score.acceleration_per_hour)),
                            raw_metrics=result.signal.metrics.raw,
                        )
                    )

                candidate.entities = []
                for entity_name in result.signal.entity_names:
                    entity = await session.scalar(
                        select(TrendEntity).where(
                            TrendEntity.normalized_name == entity_name,
                            TrendEntity.entity_type == "keyword",
                        )
                    )
                    if entity is None:
                        entity = TrendEntity(
                            id=uuid.uuid4(),
                            name=entity_name,
                            normalized_name=entity_name,
                            entity_type="keyword",
                        )
                        session.add(entity)
                    candidate.entities.append(entity)

                if result.status == TrendCandidateStatus.APPROVED and candidate.topic is None:
                    topic = Topic(
                        id=uuid.uuid4(),
                        title=result.signal.title,
                        description=result.signal.description,
                        category=result.signal.category,
                        status=TopicStatus.DISCOVERED,
                        trend_score=Decimal(str(result.score.total)),
                        risk_score=Decimal(str(result.score.risk)),
                        extra_data={"trend_candidate_id": str(candidate.id)},
                    )
                    candidate.topic = topic
                    session.add(topic)
                    idempotency_key = (
                        f"topic-discovered:{candidate.stable_key}:{TRANSFORMATION_VERSION}"
                    )
                    event = MessageEnvelope[TopicDiscovered](
                        message_type=MessageType.TOPIC_DISCOVERED,
                        producer="trend-worker",
                        correlation_id=command.correlation_id,
                        causation_id=command.message_id,
                        trace_id=command.trace_id,
                        idempotency_key=idempotency_key,
                        payload=TopicDiscovered(
                            topic_id=topic.id,
                            title=topic.title,
                            category=topic.category,
                            trend_score=result.score.total,
                            score_explanation=result.score.explanation,
                        ),
                    )
                    session.add(
                        OutboxMessage(
                            message_type=event.message_type.value,
                            idempotency_key=idempotency_key,
                            payload=event.model_dump(mode="json"),
                            correlation_id=command.correlation_id,
                        )
                    )
                    approved_count += 1

            session.add(ProcessedMessage(message_id=command.message_id, consumer="trend-worker"))
        return PersistenceResult(persisted=len(results), approved=approved_count)
