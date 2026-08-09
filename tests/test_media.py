from __future__ import annotations

import base64
import io
import uuid
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from packages.contracts.messages import (
    MediaRenderRequested,
    MessageEnvelope,
    MessageType,
    ScriptReady,
)
from packages.database.models import OutboxMessage, ProcessedMessage
from packages.domain.enums import MediaType
from packages.media.catalog import (
    inspect_image,
    render_fallback_visual,
    visual_originality_score,
)
from packages.media.provider import OpenAIMediaProvider
from packages.media.renderer import (
    AudioNormalizationReport,
    RenderProbe,
    RenderQualityAnalysis,
    parse_render_quality_logs,
)
from packages.media.repository import MediaBudgetExceeded
from packages.media.schemas import (
    GeneratedSceneVisual,
    GeneratedVoiceover,
    ImageUsage,
    InspectionUsage,
    MediaContext,
    MediaPersistenceResult,
    SceneContext,
    SceneInspection,
    SpeechUsage,
    TimedWord,
)
from packages.media.service import MediaApprovalRequired, MediaQualityError, MediaService
from packages.media.storyboard import render_storyboard, storyboard_html
from packages.media.subtitles import (
    aligned_scene_durations,
    build_aligned_srt,
    build_srt,
    caption_chunks,
    controlled_highlight_terms,
    reconcile_script_words,
    validate_caption_layout,
)
from packages.media.visual_identity import plan_scenes
from packages.media.voice import (
    built_in_voice_evidence,
    segment_voiceover,
    voice_instructions_with_lexicon,
)
from packages.runtime.pipeline_coordinator import PipelineCoordinator


def media_context() -> MediaContext:
    narrations = tuple(
        " ".join(f"palavra{position}_{index}" for index in range(8)) for position in range(1, 15)
    )
    scenes = tuple(
        SceneContext(
            position=position,
            narration=narrations[position - 1],
            visual_direction=(
                "comparação entre duas tecnologias"
                if position == 4
                else "mapa das regiões brasileiras"
                if position == 5
                else "linha do tempo da evolução"
                if position == 6
                else "contexto tecnológico abstrato"
            ),
            evidence_urls=(f"https://example.com/{position}",),
            on_screen_text=f"Ponto {position}",
            duration_seconds=3 if position == 1 else 4,
        )
        for position in range(1, 15)
    )
    return MediaContext(
        topic_id=uuid.uuid4(),
        topic_title="Inteligência artificial brasileira",
        topic_summary="Uma nova plataforma brasileira ganhou usuários.",
        script_id=uuid.uuid4(),
        script=" ".join(narrations),
        video_asset_id=uuid.uuid4(),
        scenes=scenes,
        publication_title="IA brasileira muda de escala",
    )


def media_command(context: MediaContext) -> MessageEnvelope[MediaRenderRequested]:
    return MessageEnvelope[MediaRenderRequested](
        message_type=MessageType.MEDIA_RENDER_REQUESTED,
        producer="test",
        idempotency_key=f"media:{context.script_id}",
        payload=MediaRenderRequested(
            topic_id=context.topic_id,
            script_id=context.script_id,
            paid_media_approved=True,
            storyboard_approved=True,
        ),
    )


def test_subtitles_are_chunked_and_cover_the_full_duration() -> None:
    script = " ".join(f"palavra{index}" for index in range(18))
    assert [len(chunk.split()) for chunk in caption_chunks(script)] == [6, 6, 6]
    srt = build_srt(script, 65)
    assert "00:00:00,000 -->" in srt
    assert "00:01:05,000" in srt

    aligned = build_aligned_srt(
        (
            TimedWord("Agora", 0.12, 0.42),
            TimedWord("mudou.", 0.45, 0.91),
            TimedWord("Veja", 1.18, 1.48),
            TimedWord("por quê.", 1.52, 2.05),
        )
    )
    assert "00:00:00,040 --> 00:00:00,950" in aligned
    assert "Agora mudou." in aligned

    no_orphans = build_aligned_srt(
        tuple(
            TimedWord(word, index * 0.55, index * 0.55 + 0.45)
            for index, word in enumerate(
                [
                    "Uma",
                    "startup",
                    "brasileira",
                    "acaba",
                    "de",
                    "valer",
                    "1,2",
                    "bilhão",
                    "de",
                    "dólares.",
                ]
            )
        )
    )
    assert all(len(block.splitlines()[2].split()) >= 2 for block in no_orphans.split("\n\n"))


def test_transcription_timestamps_are_projected_onto_exact_script_text() -> None:
    script = "A Enter vale US$ 1,2 bilhão. ChatGPT não é o produto."
    observed = (
        TimedWord("A", 0.0, 0.1),
        TimedWord("Enter", 0.12, 0.40),
        TimedWord("vale", 0.42, 0.62),
        TimedWord("US", 0.64, 0.78),
        TimedWord("1", 0.80, 0.92),
        TimedWord("2", 0.94, 1.05),
        TimedWord("bilhão", 1.08, 1.42),
        TimedWord("chat", 1.60, 1.82),
        TimedWord("GPT", 1.82, 2.02),
        TimedWord("não", 2.05, 2.22),
        TimedWord("é", 2.24, 2.30),
        TimedWord("o", 2.32, 2.38),
        TimedWord("produto", 2.40, 2.72),
    )

    reconciled = reconcile_script_words(script, observed)
    srt = build_aligned_srt(reconciled)

    assert [word.text for word in reconciled] == script.split()
    assert "US$ 1,2 bilhão." in srt
    assert "ChatGPT não é" in srt
    blocks = srt.strip().split("\n\n")
    previous_end = "00:00:00,000"
    for block in blocks:
        timing = block.splitlines()[1]
        start, end = timing.split(" --> ")
        assert start >= previous_end
        previous_end = end


def test_technical_lexicon_highlights_one_term_and_preserves_approved_text() -> None:
    script = "A OpenAI usa PostgreSQL no Brasil."
    observed = (
        TimedWord("A", 0.0, 0.2),
        TimedWord("OpenAI", 0.2, 0.6),
        TimedWord("usa", 0.6, 0.9),
        TimedWord("Postgres", 0.9, 1.4),
        TimedWord("no", 1.4, 1.6),
        TimedWord("Brasil", 1.6, 2.0),
    )

    reconciled = reconcile_script_words(script, observed)
    terms = controlled_highlight_terms(script)
    srt = build_aligned_srt(reconciled, highlight_terms=terms)
    report = validate_caption_layout(srt, expected_script=script)

    assert [word.text for word in reconciled] == script.split()
    assert '<font color="#FF5A36"><b>PostgreSQL</b></font>' in srt
    assert report.valid is True
    assert report.text_matches_script is True
    assert report.highlighted_terms == 1


def test_caption_layout_rejects_platform_unsafe_margin() -> None:
    words = tuple(
        TimedWord(word, index * 0.3, index * 0.3 + 0.25)
        for index, word in enumerate(["Legenda", "curta", "e", "segura", "para", "celular."])
    )
    srt = build_aligned_srt(words)

    report = validate_caption_layout(
        srt,
        expected_script="Legenda curta e segura para celular.",
        margin_v_ass=10,
    )

    assert report.valid is False
    assert any("bottom platform safe zone" in reason for reason in report.reasons)


def test_voice_lexicon_segments_timeline_without_mutating_script() -> None:
    script = "A OpenAI conecta uma API ao PostgreSQL. Depois publica no YouTube."
    instructions = voice_instructions_with_lexicon("Fale em português brasileiro.", script)
    words = tuple(
        TimedWord(word, index * 0.55, index * 0.55 + 0.45)
        for index, word in enumerate(script.split())
    )
    segments = segment_voiceover(words, maximum_words=8)

    assert "OpenAI: pronuncie em pt-BR" in instructions
    assert "não altere nenhuma palavra" in instructions
    assert " ".join(segment.text for segment in segments) == script
    assert segments[0].start_seconds == 0
    assert segments[-1].end_seconds == words[-1].end_seconds
    assert all(segment.metadata()["first_word_index"] >= 0 for segment in segments)


def test_scene_durations_follow_aligned_narration_boundaries() -> None:
    plans = plan_scenes(media_context())
    tokens = [word for plan in plans for word in plan.narration.split()]
    words = tuple(
        TimedWord(token, index * 0.45, (index + 1) * 0.45) for index, token in enumerate(tokens)
    )

    durations = aligned_scene_durations(
        plans,
        words,
        target_duration=len(tokens) * 0.45,
    )

    assert len(durations) == len(plans)
    assert durations[0] == pytest.approx(8 * 0.45)
    assert sum(durations) == pytest.approx(len(tokens) * 0.45)


def test_visual_planner_creates_varied_safe_scene_templates() -> None:
    context = media_context()
    plans = plan_scenes(context)

    assert len(plans) == 12
    assert plans[0].template.value == "opener"
    assert plans[-1].template.value == "conclusion"
    assert len({plan.template for plan in plans}) >= 6
    assert all("Não inclua palavras" in plan.prompt for plan in plans)
    assert all("Trecho narrado nesta cena" in plan.prompt for plan in plans)
    assert all(plan.visual_brief for plan in plans)
    assert all(len(plan.semantic_key) == 64 for plan in plans)
    assert all(len(plan.prompt_hash) == 64 for plan in plans)
    assert len({plan.style_profile for plan in plans}) == 5
    assert " ".join(plan.narration for plan in plans) == context.script


def test_storyboard_renders_semantic_scene_preview() -> None:
    context = media_context()
    plans = plan_scenes(context)

    with Image.open(io.BytesIO(render_storyboard(plans))) as storyboard:
        storyboard_size = storyboard.size
    html = storyboard_html(context.topic_title, plans)

    assert storyboard_size[0] >= 1024
    assert storyboard_size[1] >= 900
    assert "Prévia local" in html
    assert all(plan.visual_brief in html for plan in plans)


def test_fallback_visual_is_valid_and_templates_are_visually_distinct() -> None:
    plans = plan_scenes(media_context())
    first_content = render_fallback_visual(plans[0])
    second_content = render_fallback_visual(plans[3])
    first = inspect_image(first_content)

    assert (first.width, first.height) == (1024, 1536)
    assert first.caption_zone_clear is True
    assert first_content != second_content


def test_local_quality_parsing_and_originality_are_measured() -> None:
    analysis = parse_render_quality_logs(
        "black_duration:1.2\nfreeze_duration:2.4\n"
        "[Parsed_showinfo_3] n: 0 pts: 10\n[Parsed_showinfo_3] n: 1 pts: 20\n",
        "silence_duration:3.0\nSummary:\n  I: -16.1 LUFS\n  Peak: -1.4 dBFS\n",
        duration_seconds=60,
    )

    assert analysis.black_frame_ratio == pytest.approx(0.02)
    assert analysis.silent_ratio == pytest.approx(0.05)
    assert analysis.freeze_ratio == pytest.approx(0.04)
    assert analysis.detected_scene_changes == 2
    assert analysis.integrated_loudness_lufs == pytest.approx(-16.1)
    assert visual_originality_score(("0" * 16, "0" * 16), ()) < 70
    assert visual_originality_score(("0" * 16, "f" * 16), ("a" * 16,)) >= 90


class FakeSpeech:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}

    async def create(self, **kwargs: object) -> SimpleNamespace:
        self.kwargs = kwargs
        return SimpleNamespace(content=b"mp3")


class FakeImages:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}

    async def generate(self, **kwargs: object) -> SimpleNamespace:
        self.kwargs = kwargs
        details = SimpleNamespace(text_tokens=12, image_tokens=0)
        output_details = SimpleNamespace(text_tokens=0, image_tokens=345)
        png = render_fallback_visual(plan_scenes(media_context())[0])
        return SimpleNamespace(
            data=[
                SimpleNamespace(
                    b64_json=base64.b64encode(png).decode(),
                    revised_prompt="revised",
                )
            ],
            usage=SimpleNamespace(
                input_tokens_details=details,
                output_tokens_details=output_details,
            ),
        )


class FakeTranscriptions:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}

    async def create(self, **kwargs: object) -> SimpleNamespace:
        self.kwargs = kwargs
        return SimpleNamespace(
            words=[
                SimpleNamespace(word="Agora", start=0.1, end=0.4),
                SimpleNamespace(word="mudou.", start=0.45, end=0.92),
            ]
        )


class FakeChatCompletions:
    def __init__(self, transcript: str) -> None:
        self.transcript = transcript
        self.kwargs: dict[str, object] = {}

    async def create(self, **kwargs: object) -> SimpleNamespace:
        self.kwargs = kwargs
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        audio=SimpleNamespace(data="bXAz", transcript=self.transcript)
                    )
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=80,
                prompt_tokens_details=SimpleNamespace(audio_tokens=0),
                completion_tokens_details=SimpleNamespace(audio_tokens=1_000),
            ),
        )


def provider(client: object) -> OpenAIMediaProvider:
    return OpenAIMediaProvider(
        client,  # type: ignore[arg-type]
        tts_model="gpt-audio-1.5",
        tts_voice="cedar",
        tts_speed=1.08,
        tts_instructions="Narre naturalmente em português brasileiro.",
        image_model="gpt-image-2",
        image_quality="low",
        vision_model="gpt-5.6-luna",
    )


@pytest.mark.asyncio
async def test_openai_media_provider_uses_bounded_vertical_scene_requests() -> None:
    images = FakeImages()
    client = SimpleNamespace(images=images)
    context = media_context()
    plan = plan_scenes(context)[0]

    result = await provider(client).generate_visual(
        context,
        plan,
        idempotency_key="media:key",
    )

    assert result.content.startswith(b"\x89PNG")
    assert images.kwargs["size"] == "1024x1536"
    assert images.kwargs["quality"] == "low"
    assert images.kwargs["prompt"] == plan.prompt
    assert result.usage.image_output_tokens == 345


@pytest.mark.asyncio
async def test_openai_audio_narration_is_controllable_and_script_safe() -> None:
    context = media_context()
    completions = FakeChatCompletions(context.script)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    result = await provider(client).generate_voiceover(
        context,
        idempotency_key="media:natural",
    )

    assert result.content == b"mp3"
    assert completions.kwargs["modalities"] == ["text", "audio"]
    assert completions.kwargs["audio"] == {"voice": "cedar", "format": "mp3"}
    assert completions.kwargs["timeout"] == 300.0
    assert result.usage.text_input_tokens == 80
    assert result.usage.audio_output_tokens == 1_000


@pytest.mark.asyncio
async def test_openai_audio_narration_rejects_changed_script() -> None:
    context = media_context()
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeChatCompletions("roteiro alterado"))
    )

    with pytest.raises(RuntimeError, match="changed the approved script"):
        await provider(client).generate_voiceover(
            context,
            idempotency_key="media:changed",
        )


@pytest.mark.asyncio
async def test_openai_voice_alignment_requests_word_timestamps() -> None:
    transcriptions = FakeTranscriptions()
    client = SimpleNamespace(audio=SimpleNamespace(transcriptions=transcriptions))

    words = await provider(client).align_voiceover(
        b"mp3",
        "Agora mudou.",
        idempotency_key="media:alignment",
    )

    assert [word.text for word in words] == ["Agora", "mudou."]
    assert transcriptions.kwargs["model"] == "whisper-1"
    assert transcriptions.kwargs["response_format"] == "verbose_json"
    assert transcriptions.kwargs["timestamp_granularities"] == ["word"]


@pytest.mark.asyncio
async def test_openai_speech_endpoint_uses_pinned_tts_model_and_cedar() -> None:
    context = media_context()
    speech = FakeSpeech()
    client = SimpleNamespace(audio=SimpleNamespace(speech=speech))
    speech_provider = OpenAIMediaProvider(
        client,  # type: ignore[arg-type]
        tts_model="gpt-4o-mini-tts-2025-12-15",
        tts_voice="cedar",
        tts_speed=1.08,
        tts_instructions="Fale naturalmente em português brasileiro.",
        image_model="gpt-image-2",
        image_quality="low",
        vision_model="gpt-5.6-luna",
    )

    result = await speech_provider.generate_voiceover(
        context,
        idempotency_key="media:speech",
    )

    assert result.content == b"mp3"
    assert speech.kwargs["model"] == "gpt-4o-mini-tts-2025-12-15"
    assert speech.kwargs["voice"] == "cedar"
    assert speech.kwargs["input"] == context.script
    assert speech.kwargs["instructions"] == "Fale naturalmente em português brasileiro."
    assert "speed" not in speech.kwargs
    assert result.license_data == built_in_voice_evidence(
        model="gpt-4o-mini-tts-2025-12-15",
        voice="cedar",
    )


@pytest.mark.asyncio
async def test_openai_speech_uses_pronunciation_hints_without_changing_input() -> None:
    context = replace(media_context(), script="A OpenAI usa PostgreSQL e uma API.")
    speech = FakeSpeech()
    client = SimpleNamespace(audio=SimpleNamespace(speech=speech))
    speech_provider = OpenAIMediaProvider(
        client,  # type: ignore[arg-type]
        tts_model="gpt-4o-mini-tts-2025-12-15",
        tts_voice="cedar",
        tts_speed=1.0,
        tts_instructions="Fale naturalmente em português brasileiro.",
        image_model="gpt-image-2",
        image_quality="low",
        vision_model="gpt-5.6-luna",
    )

    await speech_provider.generate_voiceover(context, idempotency_key="media:lexicon")

    assert speech.kwargs["input"] == context.script
    assert "OpenAI: pronuncie em pt-BR" in str(speech.kwargs["instructions"])
    assert "PostgreSQL: pronuncie em pt-BR" in str(speech.kwargs["instructions"])


class FakeRepository:
    def __init__(self, context: MediaContext) -> None:
        self.context = context
        self.persisted_assets = ()
        self.costs = None
        self.released = False
        self.rejected_quality_report: dict[str, object] | None = None
        self.failure_reason: str | None = None
        self.reservations: list[Decimal] = []

    async def acquire(self, command: object) -> MediaContext:
        return self.context

    async def release(
        self,
        command: object,
        *,
        quality_report: dict[str, object] | None = None,
        failure_reason: str | None = None,
    ) -> None:
        self.released = True
        self.rejected_quality_report = quality_report
        self.failure_reason = failure_reason

    async def find_cached_visuals(self, prompt_hashes: tuple[str, ...]):
        return {}

    async def recent_visual_fingerprints(self):
        return ()

    async def reserve_budget(
        self,
        command,
        context,
        *,
        estimated_cost_usd: Decimal,
        daily_limit_usd: Decimal,
    ) -> None:
        self.reservations.append(estimated_cost_usd)

    async def persist(self, command, context, generated, assets, costs):
        self.persisted_assets = assets
        self.costs = costs
        return MediaPersistenceResult(video_asset_id=context.video_asset_id)


class FakeProvider:
    def __init__(self) -> None:
        self.called = False
        self.visual_calls = 0

    async def generate_voiceover(
        self, context: MediaContext, *, idempotency_key: str
    ) -> GeneratedVoiceover:
        self.called = True
        return GeneratedVoiceover(
            content=b"fake-mp3",
            model="gpt-audio-1.5",
            voice="cedar",
            usage=SpeechUsage(text_input_tokens=100, audio_output_tokens=1_000),
            license_data=built_in_voice_evidence(model="gpt-audio-1.5", voice="cedar"),
        )

    async def generate_visual(
        self,
        context: MediaContext,
        plan,
        *,
        idempotency_key: str,
    ) -> GeneratedSceneVisual:
        self.called = True
        self.visual_calls += 1
        content = render_fallback_visual(plan)
        image = Image.open(io.BytesIO(content)).convert("RGB")
        draw = ImageDraw.Draw(image)
        x = 40 + (plan.position * 53) % 760
        draw.rectangle((x, 520, x + 160, 920), fill=(245, 245, 235))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return GeneratedSceneVisual(
            plan=plan,
            content=buffer.getvalue(),
            model="gpt-image-2",
            revised_prompt="revised",
            usage=ImageUsage(text_input_tokens=10, image_output_tokens=300),
        )

    async def align_voiceover(
        self, audio: bytes, script: str, *, idempotency_key: str
    ) -> tuple[TimedWord, ...]:
        tokens = script.split()
        step = 58 / len(tokens)
        return tuple(
            TimedWord(token, index * step, (index + 0.82) * step)
            for index, token in enumerate(tokens)
        )

    async def inspect_visuals(self, visuals, *, idempotency_key: str):
        return (
            tuple(
                SceneInspection(
                    position=visual.plan.position,
                    approved=True,
                    quality_score=95,
                    semantic_relevance_score=95,
                    matches_narration=True,
                    contains_text_or_gibberish=False,
                    contains_watermark_or_logo=False,
                    contains_real_person_or_protected_character=False,
                    caption_zone_clear=True,
                )
                for visual in visuals
            ),
            InspectionUsage(model="gpt-5.6-luna", input_tokens=500, output_tokens=100),
        )


class FakeStorage:
    def __init__(self) -> None:
        self.uploads: list[tuple[str, bytes, str]] = []
        self.objects: dict[str, bytes] = {}

    async def upload(self, key: str, content: bytes, mime_type: str) -> None:
        self.uploads.append((key, content, mime_type))
        self.objects[key] = content

    async def download(self, key: str) -> bytes:
        return self.objects[key]

    async def ensure_ready(self) -> None:
        return None


class FakeRenderer:
    def __init__(self, *, source_duration: float = 58.0) -> None:
        self.adjusted_tempo: float | None = None
        self.scene_count = 0
        self.source_duration = source_duration
        self.scene_durations: tuple[float, ...] = ()
        self.normalized = False

    async def adjust_audio_tempo(self, **kwargs: object) -> None:
        self.adjusted_tempo = float(kwargs["tempo"])
        output_path = kwargs["output_path"]
        assert isinstance(output_path, Path)
        output_path.write_bytes(b"adjusted-mp3")

    async def probe_duration(self, audio_path: Path) -> float:
        return self.source_duration

    async def normalize_voiceover(self, **kwargs: object) -> AudioNormalizationReport:
        self.normalized = True
        output_path = kwargs["output_path"]
        assert isinstance(output_path, Path)
        output_path.write_bytes(b"normalized-mp3")
        return AudioNormalizationReport(
            input_duration_seconds=self.source_duration,
            output_duration_seconds=self.source_duration,
            trimmed_seconds=0,
            integrated_loudness_lufs=-16,
            true_peak_dbfs=-1.5,
            silent_ratio=0,
        )

    async def render_scenes(self, **kwargs: object) -> None:
        scene_paths = kwargs["scene_paths"]
        assert isinstance(scene_paths, tuple)
        self.scene_count = len(scene_paths)
        self.scene_durations = kwargs["scene_durations"]  # type: ignore[assignment]
        output_path = kwargs["output_path"]
        assert isinstance(output_path, Path)
        output_path.write_bytes(b"rendered-video")

    async def extract_thumbnail(self, **kwargs: object) -> None:
        output_path = kwargs["output_path"]
        assert isinstance(output_path, Path)
        output_path.write_bytes(b"thumbnail")

    async def probe_render(self, video_path: Path) -> RenderProbe:
        return RenderProbe(
            duration_seconds=58,
            width=1080,
            height=1920,
            video_codec="h264",
            audio_codec="aac",
        )

    async def analyze_render(self, video_path: Path) -> RenderQualityAnalysis:
        return RenderQualityAnalysis(
            black_frame_ratio=0,
            silent_ratio=0,
            freeze_ratio=0,
            detected_scene_changes=max(self.scene_count - 1, 0),
            integrated_loudness_lufs=-16,
            true_peak_dbfs=-1.5,
        )


def build_service(
    context: MediaContext,
    *,
    provider_instance: FakeProvider | None = None,
    storage: FakeStorage | None = None,
    renderer: FakeRenderer | None = None,
    per_video_budget_usd: Decimal = Decimal("3.50"),
):
    repository = FakeRepository(context)
    provider_instance = provider_instance or FakeProvider()
    storage = storage or FakeStorage()
    renderer = renderer or FakeRenderer()
    service = MediaService(
        provider_instance,  # type: ignore[arg-type]
        repository,  # type: ignore[arg-type]
        storage,  # type: ignore[arg-type]
        renderer,  # type: ignore[arg-type]
        SimpleNamespace(  # type: ignore[arg-type]
            info=lambda *args, **kwargs: None,
            warning=lambda *args, **kwargs: None,
        ),
        tts_cost_usd_per_million_characters=Decimal("15"),
        tts_text_input_cost_usd_per_million=Decimal("2.5"),
        tts_audio_output_cost_usd_per_million=Decimal("64"),
        image_text_input_cost_usd_per_million=Decimal("5"),
        image_input_cost_usd_per_million=Decimal("8"),
        image_output_cost_usd_per_million=Decimal("30"),
        inspection_input_cost_usd_per_million=Decimal("1"),
        inspection_output_cost_usd_per_million=Decimal("6"),
        usd_to_brl=Decimal("5.10"),
        tts_speed=1.0,
        similarity_distance=-1,
        per_video_budget_usd=per_video_budget_usd,
    )
    return service, repository, provider_instance, storage, renderer


@pytest.mark.asyncio
async def test_media_service_renders_multiscene_package_with_thumbnail() -> None:
    context = media_context()
    service, repository, _, storage, renderer = build_service(context)

    result = await service.render(media_command(context))

    assert result.video_asset_id == context.video_asset_id
    assert renderer.scene_count == 12
    assert renderer.adjusted_tempo is None
    assert renderer.normalized is True
    assert repository.reservations == [Decimal("3.25")]
    assert len(repository.persisted_assets) == 16
    assert len(storage.uploads) == 16
    assert {asset.media_type for asset in repository.persisted_assets} == set(MediaType)
    images = [asset for asset in repository.persisted_assets if asset.media_type == MediaType.IMAGE]
    assert len(images) == 12
    assert len({asset.generation_data["template"] for asset in images}) >= 6
    video = next(
        asset for asset in repository.persisted_assets if asset.media_type == MediaType.VIDEO
    )
    assert video.duration_seconds == 58
    assert video.generation_data["soundtrack"] == "procedural-rhythmic-orbita-v3"
    assert video.generation_data["soundtrack_ducking"] == "ffmpeg-sidechaincompress-v1"
    assert video.generation_data["publication_quality_report"]["decision"] == "approve"
    voiceover = next(
        asset for asset in repository.persisted_assets if asset.media_type == MediaType.VOICEOVER
    )
    assert voiceover.license_data["voice"] == "cedar"
    assert voiceover.license_data["non_imitative"] is True
    assert voiceover.generation_data["segments"]
    assert repository.costs.total_brl > 0


@pytest.mark.asyncio
async def test_media_service_keeps_one_provider_failure_inside_twelve_image_budget() -> None:
    class FailingImageProvider(FakeProvider):
        async def generate_visual(self, context, plan, *, idempotency_key: str):
            if plan.position == 1:
                self.visual_calls += 1
                raise ConnectionError("image provider unavailable")
            return await super().generate_visual(
                context,
                plan,
                idempotency_key=idempotency_key,
            )

    context = media_context()
    service, repository, _, _, renderer = build_service(
        context,
        provider_instance=FailingImageProvider(),
    )

    await service.render(media_command(context))

    assert renderer.scene_count == 12
    images = [asset for asset in repository.persisted_assets if asset.media_type == MediaType.IMAGE]
    assert sum(asset.generation_data["model"] == "orbita-fallback-v1" for asset in images) == 1
    assert sum(asset.generation_data["model"] == "gpt-image-2" for asset in images) == 11


@pytest.mark.asyncio
async def test_media_service_rejects_irrelevant_visual_without_paid_retry() -> None:
    class RetryingInspectionProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.inspection_calls = 0

        async def inspect_visuals(self, visuals, *, idempotency_key: str):
            self.inspection_calls += 1
            rejected = {1}
            return (
                tuple(
                    SceneInspection(
                        position=visual.plan.position,
                        approved=True,
                        quality_score=95,
                        semantic_relevance_score=(70 if visual.plan.position in rejected else 95),
                        matches_narration=visual.plan.position not in rejected,
                        contains_text_or_gibberish=False,
                        contains_watermark_or_logo=False,
                        contains_real_person_or_protected_character=False,
                        caption_zone_clear=True,
                        rejection_reasons=(
                            ["imagem bonita, mas sem relação com a narração"]
                            if visual.plan.position in rejected
                            else []
                        ),
                    )
                    for visual in visuals
                ),
                InspectionUsage(model="gpt-5.6-luna", input_tokens=500, output_tokens=100),
            )

    context = media_context()
    provider = RetryingInspectionProvider()
    service, repository, _, _, renderer = build_service(
        context,
        provider_instance=provider,
    )

    await service.render(media_command(context))

    assert provider.visual_calls == 12
    assert provider.inspection_calls == 1
    assert renderer.scene_count == 12
    images = [asset for asset in repository.persisted_assets if asset.media_type == MediaType.IMAGE]
    assert sum(asset.generation_data["model"] == "orbita-fallback-v1" for asset in images) == 1


@pytest.mark.asyncio
async def test_media_service_persists_explainable_report_when_final_gate_rejects() -> None:
    class BlackFrameRenderer(FakeRenderer):
        async def analyze_render(self, video_path: Path) -> RenderQualityAnalysis:
            return RenderQualityAnalysis(
                black_frame_ratio=0.2,
                silent_ratio=0,
                freeze_ratio=0,
                detected_scene_changes=11,
                integrated_loudness_lufs=-16,
                true_peak_dbfs=-1.5,
            )

    context = media_context()
    service, repository, _, storage, _ = build_service(
        context,
        renderer=BlackFrameRenderer(),
    )

    with pytest.raises(MediaQualityError, match="decided reject"):
        await service.render(media_command(context))

    assert repository.released is True
    assert repository.rejected_quality_report is not None
    assert repository.rejected_quality_report["decision"] == "reject"
    assert repository.rejected_quality_report["signal_evidence"]["black_frame_ratio"] == 0.2
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_media_service_requires_explicit_paid_approval_before_acquiring() -> None:
    context = media_context()
    service, repository, provider, _, _ = build_service(context)
    unapproved = media_command(context).model_copy(
        update={
            "payload": MediaRenderRequested(
                topic_id=context.topic_id,
                script_id=context.script_id,
            )
        }
    )

    with pytest.raises(MediaApprovalRequired):
        await service.render(unapproved)

    assert provider.called is False
    assert repository.reservations == []


@pytest.mark.asyncio
async def test_media_service_requires_storyboard_approval_before_acquiring() -> None:
    context = media_context()
    service, repository, provider, _, _ = build_service(context)
    unapproved = media_command(context).model_copy(
        update={
            "payload": MediaRenderRequested(
                topic_id=context.topic_id,
                script_id=context.script_id,
                paid_media_approved=True,
            )
        }
    )

    with pytest.raises(MediaApprovalRequired, match="storyboard"):
        await service.render(unapproved)

    assert provider.called is False
    assert repository.reservations == []


@pytest.mark.asyncio
async def test_media_service_blocks_estimate_above_runtime_budget() -> None:
    context = media_context()
    service, repository, provider, _, _ = build_service(
        context,
        per_video_budget_usd=Decimal("3.24"),
    )

    with pytest.raises(MediaBudgetExceeded):
        await service.render(media_command(context))

    assert provider.called is False
    assert repository.reservations == []


@pytest.mark.asyncio
async def test_media_service_checks_storage_before_paid_provider_calls() -> None:
    class UnavailableStorage(FakeStorage):
        async def ensure_ready(self) -> None:
            raise ConnectionError("storage unavailable")

    context = media_context()
    provider_instance = FakeProvider()
    service, repository, _, _, _ = build_service(
        context,
        provider_instance=provider_instance,
        storage=UnavailableStorage(),
    )

    with pytest.raises(ConnectionError, match="storage unavailable"):
        await service.render(media_command(context))

    assert provider_instance.called is False
    assert repository.released is True


@pytest.mark.asyncio
async def test_media_service_rejects_abnormal_voice_before_visual_generation() -> None:
    context = media_context()
    provider_instance = FakeProvider()
    service, repository, _, _, _ = build_service(
        context,
        provider_instance=provider_instance,
        renderer=FakeRenderer(source_duration=742.0),
    )

    with pytest.raises(MediaQualityError, match="safe timeline adjustment range"):
        await service.render(media_command(context))

    assert provider_instance.visual_calls == 0
    assert repository.released is True


@pytest.mark.asyncio
async def test_media_service_does_not_reject_an_intentional_cache_hit_as_duplicate() -> None:
    context = media_context()
    service, repository, _, _, _ = build_service(context)
    plan = plan_scenes(context)[0]
    content = render_fallback_visual(plan)
    fingerprint = inspect_image(content).perceptual_hash

    async def fingerprints() -> tuple[str, ...]:
        return (fingerprint,)

    repository.recent_visual_fingerprints = fingerprints  # type: ignore[method-assign]
    visual = GeneratedSceneVisual(
        plan=plan,
        content=content,
        model="gpt-image-2",
        revised_prompt="cached",
        perceptual_hash=fingerprint,
        cache_hit=True,
        source_asset_id=uuid.uuid4(),
        inspection=SceneInspection(
            position=plan.position,
            approved=True,
            quality_score=95,
            semantic_relevance_score=95,
            matches_narration=True,
            contains_text_or_gibberish=False,
            contains_watermark_or_logo=False,
            contains_real_person_or_protected_character=False,
            caption_zone_clear=True,
        ),
    )

    visuals, _ = await service._apply_visual_gates(
        context,
        (visual,),
        idempotency_key="cache:test",
    )

    assert visuals[0].model == "gpt-image-2"
    assert visuals[0].cache_hit is True


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def begin(self):
        return self

    async def get(self, model: object, identity: object):
        return None

    def add(self, value: object) -> None:
        self.added.append(value)


@pytest.mark.asyncio
async def test_pipeline_coordinator_persists_media_command_and_processed_marker() -> None:
    session = FakeSession()
    coordinator = PipelineCoordinator(
        lambda: session,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(info=lambda *args, **kwargs: None),  # type: ignore[arg-type]
        automatic_media_enabled=True,
    )
    event = MessageEnvelope[ScriptReady](
        message_type=MessageType.SCRIPT_READY,
        producer="research-agent",
        idempotency_key="script-ready:test",
        payload=ScriptReady(
            topic_id=uuid.uuid4(),
            script_id=uuid.uuid4(),
            quality_score=92,
        ),
    )
    assert await coordinator.coordinate_script(event) is True
    outbox = next(value for value in session.added if isinstance(value, OutboxMessage))
    processed = next(value for value in session.added if isinstance(value, ProcessedMessage))
    assert outbox.message_type == MessageType.MEDIA_RENDER_REQUESTED
    command = MessageEnvelope[MediaRenderRequested].model_validate(outbox.payload)
    assert command.payload.script_id == event.payload.script_id
    assert command.payload.paid_media_approved is True
    assert processed.message_id == event.message_id


@pytest.mark.asyncio
async def test_pipeline_coordinator_does_not_queue_paid_media_by_default() -> None:
    session = FakeSession()
    coordinator = PipelineCoordinator(
        lambda: session,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(info=lambda *args, **kwargs: None),  # type: ignore[arg-type]
    )
    event = MessageEnvelope[ScriptReady](
        message_type=MessageType.SCRIPT_READY,
        producer="research-agent",
        idempotency_key="script-ready:manual-media",
        payload=ScriptReady(
            topic_id=uuid.uuid4(),
            script_id=uuid.uuid4(),
            quality_score=92,
        ),
    )

    assert await coordinator.coordinate_script(event) is False
    assert not any(isinstance(value, OutboxMessage) for value in session.added)
    assert any(isinstance(value, ProcessedMessage) for value in session.added)
