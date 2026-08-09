from __future__ import annotations

import asyncio
import json
import math
import re
import textwrap
from dataclasses import dataclass
from pathlib import Path

from packages.media.schemas import ScenePlan
from packages.media.subtitles import caption_force_style
from packages.media.visual_identity import THEME


class RenderError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RenderProbe:
    duration_seconds: float
    width: int
    height: int
    video_codec: str
    audio_codec: str
    has_audio: bool = True


@dataclass(frozen=True, slots=True)
class AudioNormalizationReport:
    input_duration_seconds: float
    output_duration_seconds: float
    trimmed_seconds: float
    integrated_loudness_lufs: float
    true_peak_dbfs: float
    silent_ratio: float

    def metadata(self) -> dict[str, float]:
        return {
            "input_duration_seconds": self.input_duration_seconds,
            "output_duration_seconds": self.output_duration_seconds,
            "trimmed_seconds": self.trimmed_seconds,
            "integrated_loudness_lufs": self.integrated_loudness_lufs,
            "true_peak_dbfs": self.true_peak_dbfs,
            "silent_ratio": self.silent_ratio,
        }


@dataclass(frozen=True, slots=True)
class RenderQualityAnalysis:
    black_frame_ratio: float
    silent_ratio: float
    freeze_ratio: float
    detected_scene_changes: int
    integrated_loudness_lufs: float
    true_peak_dbfs: float

    def metadata(self) -> dict[str, float | int]:
        return {
            "black_frame_ratio": self.black_frame_ratio,
            "silent_ratio": self.silent_ratio,
            "freeze_ratio": self.freeze_ratio,
            "detected_scene_changes": self.detected_scene_changes,
            "integrated_loudness_lufs": self.integrated_loudness_lufs,
            "true_peak_dbfs": self.true_peak_dbfs,
        }


def _sum_durations(log: str, label: str) -> float:
    return sum(float(value) for value in re.findall(rf"{re.escape(label)}[:=]\s*([0-9.]+)", log))


def _last_finite_metric(log: str, pattern: str, default: float) -> float:
    matches = re.findall(pattern, log, flags=re.IGNORECASE)
    for raw in reversed(matches):
        try:
            value = float(raw)
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return default


def parse_audio_quality_log(log: str, *, duration_seconds: float) -> tuple[float, float, float]:
    silence = min(_sum_durations(log, "silence_duration"), duration_seconds)
    loudness = _last_finite_metric(
        log,
        r"\bI:\s*(-?[0-9]+(?:\.[0-9]+)?)\s+LUFS",
        -99.0,
    )
    peak = _last_finite_metric(
        log,
        r"\bPeak:\s*(-?[0-9]+(?:\.[0-9]+)?)\s+dBFS",
        0.0,
    )
    return (
        round(silence / max(duration_seconds, 0.001), 6),
        loudness,
        peak,
    )


def parse_render_quality_logs(
    video_log: str,
    audio_log: str,
    *,
    duration_seconds: float,
) -> RenderQualityAnalysis:
    black_duration = min(_sum_durations(video_log, "black_duration"), duration_seconds)
    freeze_duration = min(_sum_durations(video_log, "freeze_duration"), duration_seconds)
    scene_changes = len(re.findall(r"Parsed_showinfo[^\n]*\bn:\s*\d+", video_log))
    silent_ratio, loudness, peak = parse_audio_quality_log(
        audio_log,
        duration_seconds=duration_seconds,
    )
    return RenderQualityAnalysis(
        black_frame_ratio=round(black_duration / max(duration_seconds, 0.001), 6),
        silent_ratio=silent_ratio,
        freeze_ratio=round(freeze_duration / max(duration_seconds, 0.001), 6),
        detected_scene_changes=scene_changes,
        integrated_loudness_lufs=loudness,
        true_peak_dbfs=peak,
    )


def _escape_drawtext(value: str) -> str:
    return (
        value.replace("\\", r"\\")
        .replace("'", r"\'")
        .replace(":", r"\:")
        .replace("%", r"\%")
        .replace("[", r"\[")
        .replace("]", r"\]")
        .replace("\n", r"\n")
    )


def _scene_headline(value: str) -> str:
    normalized = " ".join(value.upper().split())
    return "\n".join(textwrap.wrap(normalized, width=24)[:2])


def _motion_filter(motion: str, width: int, height: int) -> str:
    zoom = "min(zoom+0.0012,1.18)"
    x = "iw/2-(iw/zoom/2)"
    y = "ih/2-(ih/zoom/2)"
    if motion == "punch_in":
        zoom = "min(zoom+0.0032,1.26)"
    elif motion == "zoom_out":
        zoom = "if(eq(on,1),1.22,max(1.0,zoom-0.0014))"
    elif motion == "drift_zoom":
        zoom = "min(zoom+0.0015,1.20)"
        x = "min((iw-iw/zoom),on*0.75)"
    elif motion == "pan_right":
        x = "min((iw-iw/zoom),on*0.95)"
    elif motion == "pan_left":
        x = "max(0,(iw-iw/zoom)-on*0.95)"
    elif motion == "pan_up":
        y = "max(0,(ih-ih/zoom)-on*0.80)"
    return f"zoompan=z='{zoom}':x='{x}':y='{y}':d=1:s={width}x{height}:fps=30"


class FFmpegRenderer:
    def __init__(self, *, ffmpeg_path: str = "ffmpeg", ffprobe_path: str = "ffprobe") -> None:
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path

    async def probe_duration(self, audio_path: Path) -> float:
        process = await asyncio.create_subprocess_exec(
            self._ffprobe_path,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(audio_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(f"ffprobe failed: {stderr.decode(errors='replace')[-500:]}")
        duration = float(json.loads(stdout)["format"]["duration"])
        if duration <= 0:
            raise RenderError("ffprobe returned a non-positive duration")
        return duration

    async def probe_render(self, video_path: Path) -> RenderProbe:
        process = await asyncio.create_subprocess_exec(
            self._ffprobe_path,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height:format=duration",
            "-of",
            "json",
            str(video_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(f"render probe failed: {stderr.decode(errors='replace')[-500:]}")
        payload = json.loads(stdout)
        video = next(stream for stream in payload["streams"] if stream["codec_type"] == "video")
        audio = next(
            (stream for stream in payload["streams"] if stream["codec_type"] == "audio"),
            None,
        )
        return RenderProbe(
            duration_seconds=float(payload["format"]["duration"]),
            width=int(video["width"]),
            height=int(video["height"]),
            video_codec=str(video["codec_name"]),
            audio_codec=str(audio["codec_name"]) if audio else "",
            has_audio=audio is not None,
        )

    async def adjust_audio_tempo(
        self,
        *,
        input_path: Path,
        output_path: Path,
        tempo: float,
    ) -> None:
        if not 0.5 <= tempo <= 2.0:
            raise RenderError("audio tempo must be between 0.5 and 2.0")
        process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-y",
            "-i",
            input_path.name,
            "-filter:a",
            f"atempo={tempo:.6f}",
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "160k",
            output_path.name,
            cwd=str(output_path.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(
                f"ffmpeg audio tempo adjustment failed: {stderr.decode(errors='replace')[-1000:]}"
            )

    async def _analyze_audio(self, audio_path: Path) -> str:
        process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-hide_banner",
            "-nostats",
            "-i",
            audio_path.name,
            "-vn",
            "-af",
            "silencedetect=n=-45dB:d=0.35,ebur128=peak=true",
            "-f",
            "null",
            "-",
            cwd=str(audio_path.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(
                f"ffmpeg audio analysis failed: {stderr.decode(errors='replace')[-1000:]}"
            )
        return stderr.decode(errors="replace")

    async def normalize_voiceover(
        self,
        *,
        input_path: Path,
        output_path: Path,
    ) -> AudioNormalizationReport:
        input_duration = await self.probe_duration(input_path)
        process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-y",
            "-i",
            input_path.name,
            "-af",
            (
                "silenceremove=start_periods=1:start_duration=0.15:start_threshold=-50dB,"
                "areverse,silenceremove=start_periods=1:start_duration=0.30:"
                "start_threshold=-50dB,areverse,loudnorm=I=-16:TP=-1.5:LRA=7"
            ),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "160k",
            output_path.name,
            cwd=str(output_path.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(
                f"ffmpeg voice normalization failed: {stderr.decode(errors='replace')[-1000:]}"
            )
        output_duration = await self.probe_duration(output_path)
        analysis_log = await self._analyze_audio(output_path)
        silent_ratio, loudness, peak = parse_audio_quality_log(
            analysis_log,
            duration_seconds=output_duration,
        )
        return AudioNormalizationReport(
            input_duration_seconds=round(input_duration, 3),
            output_duration_seconds=round(output_duration, 3),
            trimmed_seconds=round(max(input_duration - output_duration, 0.0), 3),
            integrated_loudness_lufs=loudness,
            true_peak_dbfs=peak,
            silent_ratio=silent_ratio,
        )

    async def analyze_render(self, video_path: Path) -> RenderQualityAnalysis:
        probe = await self.probe_render(video_path)
        duration = probe.duration_seconds
        video_process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-hide_banner",
            "-nostats",
            "-i",
            video_path.name,
            "-an",
            "-vf",
            (
                "blackdetect=d=0.10:pix_th=0.10,freezedetect=n=-50dB:d=0.8,"
                "select='gt(scene,0.28)',showinfo"
            ),
            "-f",
            "null",
            "-",
            cwd=str(video_path.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        audio_process = (
            await asyncio.create_subprocess_exec(
                self._ffmpeg_path,
                "-hide_banner",
                "-nostats",
                "-i",
                video_path.name,
                "-vn",
                "-af",
                "silencedetect=n=-45dB:d=0.35,ebur128=peak=true",
                "-f",
                "null",
                "-",
                cwd=str(video_path.parent),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            if probe.has_audio
            else None
        )
        if audio_process is None:
            _, video_stderr = await video_process.communicate()
            audio_stderr = b""
        else:
            (_, video_stderr), (_, audio_stderr) = await asyncio.gather(
                video_process.communicate(),
                audio_process.communicate(),
            )
        if video_process.returncode != 0:
            raise RenderError(
                "ffmpeg video quality analysis failed: "
                + video_stderr.decode(errors="replace")[-1000:]
            )
        if audio_process is not None and audio_process.returncode != 0:
            raise RenderError(
                "ffmpeg render audio analysis failed: "
                + audio_stderr.decode(errors="replace")[-1000:]
            )
        analysis = parse_render_quality_logs(
            video_stderr.decode(errors="replace"),
            audio_stderr.decode(errors="replace"),
            duration_seconds=duration,
        )
        if probe.has_audio:
            return analysis
        return RenderQualityAnalysis(
            black_frame_ratio=analysis.black_frame_ratio,
            silent_ratio=1.0,
            freeze_ratio=analysis.freeze_ratio,
            detected_scene_changes=analysis.detected_scene_changes,
            integrated_loudness_lufs=-99.0,
            true_peak_dbfs=0.0,
        )

    async def render_scenes(
        self,
        *,
        scene_paths: tuple[Path, ...],
        scene_plans: tuple[ScenePlan, ...],
        scene_durations: tuple[float, ...],
        audio_path: Path,
        subtitle_path: Path,
        output_path: Path,
        width: int,
        height: int,
        source_duration: float,
        target_duration: float,
    ) -> None:
        if not (len(scene_paths) == len(scene_plans) == len(scene_durations)):
            raise RenderError("scene inputs, plans and durations must have the same length")
        if len(scene_paths) < 2:
            raise RenderError("multiscene rendering requires at least two scenes")

        command = [self._ffmpeg_path, "-y"]
        for scene_path, duration in zip(scene_paths, scene_durations, strict=True):
            command.extend(["-loop", "1", "-t", f"{duration:.3f}", "-i", scene_path.name])
        audio_index = len(scene_paths)
        command.extend(["-i", audio_path.name])
        command.extend(
            [
                "-f",
                "lavfi",
                "-t",
                f"{target_duration:.3f}",
                "-i",
                (
                    "aevalsrc=(0.012*sin(2*PI*65.41*t)"
                    "+0.010*sin(2*PI*130.81*t)*(0.72+0.28*sin(2*PI*0.125*t))"
                    "+0.008*sin(2*PI*164.81*t)*(0.70+0.30*sin(2*PI*0.1875*t))"
                    "+0.007*sin(2*PI*196*t)*(0.68+0.32*sin(2*PI*0.25*t))"
                    "+0.004*sin(2*PI*261.63*t)*(0.55+0.45*sin(2*PI*0.5*t))"
                    "+0.0035*sin(2*PI*523.25*t)*pow(max(0\\,sin(2*PI*2*t))\\,10)):s=48000"
                ),
            ]
        )
        bed_index = audio_index + 1

        filters: list[str] = []
        for index, (plan, duration) in enumerate(zip(scene_plans, scene_durations, strict=True)):
            motion = _motion_filter(plan.motion, width, height)
            scene_text = _escape_drawtext(_scene_headline(plan.on_screen_text))
            filters.append(
                f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},{motion},trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
                "eq=saturation=1.06:contrast=1.03,noise=alls=2:allf=t+u,"
                f"drawbox=x=54:y=70:w=10:h=42:color={plan.accent_color}@1:t=fill,"
                "drawtext=font='Montserrat SemiBold':"
                "text='SINAL FUTURO':fontcolor=white:fontsize=25:x=82:y=76,"
                "drawtext=font='Montserrat SemiBold':"
                f"text='{scene_text}':fontcolor=white:fontsize=39:line_spacing=10:x=64:y=178:"
                f"box=1:boxcolor={THEME.background}@0.68:boxborderw=16[v{index}]"
            )
        filters.append(
            "".join(f"[v{index}]" for index in range(len(scene_paths)))
            + f"concat=n={len(scene_paths)}:v=1:a=0[sequence]"
        )
        subtitle_style = caption_force_style(
            video_width=width,
            video_height=height,
            horizontal_safe_px=THEME.right_safe_px,
            bottom_safe_px=THEME.bottom_safe_px,
        )
        subtitle_filter = f"subtitles={subtitle_path.name}:force_style='{subtitle_style}'"
        filters.append(f"[sequence]{subtitle_filter}[vout]")
        tempo = source_duration / target_duration
        filters.append(
            f"[{audio_index}:a]atempo={tempo:.6f},highpass=f=75,"
            "equalizer=f=2600:t=q:w=1.2:g=2.5,"
            "acompressor=threshold=0.10:ratio=3:attack=8:release=80:makeup=1.5[voice_pre]"
        )
        filters.append("[voice_pre]asplit=2[voice_mix][voice_sidechain]")
        filters.append(
            f"[{bed_index}:a]lowpass=f=2200,highpass=f=45,volume=0.22,"
            f"afade=t=in:st=0:d=1.2,afade=t=out:st={max(target_duration - 1.8, 0):.3f}:d=1.8[bed]"
        )
        filters.append(
            "[bed][voice_sidechain]sidechaincompress="
            "threshold=0.035:ratio=10:attack=12:release=250[ducked_bed]"
        )
        filters.append(
            "[voice_mix][ducked_bed]amix=inputs=2:duration=first:normalize=0,"
            "loudnorm=I=-16:TP=-1.5:LRA=7[aout]"
        )

        command.extend(
            [
                "-filter_complex",
                ";".join(filters),
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-t",
                f"{target_duration:.3f}",
                "-r",
                "30",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "21",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-movflags",
                "+faststart",
                output_path.name,
            ]
        )
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(output_path.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(
                f"ffmpeg multiscene render failed: {stderr.decode(errors='replace')[-1600:]}"
            )

    async def extract_thumbnail(
        self,
        *,
        video_path: Path,
        output_path: Path,
        timestamp_seconds: float = 1.0,
    ) -> None:
        process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-y",
            "-ss",
            f"{timestamp_seconds:.3f}",
            "-i",
            video_path.name,
            "-frames:v",
            "1",
            "-compression_level",
            "5",
            output_path.name,
            cwd=str(output_path.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            raise RenderError(
                f"thumbnail extraction failed: {stderr.decode(errors='replace')[-800:]}"
            )
