from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import cast

from PIL import Image, ImageDraw, ImageFilter

from packages.media.schemas import ScenePlan, SceneTemplate
from packages.media.visual_identity import THEME


@dataclass(frozen=True, slots=True)
class LocalImageInspection:
    width: int
    height: int
    perceptual_hash: str
    caption_zone_clear: bool


def inspect_image(content: bytes) -> LocalImageInspection:
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            width, height = image.size
            if width < 768 or height < 1152:
                raise ValueError("scene image resolution is below the minimum")
            if not 0.62 <= width / height <= 0.69:
                raise ValueError("scene image does not have a portrait 2:3 aspect ratio")
            gray = image.convert("L")
            sample = gray.crop((0, round(height * 0.68), width, round(height * 0.88)))
            extrema = cast(tuple[int, int], sample.getextrema())
            contrast = extrema[1] - extrema[0]
            caption_zone_clear = contrast <= 210
            small = gray.resize(  # pyright: ignore[reportUnknownMemberType]
                (9, 8), Image.Resampling.LANCZOS
            )
            bits = 0
            for row in range(8):
                for column in range(8):
                    left = cast(int, small.getpixel((column, row)))
                    right = cast(int, small.getpixel((column + 1, row)))
                    bits = (bits << 1) | int(left > right)
            return LocalImageInspection(
                width=width,
                height=height,
                perceptual_hash=f"{bits:016x}",
                caption_zone_clear=caption_zone_clear,
            )
    except OSError as exc:
        raise ValueError("scene image is not a valid decodable image") from exc


def perceptual_distance(left: str, right: str) -> int:
    if len(left) != 16 or len(right) != 16:
        return 64
    return (int(left, 16) ^ int(right, 16)).bit_count()


def exact_checksum(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def cache_expiry(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def _hex_color(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[index : index + 2], 16) for index in (0, 2, 4))  # type: ignore[return-value]


def render_fallback_visual(plan: ScenePlan, *, width: int = 1024, height: int = 1536) -> bytes:
    background = _hex_color(THEME.background)
    accent = _hex_color(plan.accent_color)
    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image, "RGBA")

    for index in range(12):
        alpha = 16 + index * 3
        inset = index * 36
        draw.rounded_rectangle(
            (inset - 180, inset - 260, width + 260, height - inset + 80),
            radius=90,
            outline=(*accent, alpha),
            width=8,
        )

    if plan.template == SceneTemplate.COMPARISON:
        draw.rectangle((80, 260, width // 2 - 20, 1120), fill=(*accent, 80))
        draw.rectangle((width // 2 + 20, 260, width - 80, 1120), fill=(122, 92, 255, 80))
    elif plan.template == SceneTemplate.TIMELINE:
        draw.line((150, 720, width - 150, 720), fill=(*accent, 220), width=12)
        for x in (200, 410, 620, 830):
            draw.ellipse((x - 26, 694, x + 26, 746), fill=(*accent, 255))
    elif plan.template == SceneTemplate.DATA:
        bars = (260, 470, 690, 900)
        for index, x in enumerate(bars):
            top = 930 - index * 150
            draw.rounded_rectangle((x - 55, top, x + 55, 1120), radius=28, fill=(*accent, 190))
    elif plan.template == SceneTemplate.MAP:
        points = ((270, 400), (540, 320), (760, 520), (620, 790), (350, 920), (780, 990))
        for start, end in pairwise(points):
            draw.line((*start, *end), fill=(*accent, 155), width=10)
        for x, y in points:
            draw.ellipse((x - 34, y - 34, x + 34, y + 34), fill=(*accent, 230))
    elif plan.template == SceneTemplate.LIST:
        for index in range(4):
            y = 330 + index * 210
            draw.ellipse((120, y, 168, y + 48), fill=(*accent, 255))
            draw.rounded_rectangle((210, y, 860, y + 48), radius=24, fill=(247, 250, 255, 75))
    else:
        draw.ellipse((150, 260, 874, 984), fill=(*accent, 75))
        draw.ellipse((280, 390, 744, 854), outline=(*accent, 230), width=18)

    image = image.filter(ImageFilter.GaussianBlur(radius=0.35))
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
