from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import uuid
from pathlib import Path

from packages.media.catalog import render_fallback_visual
from packages.media.renderer import FFmpegRenderer
from packages.media.schemas import MediaContext, SceneContext, TimedWord
from packages.media.subtitles import aligned_scene_durations, build_aligned_srt
from packages.media.visual_identity import plan_scenes


def _seconds(timestamp: str) -> float:
    hours, minutes, tail = timestamp.split(":")
    seconds, milliseconds = tail.split(",")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(milliseconds) / 1000


def _timed_words(path: Path) -> tuple[TimedWord, ...]:
    words: list[TimedWord] = []
    for block in re.split(r"\r?\n\r?\n", path.read_text(encoding="utf-8").strip()):
        lines = block.splitlines()
        start_raw, end_raw = lines[1].split(" --> ")
        start, end = _seconds(start_raw), _seconds(end_raw)
        tokens = " ".join(lines[2:]).split()
        step = (end - start) / len(tokens)
        words.extend(
            TimedWord(token, start + index * step, start + (index + 1) * step)
            for index, token in enumerate(tokens)
        )
    return tuple(words)


def _context(path: Path) -> MediaContext:
    payload = json.loads(path.read_text(encoding="utf-8"))
    scenes = tuple(
        SceneContext(
            position=int(scene["position"]),
            narration=str(scene["narration"]),
            visual_direction=str(scene["visual_direction"]),
            evidence_urls=tuple(str(url) for url in scene["evidence_urls"]),
            on_screen_text=str(scene["on_screen_text"]),
            duration_seconds=int(scene["duration_seconds"]),
        )
        for scene in payload["scenes"]
    )
    return MediaContext(
        topic_id=uuid.UUID(payload["topic_id"]),
        topic_title=str(payload["topic_title"]),
        topic_summary=str(payload["topic_summary"]),
        script_id=uuid.UUID(payload["script_id"]),
        script=str(payload["script"]),
        video_asset_id=uuid.uuid4(),
        scenes=scenes,
        publication_title=str(payload["publication_title"]),
    )


async def render(args: argparse.Namespace) -> None:
    context = _context(args.context)
    words = _timed_words(args.timing_srt)
    plans = plan_scenes(context)
    args.output.mkdir(parents=True, exist_ok=True)
    scene_paths: list[Path] = []
    for plan in plans:
        path = args.output / f"scene-{plan.position:02d}.png"
        path.write_bytes(render_fallback_visual(plan))
        scene_paths.append(path)

    subtitle_path = args.output / "captions.srt"
    subtitle_path.write_text(build_aligned_srt(words), encoding="utf-8")
    voiceover_path = args.output / "voiceover.mp3"
    shutil.copyfile(args.voiceover, voiceover_path)
    renderer = FFmpegRenderer()
    source_duration = await renderer.probe_duration(voiceover_path)
    durations = aligned_scene_durations(
        plans,
        words,
        target_duration=args.duration,
    )
    video_path = args.output / "orbita-v5-preview.mp4"
    thumbnail_path = args.output / "orbita-v5-thumbnail.png"
    await renderer.render_scenes(
        scene_paths=tuple(scene_paths),
        scene_plans=plans,
        scene_durations=durations,
        audio_path=voiceover_path,
        subtitle_path=subtitle_path,
        output_path=video_path,
        width=1080,
        height=1920,
        source_duration=source_duration,
        target_duration=args.duration,
    )
    await renderer.extract_thumbnail(
        video_path=video_path,
        output_path=thumbnail_path,
        timestamp_seconds=2.0,
    )
    probe = await renderer.probe_render(video_path)
    print(
        f"ok scenes={len(plans)} {probe.width}x{probe.height} "
        f"{probe.video_codec}/{probe.audio_codec} {probe.duration_seconds:.2f}s"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a zero-cost local media preview")
    parser.add_argument("--context", type=Path, required=True)
    parser.add_argument("--voiceover", type=Path, required=True)
    parser.add_argument("--timing-srt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--duration", type=float, default=65.0)
    asyncio.run(render(parser.parse_args()))


if __name__ == "__main__":
    main()
