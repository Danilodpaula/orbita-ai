from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.contracts.messages import (
    MessageEnvelope,
    MessageType,
    PublicationCompleted,
    PublicationDeferred,
    PublicationFailed,
    PublicationPublishRequested,
)
from packages.database.models import (
    MediaAsset,
    OutboxMessage,
    ProcessedMessage,
    Publication,
    Script,
)
from packages.domain.enums import MediaStatus, MediaType, Platform, PublicationStatus
from packages.publication.policy import PublicationVariant
from packages.publication.provider import PublicationInProgressError
from packages.publication.quality import PublicationQualityReport
from packages.publication.schemas import ProviderPublicationResult, PublicationJob
from packages.publication.service import (
    DuplicatePublicationError,
    PlannedPublication,
    PublicationContext,
)

PUBLISHER_CONSUMER_NAME = "publisher"
PUBLICATION_LEASE_SECONDS = 300


def _without_runtime_state(
    metadata: dict[str, object],
    *,
    clear_provider_checkpoint: bool = False,
) -> dict[str, object]:
    excluded = {"publication_message_id", "publication_started_at"}
    if clear_provider_checkpoint:
        excluded.update({"provider_publish_id", "provider_result"})
    return {key: value for key, value in metadata.items() if key not in excluded}


def _float_value(value: object) -> float:
    if not isinstance(value, (int, float, str)):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _planned_publication(publication: Publication) -> PlannedPublication:
    metadata = dict(publication.metadata_payload)
    raw_hashtags = metadata.get("hashtags")
    hashtags = (
        tuple(str(value) for value in cast(list[object], raw_hashtags))
        if isinstance(raw_hashtags, list)
        else ()
    )
    source_checksum = str(metadata.get("source_checksum_sha256") or "")
    raw_duration = metadata.get("duration_seconds")
    duration_seconds = int(raw_duration) if isinstance(raw_duration, (int, float, str)) else 0
    return PlannedPublication(
        publication_id=publication.id,
        media_asset_id=publication.media_asset_id,
        platform=publication.platform,
        scheduled_at=publication.scheduled_at,
        variant=PublicationVariant(
            platform=publication.platform,
            title=str(metadata.get("title") or ""),
            description=str(metadata.get("description") or ""),
            hashtags=hashtags,
            ai_disclosure=str(metadata.get("ai_disclosure") or ""),
            duration_seconds=duration_seconds,
            checksum_sha256=source_checksum,
            source_checksum_sha256=source_checksum,
            scheduling_reason=str(metadata.get("scheduling_reason") or ""),
        ),
        idempotency_key=publication.idempotency_key,
    )


class PublicationRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def load_context(self, media_asset_id: uuid.UUID) -> PublicationContext:
        async with self._session_factory() as session:
            asset = await session.scalar(
                select(MediaAsset).where(
                    MediaAsset.id == media_asset_id,
                    MediaAsset.media_type == MediaType.VIDEO,
                    MediaAsset.status == MediaStatus.READY,
                )
            )
            if asset is None:
                raise LookupError("ready video asset not found")
            script = await session.get(Script, asset.script_id)
            if script is None:
                raise LookupError("script for video asset not found")

        metadata_raw = script.gate_result.get("publication_metadata")
        if not isinstance(metadata_raw, dict):
            raise ValueError("script does not contain publication metadata")
        metadata = cast(dict[str, object], metadata_raw)
        quality_payload_raw = asset.generation_data.get("publication_quality_report")
        if not isinstance(quality_payload_raw, dict):
            raise ValueError("video does not contain a final publication quality report")
        quality_payload = cast(dict[str, object], quality_payload_raw)
        if not asset.checksum_sha256 or not asset.duration_seconds:
            raise ValueError("video checksum and duration are required for publication")
        hashtags = metadata.get("hashtags")
        return PublicationContext(
            media_asset_id=asset.id,
            title=str(metadata.get("title") or ""),
            description=str(metadata.get("description") or ""),
            hashtags=(
                tuple(str(value) for value in cast(list[object], hashtags))
                if isinstance(hashtags, list)
                else ()
            ),
            ai_disclosure=str(metadata.get("ai_disclosure") or ""),
            duration_seconds=asset.duration_seconds,
            checksum_sha256=asset.checksum_sha256,
            contains_watermark=bool(asset.generation_data.get("contains_watermark", False)),
            quality_report=PublicationQualityReport.model_validate(quality_payload),
        )

    async def existing_plan(
        self,
        platform: Platform,
        *,
        idempotency_key: str,
        media_asset_id: uuid.UUID,
    ) -> PlannedPublication | None:
        async with self._session_factory() as session:
            publication = await session.scalar(
                select(Publication).where(
                    Publication.platform == platform,
                    Publication.idempotency_key == idempotency_key,
                )
            )
            if publication is None:
                return None
            if publication.media_asset_id != media_asset_id:
                raise ValueError("publication idempotency key has conflicting media")
            return _planned_publication(publication)

    async def scheduled_times(
        self,
        platform: Platform,
        *,
        since: datetime,
    ) -> tuple[datetime, ...]:
        async with self._session_factory() as session:
            values = await session.scalars(
                select(Publication.scheduled_at).where(
                    Publication.platform == platform,
                    Publication.status.in_(
                        (PublicationStatus.SCHEDULED, PublicationStatus.PUBLISHING)
                    ),
                    Publication.scheduled_at >= since - timedelta(days=1),
                )
            )
            return tuple(values.all())

    async def consecutive_failures(self, platform: Platform) -> int:
        async with self._session_factory() as session:
            statuses = tuple(
                (
                    await session.scalars(
                        select(Publication.status)
                        .where(Publication.platform == platform)
                        .order_by(Publication.created_at.desc())
                        .limit(20)
                    )
                ).all()
            )
        count = 0
        for status in statuses:
            if status != PublicationStatus.FAILED:
                break
            count += 1
        return count

    async def published_checksums(self, platform: Platform) -> set[str]:
        async with self._session_factory() as session:
            values = await session.execute(
                select(MediaAsset.checksum_sha256)
                .join(Publication, Publication.media_asset_id == MediaAsset.id)
                .where(
                    Publication.platform == platform,
                    Publication.status == PublicationStatus.PUBLISHED,
                    MediaAsset.checksum_sha256.is_not(None),
                )
            )
        return {str(value) for value in values.scalars() if value}

    async def persist_plans(
        self,
        plans: Sequence[PlannedPublication],
    ) -> tuple[PlannedPublication, ...]:
        persisted: list[PlannedPublication] = []
        async with self._session_factory() as session, session.begin():
            for plan in plans:
                metadata_payload = {
                    "title": plan.variant.title,
                    "description": plan.variant.description,
                    "hashtags": list(plan.variant.hashtags),
                    "ai_disclosure": plan.variant.ai_disclosure,
                    "duration_seconds": plan.variant.duration_seconds,
                    "source_checksum_sha256": plan.variant.source_checksum_sha256,
                    "scheduling_reason": plan.variant.scheduling_reason,
                }
                inserted_id = await session.scalar(
                    insert(Publication)
                    .values(
                        id=plan.publication_id,
                        media_asset_id=plan.media_asset_id,
                        platform=plan.platform,
                        status=PublicationStatus.SCHEDULED,
                        scheduled_at=plan.scheduled_at,
                        idempotency_key=plan.idempotency_key,
                        metadata_payload=metadata_payload,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["platform", "idempotency_key"],
                    )
                    .returning(Publication.id)
                )
                if inserted_id is not None:
                    command = MessageEnvelope[PublicationPublishRequested](
                        message_type=MessageType.PUBLICATION_PUBLISH_REQUESTED,
                        producer="publication-planner",
                        idempotency_key=f"publish:{plan.idempotency_key}",
                        payload=PublicationPublishRequested(
                            publication_id=inserted_id,
                            media_asset_id=plan.media_asset_id,
                            platform=plan.platform.value,
                        ),
                    )
                    session.add(
                        OutboxMessage(
                            id=uuid.uuid4(),
                            message_type=command.message_type.value,
                            idempotency_key=command.idempotency_key,
                            payload=command.model_dump(mode="json"),
                            correlation_id=command.correlation_id,
                        )
                    )
                publication = await session.scalar(
                    select(Publication).where(
                        Publication.platform == plan.platform,
                        Publication.idempotency_key == plan.idempotency_key,
                    )
                )
                if publication is None:
                    raise RuntimeError("publication plan was not persisted")
                if publication.media_asset_id != plan.media_asset_id:
                    raise ValueError("publication idempotency key has conflicting media")
                persisted.append(_planned_publication(publication))
        return tuple(persisted)

    async def requeue(
        self,
        publication_id: uuid.UUID,
        *,
        idempotency_key: str,
        tiktok_consent: dict[str, object] | None,
    ) -> bool:
        retry_key = (
            f"publication-retry:{publication_id}:"
            f"{hashlib.sha256(idempotency_key.encode()).hexdigest()}"
        )
        async with self._session_factory() as session, session.begin():
            publication = await session.scalar(
                select(Publication).where(Publication.id == publication_id).with_for_update()
            )
            if publication is None:
                raise LookupError(f"publication {publication_id} does not exist")
            if publication.status in {
                PublicationStatus.PUBLISHED,
                PublicationStatus.CANCELLED,
                PublicationStatus.PUBLISHING,
            }:
                raise DuplicatePublicationError(
                    f"publication in {publication.status.value} state cannot be requeued"
                )

            consent_snapshot: dict[str, object] | None = None
            if publication.platform == Platform.TIKTOK:
                if tiktok_consent is None or tiktok_consent.get("consent_granted") is not True:
                    raise ValueError("TikTok retry requires explicit per-publication consent")
                creator_username = (
                    str(tiktok_consent.get("creator_username") or "").lstrip("@").strip()
                )
                privacy_level = str(tiktok_consent.get("privacy_level") or "").strip()
                if not creator_username or not privacy_level:
                    raise ValueError("TikTok consent requires creator and privacy level")
                consent_snapshot = {
                    "consent_granted": True,
                    "creator_username": creator_username,
                    "privacy_level": privacy_level,
                    "disable_comment": bool(tiktok_consent.get("disable_comment", False)),
                    "disable_duet": bool(tiktok_consent.get("disable_duet", False)),
                    "disable_stitch": bool(tiktok_consent.get("disable_stitch", False)),
                }
            elif tiktok_consent is not None:
                raise ValueError("TikTok consent cannot be attached to a YouTube publication")

            metadata = dict(publication.metadata_payload)
            previous_retry_key = metadata.get("publication_retry_idempotency_key")
            if previous_retry_key == retry_key:
                if metadata.get("publication_retry_consent") != consent_snapshot:
                    raise DuplicatePublicationError(
                        "publication retry idempotency key has conflicting consent"
                    )
                return True

            metadata.pop("fallback_queue", None)
            metadata.pop("publication_message_id", None)
            metadata.pop("publication_started_at", None)
            metadata["publication_retry_idempotency_key"] = retry_key
            metadata["publication_retry_consent"] = consent_snapshot
            if consent_snapshot is not None:
                metadata.update(
                    {
                        "tiktok_consent_granted": True,
                        "tiktok_consent_at": datetime.now(UTC).isoformat(),
                        "tiktok_creator_username": consent_snapshot["creator_username"],
                        "tiktok_privacy_level": consent_snapshot["privacy_level"],
                        "tiktok_disable_comment": consent_snapshot["disable_comment"],
                        "tiktok_disable_duet": consent_snapshot["disable_duet"],
                        "tiktok_disable_stitch": consent_snapshot["disable_stitch"],
                    }
                )
            publication.status = PublicationStatus.SCHEDULED
            publication.last_error = None
            publication.metadata_payload = metadata

            command = MessageEnvelope[PublicationPublishRequested](
                message_type=MessageType.PUBLICATION_PUBLISH_REQUESTED,
                producer="publication-operator-retry",
                idempotency_key=retry_key,
                payload=PublicationPublishRequested(
                    publication_id=publication.id,
                    media_asset_id=publication.media_asset_id,
                    platform=publication.platform.value,
                ),
            )
            session.add(
                OutboxMessage(
                    id=uuid.uuid4(),
                    message_type=command.message_type.value,
                    idempotency_key=command.idempotency_key,
                    payload=command.model_dump(mode="json"),
                    correlation_id=command.correlation_id,
                )
            )
            return False

    async def acquire(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
    ) -> PublicationJob | None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": PUBLISHER_CONSUMER_NAME},
            )
            if processed is not None:
                return None
            publication = await session.scalar(
                select(Publication)
                .where(Publication.id == command.payload.publication_id)
                .with_for_update()
            )
            if publication is None:
                raise LookupError(f"publication {command.payload.publication_id} does not exist")
            if publication.media_asset_id != command.payload.media_asset_id:
                raise ValueError("publication command references conflicting media")
            if publication.platform.value != command.payload.platform:
                raise ValueError("publication command references conflicting platform")
            if publication.status == PublicationStatus.CANCELLED:
                raise ValueError("cancelled publication cannot be published")
            if publication.status == PublicationStatus.PUBLISHED:
                session.add(
                    ProcessedMessage(
                        message_id=command.message_id,
                        consumer=PUBLISHER_CONSUMER_NAME,
                    )
                )
                return None

            metadata = dict(publication.metadata_payload)
            active_message = metadata.get("publication_message_id")
            started_at_raw = metadata.get("publication_started_at")
            if (
                publication.status == PublicationStatus.PUBLISHING
                and active_message != str(command.message_id)
                and isinstance(started_at_raw, str)
            ):
                try:
                    started_at = datetime.fromisoformat(started_at_raw)
                except ValueError:
                    started_at = datetime.min.replace(tzinfo=UTC)
                if started_at.tzinfo is None:
                    started_at = started_at.replace(tzinfo=UTC)
                if (datetime.now(UTC) - started_at).total_seconds() < PUBLICATION_LEASE_SECONDS:
                    raise PublicationInProgressError("publication lease is held by another command")

            asset = await session.scalar(
                select(MediaAsset).where(
                    MediaAsset.id == publication.media_asset_id,
                    MediaAsset.media_type == MediaType.VIDEO,
                    MediaAsset.status == MediaStatus.READY,
                )
            )
            if asset is None or not asset.storage_key or not asset.checksum_sha256:
                raise ValueError("publication requires a ready stored video with checksum")
            quality_raw = asset.generation_data.get("publication_quality_report")
            quality = cast(dict[str, object], quality_raw) if isinstance(quality_raw, dict) else {}
            publication.status = PublicationStatus.PUBLISHING
            publication.last_error = None
            publication.metadata_payload = {
                **metadata,
                "publication_message_id": str(command.message_id),
                "publication_started_at": datetime.now(UTC).isoformat(),
            }
            raw_hashtags = metadata.get("hashtags")
            hashtags = (
                tuple(str(value) for value in cast(list[object], raw_hashtags))
                if isinstance(raw_hashtags, list)
                else ()
            )
            return PublicationJob(
                publication_id=publication.id,
                media_asset_id=publication.media_asset_id,
                platform=publication.platform,
                scheduled_at=publication.scheduled_at,
                storage_key=asset.storage_key,
                mime_type=asset.mime_type or "video/mp4",
                checksum_sha256=asset.checksum_sha256,
                title=str(metadata.get("title") or ""),
                description=str(metadata.get("description") or ""),
                hashtags=hashtags,
                ai_disclosure=str(metadata.get("ai_disclosure") or ""),
                duration_seconds=asset.duration_seconds or 0,
                quality_score=_float_value(quality.get("total_score")),
                metadata=metadata,
                existing_external_id=(
                    str(metadata.get("provider_publish_id") or publication.external_id)
                    if metadata.get("provider_publish_id") or publication.external_id
                    else None
                ),
            )

    async def release(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        error_code: str,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            publication = await session.get(
                Publication,
                command.payload.publication_id,
                with_for_update=True,
            )
            if publication is None:
                return
            metadata = dict(publication.metadata_payload)
            if metadata.get("publication_message_id") != str(command.message_id):
                return
            publication.status = PublicationStatus.SCHEDULED
            publication.last_error = error_code[:500]
            publication.metadata_payload = {
                **_without_runtime_state(metadata),
                "provider_last_error_code": error_code[:120],
            }

    async def record_pending(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        result: ProviderPublicationResult,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            publication = await session.get(
                Publication,
                command.payload.publication_id,
                with_for_update=True,
            )
            if publication is None:
                raise LookupError(f"publication {command.payload.publication_id} does not exist")
            metadata = dict(publication.metadata_payload)
            if metadata.get("publication_message_id") != str(command.message_id):
                raise PublicationInProgressError("publication lease changed before status persist")
            publication.status = PublicationStatus.PUBLISHING
            publication.external_id = result.external_id
            publication.external_url = result.external_url
            publication.metadata_payload = {
                **metadata,
                "provider_publish_id": result.metadata.get("publish_id", result.external_id),
                "provider_status": result.provider_status,
                "provider_result": result.metadata,
                "provider_status_checked_at": datetime.now(UTC).isoformat(),
            }

    async def complete(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        result: ProviderPublicationResult,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": PUBLISHER_CONSUMER_NAME},
            )
            if processed is not None:
                return
            publication = await session.get(
                Publication,
                command.payload.publication_id,
                with_for_update=True,
            )
            if publication is None:
                raise LookupError(f"publication {command.payload.publication_id} does not exist")
            publication.status = PublicationStatus.PUBLISHED
            publication.published_at = datetime.now(UTC)
            publication.external_id = result.external_id
            publication.external_url = result.external_url
            publication.last_error = None
            publication.metadata_payload = {
                **_without_runtime_state(
                    dict(publication.metadata_payload),
                    clear_provider_checkpoint=True,
                ),
                "provider_status": result.provider_status,
                "provider_result": result.metadata,
                "provider_status_checked_at": datetime.now(UTC).isoformat(),
            }
            event = MessageEnvelope[PublicationCompleted](
                message_type=MessageType.PUBLICATION_COMPLETED,
                producer=PUBLISHER_CONSUMER_NAME,
                correlation_id=command.correlation_id,
                causation_id=command.message_id,
                trace_id=command.trace_id,
                idempotency_key=f"publication-completed:{command.message_id}",
                payload=PublicationCompleted(
                    publication_id=publication.id,
                    platform=publication.platform.value,
                    external_id=result.external_id,
                    external_url=result.external_url,
                    provider_status=result.provider_status,
                ),
            )
            session.add(
                OutboxMessage(
                    id=uuid.uuid4(),
                    message_type=event.message_type.value,
                    idempotency_key=event.idempotency_key,
                    payload=event.model_dump(mode="json"),
                    correlation_id=event.correlation_id,
                )
            )
            session.add(
                ProcessedMessage(
                    message_id=command.message_id,
                    consumer=PUBLISHER_CONSUMER_NAME,
                )
            )

    async def defer(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        reason_code: str,
        action_required: bool,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": PUBLISHER_CONSUMER_NAME},
            )
            if processed is not None:
                return
            publication = await session.get(
                Publication,
                command.payload.publication_id,
                with_for_update=True,
            )
            if publication is None:
                raise LookupError(f"publication {command.payload.publication_id} does not exist")
            occurred_at = datetime.now(UTC)
            publication.status = PublicationStatus.SCHEDULED
            publication.last_error = reason_code[:500]
            publication.metadata_payload = {
                **_without_runtime_state(dict(publication.metadata_payload)),
                "fallback_queue": {
                    "reason_code": reason_code[:120],
                    "action_required": action_required,
                    "queued_at": occurred_at.isoformat(),
                },
            }
            event = MessageEnvelope[PublicationDeferred](
                message_type=MessageType.PUBLICATION_DEFERRED,
                producer=PUBLISHER_CONSUMER_NAME,
                correlation_id=command.correlation_id,
                causation_id=command.message_id,
                trace_id=command.trace_id,
                idempotency_key=f"publication-deferred:{command.message_id}",
                payload=PublicationDeferred(
                    publication_id=publication.id,
                    platform=publication.platform.value,
                    reason_code=reason_code,
                    action_required=action_required,
                ),
            )
            session.add(
                OutboxMessage(
                    id=uuid.uuid4(),
                    message_type=event.message_type.value,
                    idempotency_key=event.idempotency_key,
                    payload=event.model_dump(mode="json"),
                    correlation_id=event.correlation_id,
                )
            )
            session.add(
                ProcessedMessage(
                    message_id=command.message_id,
                    consumer=PUBLISHER_CONSUMER_NAME,
                )
            )

    async def fail(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        error_code: str,
        error_message: str,
        retryable: bool,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": PUBLISHER_CONSUMER_NAME},
            )
            if processed is not None:
                return
            publication = await session.get(
                Publication,
                command.payload.publication_id,
                with_for_update=True,
            )
            if publication is None:
                raise LookupError(f"publication {command.payload.publication_id} does not exist")
            publication.status = PublicationStatus.FAILED
            publication.last_error = f"{error_code}: {error_message}"[:2_000]
            publication.metadata_payload = {
                **_without_runtime_state(dict(publication.metadata_payload)),
                "provider_last_error_code": error_code[:120],
                "provider_failure_retryable": retryable,
                "provider_failed_at": datetime.now(UTC).isoformat(),
            }
            event = MessageEnvelope[PublicationFailed](
                message_type=MessageType.PUBLICATION_FAILED,
                producer=PUBLISHER_CONSUMER_NAME,
                correlation_id=command.correlation_id,
                causation_id=command.message_id,
                trace_id=command.trace_id,
                idempotency_key=f"publication-failed:{command.message_id}",
                payload=PublicationFailed(
                    publication_id=publication.id,
                    platform=publication.platform.value,
                    retryable=retryable,
                    error_code=error_code,
                ),
            )
            session.add(
                OutboxMessage(
                    id=uuid.uuid4(),
                    message_type=event.message_type.value,
                    idempotency_key=event.idempotency_key,
                    payload=event.model_dump(mode="json"),
                    correlation_id=event.correlation_id,
                )
            )
            session.add(
                ProcessedMessage(
                    message_id=command.message_id,
                    consumer=PUBLISHER_CONSUMER_NAME,
                )
            )
