from __future__ import annotations

import argparse
import asyncio
import subprocess
import uuid
from pathlib import Path

from packages.media.catalog import render_fallback_visual
from packages.media.renderer import FFmpegRenderer
from packages.media.schemas import MediaContext, SceneContext, TimedWord
from packages.media.subtitles import build_aligned_srt
from packages.media.visual_identity import plan_scenes


async def render(output_directory: Path) -> None:
    output_directory.mkdir(parents=True, exist_ok=True)
    directions = (
        "abertura energética sobre inteligência artificial",
        "contexto tecnológico brasileiro",
        "lista de três pontos",
        "comparação entre duas abordagens",
        "mapa das regiões brasileiras",
        "gráfico com 42 por cento de crescimento",
        "linha do tempo da evolução",
        "macrofotografia de uma textura tecnológica",
        "colagem histórica sobre infraestrutura",
        "paisagem luminosa mostrando expansão",
        "detalhe de material orgânico conectado",
        "contraponto visual em duas cores",
        "impacto concreto no cotidiano brasileiro",
        "conclusão otimista",
    )
    scenes = tuple(
        SceneContext(
            position=index,
            narration=f"Esta é a cena {index} do teste técnico do novo sistema visual.",
            visual_direction=direction,
            evidence_urls=("https://example.com/evidence",),
            on_screen_text=f"Cena {index}",
            duration_seconds=1,
        )
        for index, direction in enumerate(directions, start=1)
    )
    context = MediaContext(
        topic_id=uuid.uuid4(),
        topic_title="Teste visual Sinal Futuro",
        topic_summary="Validação local do renderizador multicena.",
        script_id=uuid.uuid4(),
        script=" ".join(scene.narration for scene in scenes),
        video_asset_id=uuid.uuid4(),
        scenes=scenes,
        publication_title="Render multicena",
    )
    plans = plan_scenes(context)
    scene_paths: list[Path] = []
    for plan in plans:
        path = output_directory / f"scene-{plan.position:02d}.png"
        path.write_bytes(render_fallback_visual(plan))
        scene_paths.append(path)

    duration = 14.0
    audio_path = output_directory / "voice-smoke.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=48000:duration=14",
            "-filter:a",
            "volume=0.18",
            str(audio_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subtitle_path = output_directory / "captions.srt"
    words = context.script.split()
    step = duration / len(words)
    aligned_words = tuple(
        TimedWord(word, index * step, (index + 0.82) * step) for index, word in enumerate(words)
    )
    subtitle_path.write_text(build_aligned_srt(aligned_words), encoding="utf-8")
    video_path = output_directory / "renderer-smoke.mp4"
    thumbnail_path = output_directory / "renderer-smoke.png"
    renderer = FFmpegRenderer()
    await renderer.render_scenes(
        scene_paths=tuple(scene_paths),
        scene_plans=plans,
        scene_durations=(duration / len(plans),) * len(plans),
        audio_path=audio_path,
        subtitle_path=subtitle_path,
        output_path=video_path,
        width=1080,
        height=1920,
        source_duration=duration,
        target_duration=duration,
    )
    await renderer.extract_thumbnail(video_path=video_path, output_path=thumbnail_path)
    probe = await renderer.probe_render(video_path)
    if (probe.width, probe.height, probe.video_codec, probe.audio_codec) != (
        1080,
        1920,
        "h264",
        "aac",
    ):
        raise RuntimeError(f"unexpected render probe: {probe}")
    if not 13.9 <= probe.duration_seconds <= 14.1:
        raise RuntimeError(f"unexpected render duration: {probe.duration_seconds}")
    print(
        f"ok {probe.width}x{probe.height} {probe.video_codec}/{probe.audio_codec} "
        f"{probe.duration_seconds:.2f}s"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    asyncio.run(render(args.output_directory.resolve()))


if __name__ == "__main__":
    main()
