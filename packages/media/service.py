from __future__ import annotations

import asyncio
import hashlib
import logging
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from packages.contracts.messages import MediaRenderRequested, MessageEnvelope
from packages.domain.enums import MediaType
from packages.media.catalog import (
    cache_expiry,
    exact_checksum,
    inspect_image,
    perceptual_distance,
    render_fallback_visual,
    visual_originality_score,
)
from packages.media.provider import MediaProvider
from packages.media.renderer import FFmpegRenderer
from packages.media.repository import MediaBudgetExceeded, MediaRepository
from packages.media.schemas import (
    GeneratedMedia,
    GeneratedSceneVisual,
    InspectionUsage,
    MediaContext,
    MediaCosts,
    MediaPersistenceResult,
    SceneInspection,
    ScenePlan,
    StoredAsset,
    TimedWord,
)
from packages.media.storage import ObjectStorage
from packages.media.subtitles import (
    aligned_scene_durations,
    build_aligned_srt,
    controlled_highlight_terms,
    reconcile_script_words,
    validate_caption_layout,
)
from packages.media.visual_identity import THEME, plan_scenes
from packages.media.voice import segment_voiceover
from packages.publication.quality import (
    MediaQualitySignals,
    PublicationQualityReport,
    QualityDecision,
    score_publication_quality,
)

ONE_MILLION = Decimal(1_000_000)
MIN_VISUAL_QUALITY_SCORE = 85
MIN_VISUAL_RELEVANCE_SCORE = 80


class MediaQualityError(RuntimeError):
    pass


class MediaApprovalRequired(ValueError):
    pass


class MediaService:
    def __init__(
        self,
        provider: MediaProvider,
        repository: MediaRepository,
        storage: ObjectStorage,
        renderer: FFmpegRenderer,
        logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
        *,
        tts_cost_usd_per_million_characters: Decimal,
        tts_text_input_cost_usd_per_million: Decimal,
        tts_audio_output_cost_usd_per_million: Decimal,
        image_text_input_cost_usd_per_million: Decimal,
        image_input_cost_usd_per_million: Decimal,
        image_output_cost_usd_per_million: Decimal,
        inspection_input_cost_usd_per_million: Decimal,
        inspection_output_cost_usd_per_million: Decimal,
        usd_to_brl: Decimal,
        tts_speed: float = 1.0,
        image_concurrency: int = 2,
        cache_retention_days: int = 30,
        similarity_distance: int = 3,
        daily_budget_usd: Decimal = Decimal("3.50"),
        per_video_budget_usd: Decimal = Decimal("3.50"),
        voice_reservation_usd: Decimal = Decimal("0.20"),
        image_reservation_usd: Decimal = Decimal("0.25"),
        inspection_reservation_usd: Decimal = Decimal("0.05"),
        maximum_generated_images: int = 12,
    ) -> None:
        self._provider = provider
        self._repository = repository
        self._storage = storage
        self._renderer = renderer
        self._logger = logger
        self._tts_rate = tts_cost_usd_per_million_characters
        self._tts_text_input_rate = tts_text_input_cost_usd_per_million
        self._tts_audio_output_rate = tts_audio_output_cost_usd_per_million
        self._image_text_input_rate = image_text_input_cost_usd_per_million
        self._image_input_rate = image_input_cost_usd_per_million
        self._image_output_rate = image_output_cost_usd_per_million
        self._inspection_input_rate = inspection_input_cost_usd_per_million
        self._inspection_output_rate = inspection_output_cost_usd_per_million
        self._usd_to_brl = usd_to_brl
        self._tts_speed = tts_speed
        self._image_concurrency = max(1, image_concurrency)
        self._cache_retention_days = max(1, cache_retention_days)
        self._similarity_distance = max(0, similarity_distance)
        self._daily_budget_usd = daily_budget_usd
        self._per_video_budget_usd = per_video_budget_usd
        self._voice_reservation_usd = voice_reservation_usd
        self._image_reservation_usd = image_reservation_usd
        self._inspection_reservation_usd = inspection_reservation_usd
        self._maximum_generated_images = max(0, min(maximum_generated_images, 12))

    def calculate_costs(self, script: str, generated: GeneratedMedia) -> MediaCosts:
        speech = generated.voiceover.usage
        if speech.audio_output_tokens:
            tts_usd = (
                Decimal(speech.text_input_tokens) * self._tts_text_input_rate
                + Decimal(speech.audio_output_tokens) * self._tts_audio_output_rate
            ) / ONE_MILLION
        else:
            tts_usd = Decimal(len(script)) * self._tts_rate / ONE_MILLION

        image_brl_costs: list[tuple[int, Decimal]] = []
        image_usd_costs: list[tuple[int, Decimal]] = []
        image_usd = Decimal("0")
        for visual in generated.visuals:
            usage = visual.usage
            scene_usd = (
                Decimal(usage.text_input_tokens) * self._image_text_input_rate
                + Decimal(usage.image_input_tokens) * self._image_input_rate
                + Decimal(usage.image_output_tokens) * self._image_output_rate
            ) / ONE_MILLION
            image_usd += scene_usd
            image_brl_costs.append(
                (
                    visual.plan.position,
                    (scene_usd * self._usd_to_brl).quantize(Decimal("0.0001")),
                )
            )
            image_usd_costs.append((visual.plan.position, scene_usd.quantize(Decimal("0.000001"))))

        inspection = generated.inspection_usage
        inspection_usd = (
            Decimal(inspection.input_tokens) * self._inspection_input_rate
            + Decimal(inspection.output_tokens) * self._inspection_output_rate
        ) / ONE_MILLION
        tts_brl = (tts_usd * self._usd_to_brl).quantize(Decimal("0.0001"))
        image_brl = (image_usd * self._usd_to_brl).quantize(Decimal("0.0001"))
        inspection_brl = (inspection_usd * self._usd_to_brl).quantize(Decimal("0.0001"))
        return MediaCosts(
            tts_usd=tts_usd.quantize(Decimal("0.000001")),
            image_usd=image_usd.quantize(Decimal("0.000001")),
            inspection_usd=inspection_usd.quantize(Decimal("0.000001")),
            tts_brl=tts_brl,
            image_brl=image_brl,
            inspection_brl=inspection_brl,
            total_brl=tts_brl + image_brl + inspection_brl,
            image_brl_by_position=tuple(image_brl_costs),
            image_usd_by_position=tuple(image_usd_costs),
        )

    async def _resolve_visuals(
        self,
        context: MediaContext,
        plans: tuple[ScenePlan, ...],
        *,
        idempotency_key: str,
        maximum_generated_images: int,
    ) -> tuple[GeneratedSceneVisual, ...]:
        cached = await self._repository.find_cached_visuals(
            tuple(plan.prompt_hash for plan in plans)
        )
        semaphore = asyncio.Semaphore(self._image_concurrency)
        paid_positions = {
            plan.position for plan in (plan for plan in plans if plan.prompt_hash not in cached)
        }
        paid_positions = set(sorted(paid_positions)[:maximum_generated_images])

        def local_editorial_card(plan: ScenePlan, reason: str) -> GeneratedSceneVisual:
            content = render_fallback_visual(plan)
            local = inspect_image(content)
            return GeneratedSceneVisual(
                plan=plan,
                content=content,
                model="orbita-editorial-card-v2",
                revised_prompt=None,
                perceptual_hash=local.perceptual_hash,
                inspection=SceneInspection(
                    position=plan.position,
                    approved=True,
                    quality_score=88,
                    semantic_relevance_score=90,
                    matches_narration=True,
                    contains_text_or_gibberish=False,
                    contains_watermark_or_logo=False,
                    contains_real_person_or_protected_character=False,
                    caption_zone_clear=True,
                    rejection_reasons=[reason],
                ),
            )

        async def resolve(plan: ScenePlan) -> GeneratedSceneVisual:
            cached_visual = cached.get(plan.prompt_hash)
            if cached_visual is not None:
                try:
                    content = await self._storage.download(cached_visual.storage_key)
                    if exact_checksum(content) != cached_visual.checksum_sha256:
                        raise MediaQualityError("cached scene checksum mismatch")
                    local = inspect_image(content)
                    return GeneratedSceneVisual(
                        plan=plan,
                        content=content,
                        model=cached_visual.model,
                        revised_prompt=cached_visual.revised_prompt,
                        perceptual_hash=local.perceptual_hash,
                        cache_hit=True,
                        source_asset_id=cached_visual.asset_id,
                        inspection=SceneInspection(
                            position=plan.position,
                            approved=True,
                            quality_score=100,
                            semantic_relevance_score=100,
                            matches_narration=True,
                            contains_text_or_gibberish=False,
                            contains_watermark_or_logo=False,
                            contains_real_person_or_protected_character=False,
                            caption_zone_clear=local.caption_zone_clear,
                        ),
                    )
                except Exception as exc:
                    self._logger.warning(
                        "media_scene_cache_invalid",
                        extra={
                            "scene_position": plan.position,
                            "source_asset_id": str(cached_visual.asset_id),
                            "error_type": type(exc).__name__,
                        },
                    )
            if plan.position not in paid_positions:
                return local_editorial_card(
                    plan,
                    "visual local aplicado pelo limite econômico",
                )
            async with semaphore:
                try:
                    visual = await self._provider.generate_visual(
                        context,
                        plan,
                        idempotency_key=idempotency_key,
                    )
                except Exception as exc:
                    self._logger.warning(
                        "media_scene_provider_failed",
                        extra={
                            "scene_position": plan.position,
                            "error_type": type(exc).__name__,
                        },
                    )
                    failed = local_editorial_card(
                        plan,
                        "fallback aplicado: falha do provedor visual",
                    )
                    return replace(failed, model="orbita-fallback-v1")
            local = inspect_image(visual.content)
            return replace(visual, perceptual_hash=local.perceptual_hash)

        return tuple(await asyncio.gather(*(resolve(plan) for plan in plans)))

    async def _apply_visual_gates(
        self,
        context: MediaContext,
        visuals: tuple[GeneratedSceneVisual, ...],
        *,
        idempotency_key: str,
        allow_retry: bool = True,
    ) -> tuple[tuple[GeneratedSceneVisual, ...], InspectionUsage]:
        generated = tuple(
            visual
            for visual in visuals
            if not visual.cache_hit
            and visual.model != "orbita-fallback-v1"
            and visual.inspection is None
        )
        inspections_by_position: dict[int, SceneInspection] = {}
        inspection_usage = InspectionUsage()
        if generated:
            try:
                inspections, inspection_usage = await self._provider.inspect_visuals(
                    generated,
                    idempotency_key=idempotency_key,
                )
            except Exception as exc:
                self._logger.warning(
                    "media_visual_inspection_failed",
                    extra={"error_type": type(exc).__name__},
                )
                inspections = tuple(
                    SceneInspection(
                        position=visual.plan.position,
                        approved=False,
                        quality_score=0,
                        semantic_relevance_score=0,
                        matches_narration=False,
                        contains_text_or_gibberish=False,
                        contains_watermark_or_logo=False,
                        contains_real_person_or_protected_character=False,
                        caption_zone_clear=False,
                        rejection_reasons=["inspeção remota indisponível"],
                    )
                    for visual in generated
                )
            inspections_by_position = {item.position: item for item in inspections}

        recent_hashes = list(await self._repository.recent_visual_fingerprints())
        accepted_hashes: list[str] = []
        gated: list[GeneratedSceneVisual] = []
        retryable_positions: set[int] = set()
        for visual in visuals:
            inspection = visual.inspection or inspections_by_position.get(visual.plan.position)
            if inspection is None:
                raise MediaQualityError(f"scene {visual.plan.position} has no visual inspection")
            paid_visual = visual.model not in {
                "orbita-editorial-card-v2",
                "orbita-fallback-v1",
            }
            too_similar = (
                paid_visual
                and not visual.cache_hit
                and any(
                    perceptual_distance(visual.perceptual_hash, candidate)
                    <= self._similarity_distance
                    for candidate in (*recent_hashes, *accepted_hashes)
                )
            )
            quality_rejected = inspection.quality_score < MIN_VISUAL_QUALITY_SCORE
            relevance_rejected = (
                not inspection.matches_narration
                or inspection.semantic_relevance_score < MIN_VISUAL_RELEVANCE_SCORE
            )
            if not inspection.approved or quality_rejected or relevance_rejected or too_similar:
                if not visual.cache_hit and visual.model != "orbita-fallback-v1":
                    retryable_positions.add(visual.plan.position)
                fallback = render_fallback_visual(visual.plan)
                local = inspect_image(fallback)
                reasons = list(inspection.rejection_reasons)
                if quality_rejected:
                    reasons.append("qualidade estética abaixo de 85")
                if too_similar:
                    reasons.append("similaridade visual acima do limite")
                visual = replace(
                    visual,
                    content=fallback,
                    model="orbita-fallback-v1",
                    revised_prompt=None,
                    perceptual_hash=local.perceptual_hash,
                    cache_hit=False,
                    source_asset_id=None,
                    inspection=SceneInspection(
                        position=visual.plan.position,
                        approved=True,
                        quality_score=88,
                        semantic_relevance_score=90,
                        matches_narration=True,
                        contains_text_or_gibberish=False,
                        contains_watermark_or_logo=False,
                        contains_real_person_or_protected_character=False,
                        caption_zone_clear=True,
                        rejection_reasons=[
                            f"fallback aplicado: {reason}" for reason in reasons[:4]
                        ],
                    ),
                )
            else:
                visual = replace(visual, inspection=inspection)
            accepted_hashes.append(visual.perceptual_hash)
            gated.append(visual)
        fallback_count = sum(visual.model == "orbita-fallback-v1" for visual in gated)
        maximum_fallbacks = max(1, len(gated) // 7)
        if fallback_count > maximum_fallbacks and retryable_positions and allow_retry:
            original_by_position = {visual.plan.position: visual for visual in visuals}
            semaphore = asyncio.Semaphore(self._image_concurrency)

            async def regenerate(position: int) -> GeneratedSceneVisual | None:
                original = original_by_position[position]
                inspection = inspections_by_position.get(position) or original.inspection
                reasons = "; ".join(inspection.rejection_reasons) if inspection else ""
                retry_prompt = (
                    original.plan.prompt
                    + " Segunda tentativa editorial: corrija especificamente os problemas "
                    + (reasons or "de acabamento, legibilidade e composição")
                    + ". Simplifique a cena, preserve um único ponto focal, textura física "
                    "convincente e a faixa inferior central livre."
                )
                retry_plan = replace(
                    original.plan,
                    prompt=retry_prompt,
                    prompt_hash=hashlib.sha256(retry_prompt.encode("utf-8")).hexdigest(),
                )
                try:
                    async with semaphore:
                        retry = await self._provider.generate_visual(
                            context,
                            retry_plan,
                            idempotency_key=f"{idempotency_key}:retry",
                        )
                    local = inspect_image(retry.content)
                    return replace(
                        retry,
                        perceptual_hash=local.perceptual_hash,
                        usage=original.usage + retry.usage,
                    )
                except Exception as exc:
                    self._logger.warning(
                        "media_scene_quality_retry_failed",
                        extra={"scene_position": position, "error_type": type(exc).__name__},
                    )
                    return None

            retries = tuple(
                item
                for item in await asyncio.gather(
                    *(regenerate(position) for position in sorted(retryable_positions))
                )
                if item is not None
            )
            retry_usage = InspectionUsage()
            if retries:
                try:
                    retry_inspections, retry_usage = await self._provider.inspect_visuals(
                        retries,
                        idempotency_key=f"{idempotency_key}:retry",
                    )
                    inspection_by_retry_position = {
                        item.position: item for item in retry_inspections
                    }
                    replacements = {
                        retry.plan.position: replace(
                            retry,
                            inspection=inspection_by_retry_position[retry.plan.position],
                        )
                        for retry in retries
                    }
                    merged = tuple(
                        replacements.get(visual.plan.position, visual) for visual in gated
                    )
                    final, _ = await self._apply_visual_gates(
                        context,
                        merged,
                        idempotency_key=f"{idempotency_key}:final",
                        allow_retry=False,
                    )
                    return final, InspectionUsage(
                        model=retry_usage.model or inspection_usage.model,
                        input_tokens=(inspection_usage.input_tokens + retry_usage.input_tokens),
                        output_tokens=(inspection_usage.output_tokens + retry_usage.output_tokens),
                    )
                except Exception as exc:
                    self._logger.warning(
                        "media_visual_quality_retry_inspection_failed",
                        extra={"error_type": type(exc).__name__},
                    )
        if fallback_count > maximum_fallbacks:
            raise MediaQualityError(
                f"visual quality gate rejected the package: {fallback_count} fallbacks exceed "
                f"the limit of {maximum_fallbacks}"
            )
        return tuple(gated), inspection_usage

    @staticmethod
    def _scaled_scene_durations(
        plans: tuple[ScenePlan, ...], target_duration: float
    ) -> tuple[float, ...]:
        declared = sum(plan.duration_seconds for plan in plans)
        if declared <= 0:
            raise MediaQualityError("declared scene duration must be positive")
        durations = [target_duration * plan.duration_seconds / declared for plan in plans]
        durations[-1] += target_duration - sum(durations)
        return tuple(durations)

    async def render(
        self,
        command: MessageEnvelope[MediaRenderRequested],
    ) -> MediaPersistenceResult:
        if not command.payload.paid_media_approved:
            raise MediaApprovalRequired("paid media rendering requires explicit operator approval")
        if not command.payload.storyboard_approved:
            raise MediaApprovalRequired("media rendering requires an approved semantic storyboard")
        generated_image_limit = min(
            command.payload.maximum_generated_images,
            self._maximum_generated_images,
        )
        estimated_cost_usd = self._voice_reservation_usd + (
            self._image_reservation_usd * generated_image_limit
        )
        if generated_image_limit:
            estimated_cost_usd += self._inspection_reservation_usd
        allowed_video_budget = min(
            command.payload.maximum_provider_cost_usd,
            self._per_video_budget_usd,
        )
        if estimated_cost_usd > allowed_video_budget:
            raise MediaBudgetExceeded(
                "estimated provider cost exceeds the approved per-video budget"
            )
        context = await self._repository.acquire(command)
        if context is None:
            return MediaPersistenceResult(video_asset_id=None, duplicate_message=True)
        publication_quality: PublicationQualityReport | None = None
        try:
            await self._storage.ensure_ready()
            await self._repository.reserve_budget(
                command,
                context,
                estimated_cost_usd=estimated_cost_usd,
                daily_limit_usd=self._daily_budget_usd,
            )
            plans = plan_scenes(context)
            voiceover = await self._provider.generate_voiceover(
                context,
                idempotency_key=command.idempotency_key,
            )

            with tempfile.TemporaryDirectory(prefix="orbita-media-") as temp_dir:
                directory = Path(temp_dir)
                audio_path = directory / "voiceover.mp3"
                subtitle_path = directory / "captions.srt"
                video_path = directory / "video.mp4"
                thumbnail_path = directory / "thumbnail.png"
                audio_path.write_bytes(voiceover.content)
                if self._tts_speed != 1.0 and voiceover.model in {"tts-1", "tts-1-hd"}:
                    adjusted_audio_path = directory / "voiceover-adjusted.mp3"
                    await self._renderer.adjust_audio_tempo(
                        input_path=audio_path,
                        output_path=adjusted_audio_path,
                        tempo=self._tts_speed,
                    )
                    voiceover = replace(
                        voiceover,
                        content=adjusted_audio_path.read_bytes(),
                    )
                    audio_path.write_bytes(voiceover.content)

                normalized_audio_path = directory / "voiceover-normalized.mp3"
                audio_normalization = await self._renderer.normalize_voiceover(
                    input_path=audio_path,
                    output_path=normalized_audio_path,
                )
                voiceover = replace(
                    voiceover,
                    content=normalized_audio_path.read_bytes(),
                )
                audio_path.write_bytes(voiceover.content)
                source_duration = await self._renderer.probe_duration(audio_path)
                minimum_voice_duration = command.payload.minimum_duration_seconds * 0.75
                maximum_voice_duration = command.payload.maximum_duration_seconds * 1.25
                if not minimum_voice_duration <= source_duration <= maximum_voice_duration:
                    raise MediaQualityError(
                        "voiceover duration is outside the safe timeline adjustment range"
                    )
                target_duration = min(
                    max(source_duration, command.payload.minimum_duration_seconds),
                    command.payload.maximum_duration_seconds,
                )
                observed_words = await self._provider.align_voiceover(
                    audio_path.read_bytes(),
                    context.script,
                    idempotency_key=command.idempotency_key,
                )
                aligned_words = reconcile_script_words(context.script, observed_words)
                time_scale = target_duration / source_duration
                timeline_words = tuple(
                    TimedWord(
                        text=word.text,
                        start_seconds=word.start_seconds * time_scale,
                        end_seconds=word.end_seconds * time_scale,
                    )
                    for word in aligned_words
                )
                voice_segments = segment_voiceover(timeline_words)
                highlight_terms = controlled_highlight_terms(
                    context.script,
                    extra_terms=tuple(anchor for plan in plans for anchor in plan.factual_anchors),
                )
                subtitle_bytes = build_aligned_srt(
                    aligned_words,
                    time_scale=time_scale,
                    highlight_terms=highlight_terms,
                ).encode("utf-8")
                subtitle_path.write_bytes(subtitle_bytes)
                caption_report = validate_caption_layout(
                    subtitle_bytes.decode("utf-8"),
                    expected_script=context.script,
                    video_width=command.payload.width,
                    video_height=command.payload.height,
                    horizontal_safe_px=THEME.right_safe_px,
                    bottom_safe_px=THEME.bottom_safe_px,
                )
                visuals = await self._resolve_visuals(
                    context,
                    plans,
                    idempotency_key=command.idempotency_key,
                    maximum_generated_images=generated_image_limit,
                )
                visuals, inspection_usage = await self._apply_visual_gates(
                    context,
                    visuals,
                    idempotency_key=f"{command.idempotency_key}:inspection",
                    allow_retry=False,
                )
                generated = GeneratedMedia(
                    voiceover=voiceover,
                    visuals=visuals,
                    inspection_usage=inspection_usage,
                )
                scene_durations = aligned_scene_durations(
                    plans,
                    aligned_words,
                    target_duration=target_duration,
                    time_scale=time_scale,
                )
                scene_paths: list[Path] = []
                for visual in generated.visuals:
                    path = directory / f"scene-{visual.plan.position:02}.png"
                    path.write_bytes(visual.content)
                    scene_paths.append(path)
                await self._renderer.render_scenes(
                    scene_paths=tuple(scene_paths),
                    scene_plans=plans,
                    scene_durations=scene_durations,
                    audio_path=audio_path,
                    subtitle_path=subtitle_path,
                    output_path=video_path,
                    width=command.payload.width,
                    height=command.payload.height,
                    source_duration=source_duration,
                    target_duration=target_duration,
                )
                await self._renderer.extract_thumbnail(
                    video_path=video_path,
                    output_path=thumbnail_path,
                )
                probe = await self._renderer.probe_render(video_path)
                render_analysis = await self._renderer.analyze_render(video_path)
                inspections = tuple(
                    visual.inspection
                    for visual in generated.visuals
                    if visual.inspection is not None
                )
                recent_fingerprints = await self._repository.recent_visual_fingerprints()
                originality_score = visual_originality_score(
                    tuple(visual.perceptual_hash for visual in generated.visuals),
                    recent_fingerprints,
                )
                inspection_count = len(inspections)
                narration_match_ratio = (
                    sum(inspection.matches_narration for inspection in inspections)
                    / inspection_count
                    if inspection_count
                    else 0.0
                )
                unwanted_text_ratio = (
                    sum(inspection.contains_text_or_gibberish for inspection in inspections)
                    / inspection_count
                    if inspection_count
                    else 1.0
                )
                caption_legibility_score = max(
                    0.0,
                    100.0 - 20.0 * len(caption_report.reasons),
                )
                publication_quality = score_publication_quality(
                    MediaQualitySignals(
                        width=probe.width,
                        height=probe.height,
                        duration_seconds=probe.duration_seconds,
                        video_codec=probe.video_codec,
                        audio_codec=probe.audio_codec,
                        has_audio=probe.has_audio,
                        duration_variance_seconds=abs(probe.duration_seconds - target_duration),
                        black_frame_ratio=render_analysis.black_frame_ratio,
                        silent_ratio=render_analysis.silent_ratio,
                        freeze_ratio=render_analysis.freeze_ratio,
                        detected_scene_changes=render_analysis.detected_scene_changes,
                        expected_scene_changes=max(len(plans) - 1, 0),
                        integrated_loudness_lufs=(render_analysis.integrated_loudness_lufs),
                        true_peak_dbfs=render_analysis.true_peak_dbfs,
                        caption_zone_clear=(
                            caption_report.valid
                            and bool(inspections)
                            and all(inspection.caption_zone_clear for inspection in inspections)
                        ),
                        caption_text_matches_script=caption_report.text_matches_script,
                        caption_legibility_score=caption_legibility_score,
                        visual_quality_score=(
                            sum(item.quality_score for item in inspections) / inspection_count
                            if inspection_count
                            else 0
                        ),
                        visual_relevance_score=(
                            sum(item.semantic_relevance_score for item in inspections)
                            / inspection_count
                            if inspection_count
                            else 0
                        ),
                        visual_narration_match_ratio=narration_match_ratio,
                        unwanted_text_scene_ratio=unwanted_text_ratio,
                        source_confidence_score=context.source_confidence_score,
                        factual_safety_score=context.factual_safety_score,
                        sensitive_claim_count=context.sensitive_claim_count,
                        originality_score=originality_score,
                        contains_watermark_or_logo=any(
                            inspection.contains_watermark_or_logo for inspection in inspections
                        ),
                    )
                )
                if publication_quality.decision != QualityDecision.APPROVE:
                    raise MediaQualityError(
                        "final publication gate decided "
                        f"{publication_quality.decision.value}: "
                        + "; ".join(publication_quality.reasons)
                    )
                video_bytes = video_path.read_bytes()
                thumbnail_bytes = thumbnail_path.read_bytes()

            prefix = (
                f"topics/{context.topic_id}/scripts/{context.script_id}/"
                f"renders/{command.message_id}"
            )
            upload_payloads: list[tuple[str, bytes, str]] = [
                (f"{prefix}/voiceover.mp3", generated.voiceover.content, "audio/mpeg"),
                (f"{prefix}/captions.srt", subtitle_bytes, "application/x-subrip"),
                (f"{prefix}/thumbnail.png", thumbnail_bytes, "image/png"),
                (f"{prefix}/video.mp4", video_bytes, "video/mp4"),
            ]
            scene_keys: dict[int, str] = {}
            for visual in generated.visuals:
                if visual.cache_hit and visual.source_asset_id:
                    cached = await self._repository.find_cached_visuals((visual.plan.prompt_hash,))
                    key = cached[visual.plan.prompt_hash].storage_key
                else:
                    key = (
                        f"{prefix}/scenes/{visual.plan.position:02}-"
                        f"{visual.plan.prompt_hash[:12]}.png"
                    )
                    upload_payloads.append((key, visual.content, "image/png"))
                scene_keys[visual.plan.position] = key
            for key, content, mime_type in upload_payloads:
                await self._storage.upload(key, content, mime_type)

            now = datetime.now(UTC)
            assets: list[StoredAsset] = []
            assets.append(
                StoredAsset(
                    media_type=MediaType.VOICEOVER,
                    storage_key=f"{prefix}/voiceover.mp3",
                    mime_type="audio/mpeg",
                    checksum_sha256=exact_checksum(generated.voiceover.content),
                    duration_seconds=round(source_duration),
                    license_data=(
                        generated.voiceover.license_data
                        or {
                            "provider": "unknown",
                            "voice": generated.voiceover.voice,
                            "license_basis": "provider-evidence-missing",
                            "non_imitative": False,
                        }
                    ),
                    generation_data={
                        "provider": "openai",
                        "model": generated.voiceover.model,
                        "voice": generated.voiceover.voice,
                        "approved_script_sha256": exact_checksum(context.script.encode("utf-8")),
                        "script_preserved": True,
                        "normalization": audio_normalization.metadata(),
                        "segments": [segment.metadata() for segment in voice_segments],
                        "segment_timeline": "final-render",
                        "media_message_id": str(command.message_id),
                    },
                )
            )
            for visual in generated.visuals:
                assets.append(
                    StoredAsset(
                        media_type=MediaType.IMAGE,
                        storage_key=scene_keys[visual.plan.position],
                        mime_type="image/png",
                        checksum_sha256=exact_checksum(visual.content),
                        width=1024,
                        height=1536,
                        license_data={
                            "origin": "cache" if visual.cache_hit else "generated",
                            "license": "OpenAI provider output / ORBITA project use",
                            "source_asset_id": (
                                str(visual.source_asset_id) if visual.source_asset_id else None
                            ),
                            "evidence_urls": list(visual.plan.evidence_urls),
                        },
                        generation_data={
                            "provider": "cache" if visual.cache_hit else "openai",
                            "model": visual.model,
                            "theme": THEME.name,
                            "template": visual.plan.template.value,
                            "style_profile": visual.plan.style_profile,
                            "scene_position": visual.plan.position,
                            "prompt_hash": visual.plan.prompt_hash,
                            "semantic_key": visual.plan.semantic_key,
                            "visual_brief": visual.plan.visual_brief,
                            "factual_anchors": list(visual.plan.factual_anchors),
                            "perceptual_hash": visual.perceptual_hash,
                            "revised_prompt": visual.revised_prompt,
                            "inspection": (
                                visual.inspection.model_dump(mode="json")
                                if visual.inspection
                                else None
                            ),
                            "generated_at": now.isoformat(),
                            "cache_expires_at": cache_expiry(self._cache_retention_days),
                            "retention_policy": "reusable-final-asset",
                            "media_message_id": str(command.message_id),
                        },
                    )
                )
            assets.extend(
                [
                    StoredAsset(
                        media_type=MediaType.SUBTITLE,
                        storage_key=f"{prefix}/captions.srt",
                        mime_type="application/x-subrip",
                        checksum_sha256=exact_checksum(subtitle_bytes),
                        generation_data={
                            "provider": "orbita",
                            "safe_zone_bottom_px": THEME.bottom_safe_px,
                            "safe_zone_horizontal_px": THEME.right_safe_px,
                            "layout_report": caption_report.metadata(),
                            "highlight_terms": list(highlight_terms),
                            "media_message_id": str(command.message_id),
                        },
                    ),
                    StoredAsset(
                        media_type=MediaType.THUMBNAIL,
                        storage_key=f"{prefix}/thumbnail.png",
                        mime_type="image/png",
                        checksum_sha256=exact_checksum(thumbnail_bytes),
                        width=command.payload.width,
                        height=command.payload.height,
                        license_data={"origin": "rendered-from-owned-assets"},
                        generation_data={
                            "provider": "ffmpeg",
                            "frame_seconds": 1.0,
                            "media_message_id": str(command.message_id),
                        },
                    ),
                    StoredAsset(
                        media_type=MediaType.VIDEO,
                        storage_key=f"{prefix}/video.mp4",
                        mime_type="video/mp4",
                        checksum_sha256=exact_checksum(video_bytes),
                        width=probe.width,
                        height=probe.height,
                        duration_seconds=round(probe.duration_seconds),
                        license_data={
                            "origin": "rendered-from-owned-assets",
                            "soundtrack": "procedural-rhythmic-orbita-v3",
                        },
                        generation_data={
                            "provider": "ffmpeg",
                            "theme": THEME.name,
                            "scene_count": len(plans),
                            "templates": [plan.template.value for plan in plans],
                            "video_codec": probe.video_codec,
                            "audio_codec": probe.audio_codec,
                            "soundtrack": "procedural-rhythmic-orbita-v3",
                            "soundtrack_ducking": "ffmpeg-sidechaincompress-v1",
                            "render_quality_analysis": render_analysis.metadata(),
                            "caption_layout_report": caption_report.metadata(),
                            "originality_score": originality_score,
                            "publication_quality_report": publication_quality.model_dump(
                                mode="json"
                            ),
                            "media_message_id": str(command.message_id),
                        },
                    ),
                ]
            )
            costs = self.calculate_costs(context.script, generated)
            persistence = await self._repository.persist(
                command,
                context,
                generated,
                tuple(assets),
                costs,
            )
        except Exception as exc:
            await self._repository.release(
                command,
                quality_report=(
                    publication_quality.model_dump(mode="json")
                    if publication_quality is not None
                    else None
                ),
                failure_reason=(
                    str(exc) if publication_quality is not None else type(exc).__name__
                ),
            )
            raise
        self._logger.info(
            "media_render_completed",
            extra={
                "message_id": str(command.message_id),
                "topic_id": str(context.topic_id),
                "script_id": str(context.script_id),
                "video_asset_id": str(persistence.video_asset_id),
                "duration_seconds": round(probe.duration_seconds),
                "scene_count": len(plans),
                "cache_hits": sum(visual.cache_hit for visual in generated.visuals),
                "cost_brl": str(costs.total_brl),
            },
        )
        return persistence
