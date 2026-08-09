from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Numeric, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.contracts.messages import (
    MediaReady,
    MediaRenderRequested,
    MessageEnvelope,
    MessageType,
)
from packages.database.models import (
    MediaAsset,
    OutboxMessage,
    ProcessedMessage,
    Script,
    Topic,
    UsageRecord,
)
from packages.domain.enums import MediaStatus, MediaType
from packages.media.schemas import (
    CachedVisual,
    GeneratedMedia,
    MediaContext,
    MediaCosts,
    MediaPersistenceResult,
    SceneContext,
    StoredAsset,
)

CONSUMER_NAME = "media-worker"
LEASE_DURATION = timedelta(minutes=15)


def _scene_contexts(gate_result: dict[str, Any]) -> tuple[SceneContext, ...]:
    raw_scenes = gate_result.get("scenes")
    if not isinstance(raw_scenes, list):
        return ()
    scenes: list[SceneContext] = []
    for raw_scene in cast(list[object], raw_scenes):
        if not isinstance(raw_scene, dict):
            continue
        scene = cast(dict[str, object], raw_scene)
        evidence = scene.get("evidence_urls")
        evidence_urls = (
            tuple(str(url) for url in cast(list[object], evidence))
            if isinstance(evidence, list)
            else ()
        )
        scenes.append(
            SceneContext(
                position=int(cast(int | str, scene.get("position", 0))),
                narration=str(scene.get("narration") or ""),
                visual_direction=str(scene.get("visual_direction") or ""),
                evidence_urls=evidence_urls,
                on_screen_text=str(scene.get("on_screen_text") or ""),
                duration_seconds=int(cast(int | str, scene.get("duration_seconds", 0))),
            )
        )
    return tuple(scenes)


def _publication_title(gate_result: dict[str, Any]) -> str:
    metadata = gate_result.get("publication_metadata")
    if not isinstance(metadata, dict):
        return ""
    return str(cast(dict[str, object], metadata).get("title") or "")


def _publication_metadata(gate_result: dict[str, Any]) -> dict[str, object]:
    metadata = gate_result.get("publication_metadata")
    return cast(dict[str, object], metadata) if isinstance(metadata, dict) else {}


def _source_confidence(gate_result: dict[str, Any]) -> float:
    audit = gate_result.get("deterministic_editorial_audit")
    if isinstance(audit, dict):
        value = cast(dict[str, object], audit).get("confidence_score")
        if isinstance(value, int | float):
            return float(value)
    provider_gate = gate_result.get("editorial_gate")
    if isinstance(provider_gate, dict):
        value = cast(dict[str, object], provider_gate).get("confidence_score")
        if isinstance(value, int | float):
            return float(value)
    return 85.0


def _factual_safety(gate_result: dict[str, Any]) -> tuple[float, int]:
    scores: list[float] = []
    audit = gate_result.get("deterministic_editorial_audit")
    if isinstance(audit, dict):
        audit_values = cast(dict[str, object], audit)
        for field in ("factual_score", "safety_score"):
            value = audit_values.get(field)
            if isinstance(value, int | float):
                scores.append(float(value))
    sensitive_claims = 0
    claims = gate_result.get("factual_claims")
    if isinstance(claims, list):
        for raw_claim in cast(list[object], claims):
            if not isinstance(raw_claim, dict):
                continue
            claim = cast(dict[str, object], raw_claim)
            if claim.get("sensitive") is True or claim.get("risk_category") not in {
                None,
                "none",
            }:
                sensitive_claims += 1
    return (min(scores) if scores else 100.0, sensitive_claims)


class MediaInProgressError(RuntimeError):
    pass


class MediaBudgetExceeded(ValueError):
    pass


class MediaRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def acquire(
        self,
        command: MessageEnvelope[MediaRenderRequested],
    ) -> MediaContext | None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": CONSUMER_NAME},
            )
            if processed is not None:
                return None

            script = await session.scalar(
                select(Script).where(Script.id == command.payload.script_id).with_for_update()
            )
            if script is None or script.topic_id != command.payload.topic_id:
                raise LookupError("media command references an unknown topic/script pair")
            topic = await session.get(Topic, script.topic_id)
            if topic is None:
                raise LookupError(f"topic {script.topic_id} does not exist")

            videos = list(
                (
                    await session.scalars(
                        select(MediaAsset)
                        .where(
                            MediaAsset.script_id == script.id,
                            MediaAsset.media_type == MediaType.VIDEO,
                        )
                        .order_by(MediaAsset.created_at.desc())
                    )
                ).all()
            )
            now = datetime.now(UTC)
            command_id = str(command.message_id)
            video = next(
                (
                    item
                    for item in videos
                    if item.generation_data.get("media_message_id") == command_id
                ),
                None,
            )
            for item in videos:
                started_raw = item.generation_data.get("media_started_at")
                if item.status != MediaStatus.PROCESSING or not isinstance(started_raw, str):
                    continue
                started = datetime.fromisoformat(started_raw)
                if now - started < LEASE_DURATION and item is not video:
                    raise MediaInProgressError("another media command has an active lease")
                if now - started < LEASE_DURATION and item is video:
                    raise MediaInProgressError("media command already has an active lease")

            if video is None:
                video = MediaAsset(
                    id=uuid.uuid4(),
                    script_id=script.id,
                    media_type=MediaType.VIDEO,
                    status=MediaStatus.PROCESSING,
                    generation_data={},
                )
                session.add(video)
            video.status = MediaStatus.PROCESSING
            video.generation_data = {
                **(video.generation_data or {}),
                "media_message_id": command_id,
                "media_started_at": now.isoformat(),
            }
            publication_metadata = _publication_metadata(script.gate_result)
            hashtags = publication_metadata.get("hashtags")
            factual_safety_score, sensitive_claim_count = _factual_safety(script.gate_result)
            return MediaContext(
                topic_id=topic.id,
                topic_title=topic.title,
                topic_summary=str(script.gate_result.get("summary") or topic.description or ""),
                script_id=script.id,
                script=script.content,
                video_asset_id=video.id,
                scenes=_scene_contexts(script.gate_result),
                publication_title=_publication_title(script.gate_result),
                publication_description=str(publication_metadata.get("description") or ""),
                publication_hashtags=(
                    tuple(str(value) for value in cast(list[object], hashtags))
                    if isinstance(hashtags, list)
                    else ()
                ),
                ai_disclosure=str(publication_metadata.get("ai_disclosure") or ""),
                source_confidence_score=_source_confidence(script.gate_result),
                factual_safety_score=factual_safety_score,
                sensitive_claim_count=sensitive_claim_count,
            )

    async def find_cached_visuals(
        self,
        prompt_hashes: tuple[str, ...],
    ) -> dict[str, CachedVisual]:
        if not prompt_hashes:
            return {}
        async with self._session_factory() as session:
            assets = list(
                (
                    await session.scalars(
                        select(MediaAsset)
                        .where(
                            MediaAsset.media_type == MediaType.IMAGE,
                            MediaAsset.status == MediaStatus.READY,
                            MediaAsset.storage_key.is_not(None),
                            MediaAsset.checksum_sha256.is_not(None),
                            MediaAsset.generation_data["prompt_hash"]
                            .as_string()
                            .in_(prompt_hashes),
                        )
                        .order_by(MediaAsset.created_at.desc())
                    )
                ).all()
            )
        cached: dict[str, CachedVisual] = {}
        now = datetime.now(UTC)
        for asset in assets:
            prompt_hash = str(asset.generation_data.get("prompt_hash") or "")
            if not prompt_hash or prompt_hash in cached:
                continue
            expires_at_raw = asset.generation_data.get("cache_expires_at")
            if isinstance(expires_at_raw, str):
                try:
                    expires_at = datetime.fromisoformat(expires_at_raw.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=UTC)
                if expires_at <= now:
                    continue
            cached[prompt_hash] = CachedVisual(
                asset_id=asset.id,
                storage_key=str(asset.storage_key),
                checksum_sha256=str(asset.checksum_sha256),
                perceptual_hash=str(asset.generation_data.get("perceptual_hash") or ""),
                model=str(asset.generation_data.get("model") or "cache"),
                revised_prompt=cast(
                    str | None,
                    asset.generation_data.get("revised_prompt"),
                ),
            )
        return cached

    async def reserve_budget(
        self,
        command: MessageEnvelope[MediaRenderRequested],
        context: MediaContext,
        *,
        estimated_cost_usd: Decimal,
        daily_limit_usd: Decimal,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('orbita-media-budget'))")
            )
            message_id = str(command.message_id)
            existing = await session.scalar(
                select(UsageRecord.id).where(
                    UsageRecord.operation == "media_budget_reservation",
                    UsageRecord.extra_data["message_id"].as_string() == message_id,
                )
            )
            if existing is not None:
                return
            since = datetime.now(UTC) - timedelta(hours=24)
            reserved = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            UsageRecord.extra_data["estimated_cost_usd"]
                            .as_string()
                            .cast(Numeric(10, 4))
                        ),
                        0,
                    )
                ).where(
                    UsageRecord.operation == "media_budget_reservation",
                    UsageRecord.occurred_at >= since,
                )
            )
            reserved_usd = Decimal(str(reserved or 0))
            if reserved_usd + estimated_cost_usd > daily_limit_usd:
                raise MediaBudgetExceeded(
                    "daily media budget would be exceeded before provider calls"
                )
            session.add(
                UsageRecord(
                    id=uuid.uuid4(),
                    topic_id=context.topic_id,
                    provider="budget",
                    operation="media_budget_reservation",
                    quantity=estimated_cost_usd,
                    unit="usd_reserved",
                    cost_brl=Decimal("0"),
                    occurred_at=datetime.now(UTC),
                    extra_data={
                        "message_id": message_id,
                        "estimated_cost_usd": str(estimated_cost_usd),
                        "daily_limit_usd": str(daily_limit_usd),
                    },
                )
            )

    async def recent_visual_fingerprints(self, *, limit: int = 300) -> tuple[str, ...]:
        async with self._session_factory() as session:
            assets = list(
                (
                    await session.scalars(
                        select(MediaAsset)
                        .where(
                            MediaAsset.media_type == MediaType.IMAGE,
                            MediaAsset.status == MediaStatus.READY,
                        )
                        .order_by(MediaAsset.created_at.desc())
                        .limit(limit)
                    )
                ).all()
            )
        return tuple(
            value
            for asset in assets
            if isinstance(value := asset.generation_data.get("perceptual_hash"), str) and value
        )

    async def release(
        self,
        command: MessageEnvelope[MediaRenderRequested],
        *,
        quality_report: dict[str, object] | None = None,
        failure_reason: str | None = None,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            video = await session.scalar(
                select(MediaAsset)
                .where(
                    MediaAsset.script_id == command.payload.script_id,
                    MediaAsset.media_type == MediaType.VIDEO,
                )
                .order_by(MediaAsset.created_at.desc())
                .with_for_update()
            )
            if video is None or (video.generation_data or {}).get("media_message_id") != str(
                command.message_id
            ):
                return
            video.status = MediaStatus.FAILED
            generation_data = {
                key: value
                for key, value in (video.generation_data or {}).items()
                if key != "media_started_at"
            }
            if quality_report is not None:
                generation_data["publication_quality_report"] = quality_report
            if failure_reason:
                generation_data["last_quality_error"] = failure_reason[:1_000]
            video.generation_data = generation_data

    async def persist(
        self,
        command: MessageEnvelope[MediaRenderRequested],
        context: MediaContext,
        generated: GeneratedMedia,
        assets: tuple[StoredAsset, ...],
        costs: MediaCosts,
    ) -> MediaPersistenceResult:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": CONSUMER_NAME},
            )
            if processed is not None:
                return MediaPersistenceResult(video_asset_id=None, duplicate_message=True)

            script = await session.scalar(
                select(Script).where(Script.id == context.script_id).with_for_update()
            )
            if script is None:
                raise LookupError(f"script {context.script_id} does not exist")
            topic = await session.get(Topic, context.topic_id, with_for_update=True)
            if topic is None:
                raise LookupError(f"topic {context.topic_id} does not exist")

            for stored in assets:
                if stored.media_type == MediaType.VIDEO:
                    asset = await session.get(MediaAsset, context.video_asset_id)
                    if asset is None:
                        raise LookupError(f"video asset {context.video_asset_id} does not exist")
                else:
                    asset = MediaAsset(
                        id=uuid.uuid4(),
                        script_id=context.script_id,
                        media_type=stored.media_type,
                    )
                    session.add(asset)
                asset.status = MediaStatus.READY
                asset.storage_key = stored.storage_key
                asset.mime_type = stored.mime_type
                asset.checksum_sha256 = stored.checksum_sha256
                asset.width = stored.width
                asset.height = stored.height
                asset.duration_seconds = stored.duration_seconds
                asset.license_data = stored.license_data
                asset.generation_data = stored.generation_data

            occurred_at = datetime.now(UTC)
            session.add_all(
                [
                    UsageRecord(
                        id=uuid.uuid4(),
                        topic_id=context.topic_id,
                        provider="openai",
                        operation="media_voiceover",
                        quantity=Decimal(
                            generated.voiceover.usage.audio_output_tokens or len(context.script)
                        ),
                        unit=(
                            "audio_tokens"
                            if generated.voiceover.usage.audio_output_tokens
                            else "characters"
                        ),
                        cost_brl=costs.tts_brl,
                        occurred_at=occurred_at,
                        extra_data={
                            "model": generated.voiceover.model,
                            "voice": generated.voiceover.voice,
                            "text_input_tokens": generated.voiceover.usage.text_input_tokens,
                            "audio_output_tokens": generated.voiceover.usage.audio_output_tokens,
                            "cost_usd": str(costs.tts_usd),
                        },
                    ),
                ]
            )
            image_costs = dict(costs.image_brl_by_position)
            image_usd_costs = dict(costs.image_usd_by_position)
            for visual in generated.visuals:
                session.add(
                    UsageRecord(
                        id=uuid.uuid4(),
                        topic_id=context.topic_id,
                        provider="cache" if visual.cache_hit else "openai",
                        operation=(
                            "media_scene_cache_hit" if visual.cache_hit else "media_scene_image"
                        ),
                        quantity=Decimal(0 if visual.cache_hit else 1),
                        unit="images",
                        cost_brl=image_costs.get(visual.plan.position, Decimal("0")),
                        occurred_at=occurred_at,
                        extra_data={
                            "model": visual.model,
                            "scene_position": visual.plan.position,
                            "template": visual.plan.template.value,
                            "style_profile": visual.plan.style_profile,
                            "prompt_hash": visual.plan.prompt_hash,
                            "semantic_key": visual.plan.semantic_key,
                            "visual_brief": visual.plan.visual_brief,
                            "factual_anchors": list(visual.plan.factual_anchors),
                            "source_asset_id": (
                                str(visual.source_asset_id) if visual.source_asset_id else None
                            ),
                            "text_input_tokens": visual.usage.text_input_tokens,
                            "image_input_tokens": visual.usage.image_input_tokens,
                            "image_output_tokens": visual.usage.image_output_tokens,
                            "cost_usd": str(
                                image_usd_costs.get(visual.plan.position, Decimal("0"))
                            ),
                        },
                    )
                )
            if generated.inspection_usage.input_tokens or generated.inspection_usage.output_tokens:
                session.add(
                    UsageRecord(
                        id=uuid.uuid4(),
                        topic_id=context.topic_id,
                        provider="openai",
                        operation="media_visual_inspection",
                        quantity=Decimal(
                            generated.inspection_usage.input_tokens
                            + generated.inspection_usage.output_tokens
                        ),
                        unit="tokens",
                        cost_brl=costs.inspection_brl,
                        occurred_at=occurred_at,
                        extra_data={
                            "model": generated.inspection_usage.model,
                            "input_tokens": generated.inspection_usage.input_tokens,
                            "output_tokens": generated.inspection_usage.output_tokens,
                            "cost_usd": str(costs.inspection_usd),
                        },
                    )
                )
            topic.accumulated_cost_brl += costs.total_brl

            video = next(item for item in assets if item.media_type == MediaType.VIDEO)
            event = MessageEnvelope[MediaReady](
                message_type=MessageType.MEDIA_READY,
                producer=CONSUMER_NAME,
                correlation_id=command.correlation_id,
                causation_id=command.message_id,
                trace_id=command.trace_id,
                idempotency_key=f"media-ready:{command.message_id}",
                payload=MediaReady(
                    topic_id=context.topic_id,
                    script_id=context.script_id,
                    media_asset_id=context.video_asset_id,
                    checksum_sha256=video.checksum_sha256,
                ),
            )
            session.add(
                OutboxMessage(
                    id=uuid.uuid4(),
                    message_type=event.message_type.value,
                    idempotency_key=event.idempotency_key,
                    payload=event.model_dump(mode="json"),
                    correlation_id=command.correlation_id,
                )
            )
            session.add(ProcessedMessage(message_id=command.message_id, consumer=CONSUMER_NAME))
            return MediaPersistenceResult(video_asset_id=context.video_asset_id)
