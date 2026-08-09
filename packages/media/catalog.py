from __future__ import annotations

import hashlib
import io
import random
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


def visual_originality_score(
    fingerprints: tuple[str, ...],
    recent_fingerprints: tuple[str, ...],
    *,
    full_originality_distance: int = 12,
) -> float:
    """Score both within-video diversity and distance from prior catalog assets."""

    def valid(value: str) -> bool:
        if len(value) != 16:
            return False
        try:
            int(value, 16)
        except ValueError:
            return False
        return True

    current = tuple(value for value in fingerprints if valid(value))
    recent = tuple(value for value in recent_fingerprints if valid(value))
    if not current:
        return 0.0

    def normalized(distance: int) -> float:
        return min(distance / max(full_originality_distance, 1), 1.0) * 100

    external_scores = [
        normalized(min(perceptual_distance(value, other) for other in recent)) if recent else 100.0
        for value in current
    ]
    internal_scores = [
        normalized(
            min(
                perceptual_distance(value, other)
                for other_index, other in enumerate(current)
                if other_index != index
            )
        )
        if len(current) > 1
        else 100.0
        for index, value in enumerate(current)
    ]
    external = sum(external_scores) / len(external_scores)
    internal = sum(internal_scores) / len(internal_scores)
    return round(external * 0.55 + internal * 0.45, 2)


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
    rng = random.Random(int(plan.semantic_key[:16], 16))
    gradient = Image.new("RGB", (1, height))
    gradient_pixels = gradient.load()
    assert gradient_pixels is not None
    for y in range(height):
        mix = y / max(height - 1, 1)
        warm = 0.08 + 0.12 * (1 - abs(mix - 0.42) * 2)
        gradient_pixels[0, y] = tuple(
            round(background[channel] * (1 - warm) + accent[channel] * warm) for channel in range(3)
        )
    image = gradient.resize((width, height))  # pyright: ignore[reportUnknownMemberType]
    texture = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    texture_draw = ImageDraw.Draw(texture, "RGBA")
    for _ in range(1450):
        x = rng.randrange(width)
        y = rng.randrange(height)
        length = rng.randrange(4, 24)
        alpha = rng.randrange(7, 24)
        color = (255, 249, 238, alpha) if rng.random() > 0.46 else (0, 0, 0, alpha)
        texture_draw.line((x, y, x + length, y + rng.choice((-1, 0, 1))), fill=color, width=1)
    image = Image.alpha_composite(image.convert("RGBA"), texture)
    draw = ImageDraw.Draw(image, "RGBA")

    cream = (255, 249, 238)
    coral = (255, 90, 54)
    violet = (157, 117, 255)
    cobalt = (16, 93, 255)
    semantic_text = f"{plan.on_screen_text} {plan.visual_brief} {plan.narration}".casefold()
    if any(term in semantic_text for term in ("2023", "são paulo", "nasceu")):
        draw.ellipse((610, 300, 880, 570), fill=(*coral, 220))
        skyline = (
            (90, 920),
            (90, 720),
            (180, 720),
            (180, 610),
            (250, 610),
            (250, 790),
            (340, 790),
            (340, 520),
            (430, 520),
            (430, 700),
            (520, 700),
            (520, 590),
            (630, 590),
            (630, 760),
            (720, 760),
            (720, 640),
            (820, 640),
            (820, 810),
            (940, 810),
            (940, 920),
        )
        draw.polygon(skyline, fill=(5, 36, 42, 250), outline=(*cream, 80))
        for x in range(130, 900, 95):
            draw.rectangle((x, 835 - (x % 170), x + 18, 860 - (x % 170)), fill=(*cream, 105))
    elif any(term in semantic_text for term in ("américa latina", "latino-americano", "mapa")):
        continent = (
            (470, 250),
            (610, 310),
            (670, 430),
            (625, 520),
            (690, 620),
            (620, 735),
            (590, 890),
            (520, 1060),
            (455, 930),
            (430, 760),
            (350, 650),
            (390, 520),
            (330, 410),
            (395, 330),
        )
        draw.polygon(continent, fill=(*cream, 225), outline=(*accent, 255), width=12)
        hub = (505, 665)
        draw.ellipse((hub[0] - 34, hub[1] - 34, hub[0] + 34, hub[1] + 34), fill=(*coral, 255))
        for destination in ((390, 430), (600, 460), (555, 900)):
            draw.line((*hub, *destination), fill=(*coral, 190), width=10)
            x, y = destination
            draw.ellipse((x - 18, y - 18, x + 18, y + 18), fill=(*coral, 245))
    elif any(term in semantic_text for term in ("revisão humana", "decisões sensíveis", "humana")):
        for x in (330, 690):
            draw.line((512, 1040, x, 520), fill=(*cream, 110), width=44)
            draw.ellipse((x - 80, 430, x + 80, 590), outline=(*cream, 180), width=16)
        draw.ellipse((390, 720, 634, 965), fill=(*coral, 210), outline=(*cream, 220), width=12)
        draw.arc((350, 640, 720, 1040), 205, 330, fill=(*cream, 240), width=34)
    elif any(term in semantic_text for term in ("triplicou", "avaliação anterior")):
        for index, top in enumerate((880, 660, 430)):
            x = 170 + index * 245
            color = cobalt if index < 2 else coral
            draw.rounded_rectangle(
                (x, top, x + 180, 1060),
                radius=32,
                fill=(*color, 205),
                outline=(*cream, 150),
                width=10,
            )
        draw.line((160, 930, 450, 700, 780, 410), fill=(*cream, 220), width=18)
    elif any(term in semantic_text for term in ("chatgpt", "processos jurídicos")):
        for row in range(3):
            for column in range(3):
                x, y = 165 + column * 235, 360 + row * 215
                draw.rounded_rectangle(
                    (x, y, x + 175, y + 145),
                    radius=22,
                    fill=(9, 39, 42, 235),
                    outline=(*cream, 120),
                    width=8,
                )
        draw.line((130, 1030, 310, 845, 540, 760, 790, 500), fill=(*coral, 255), width=26)
    elif any(
        term in semantic_text for term in ("ressalva", "divulgados", "confirmação", "declarado")
    ):
        for side, x, color in ((0, 140, cobalt), (1, 570, coral)):
            for index in range(3 if side == 0 else 1):
                offset = index * 35
                draw.rounded_rectangle(
                    (x + offset, 430 + offset, x + 310 + offset, 950 + offset),
                    radius=30,
                    fill=(7, 26, 24, 235),
                    outline=(*color, 170 + 25 * index),
                    width=12,
                )
        draw.line((512, 350, 512, 1040), fill=(*cream, 90), width=6)
    elif any(
        term in semantic_text for term in ("documento", "evidência", "jurídico", "próximos passos")
    ) and not any(term in semantic_text for term in ("lentas", "caras", "labirinto")):
        for index in range(5):
            offset = index * 46
            draw.rounded_rectangle(
                (155 + offset, 360 + offset, 750 + offset, 980 + offset),
                radius=34,
                fill=(9, 39, 42, 245),
                outline=(*cream, 75 + index * 28),
                width=9,
            )
        path = ((260, 750), (420, 660), (530, 790), (705, 570))
        for start, end in pairwise(path):
            draw.line((*start, *end), fill=(*coral, 255), width=24)
        for x, y in path:
            draw.ellipse((x - 26, y - 26, x + 26, y + 26), fill=(*cream, 240))
    elif any(term in semantic_text for term in ("lentas", "caras", "cheias de dados", "labirinto")):
        for inset in range(0, 320, 52):
            draw.rounded_rectangle(
                (130 + inset, 300 + inset, 894 - inset, 1070 - inset),
                radius=45,
                outline=(*coral, 210 - inset // 3),
                width=18,
            )
        draw.rectangle((470, 760, 555, 1110), fill=(7, 26, 24, 255))
        draw.ellipse((424, 350, 600, 526), outline=(*cream, 210), width=18)
        draw.line((512, 438, 512, 375), fill=(*cream, 220), width=12)
        draw.line((512, 438, 566, 470), fill=(*cream, 220), width=12)
    elif any(
        term in semantic_text for term in ("capital global", "ia vertical", "problema específico")
    ):
        destinations = ((140, 420), (180, 820), (860, 360), (900, 780))
        target = (512, 720)
        for point in destinations:
            draw.arc(
                (
                    min(point[0], target[0]),
                    min(point[1], target[1]),
                    max(point[0], target[0]),
                    max(point[1], target[1]),
                ),
                0,
                180,
                fill=(*violet, 180),
                width=14,
            )
            draw.ellipse(
                (point[0] - 26, point[1] - 26, point[0] + 26, point[1] + 26), fill=(*cream, 220)
            )
        draw.rounded_rectangle((430, 330, 594, 1050), radius=76, fill=(*accent, 220))
        draw.ellipse((462, 630, 562, 730), fill=(*cream, 230))
    elif any(term in semantic_text for term in ("futuro da ia", "trabalho é mais difícil")):
        draw.ellipse((660, 260, 910, 510), fill=(*cream, 220))
        hills = [
            ((-80, 920), (250, 610), (550, 910), (900, 560), (1130, 900)),
            ((-100, 1080), (250, 820), (590, 1080), (840, 760), (1120, 1050)),
        ]
        for index, points in enumerate(hills):
            draw.polygon(
                (*points, (width + 100, 1250), (-100, 1250)),
                fill=((*accent, 210) if index == 0 else (*violet, 190)),
            )
        draw.line((180, 1110, 420, 900, 580, 800, 760, 620), fill=(*coral, 255), width=30)
    elif any(
        term in semantic_text for term in ("capta", "rodada", "valuation", "bilhão", "capital")
    ):
        for index, radius in enumerate((285, 220, 155)):
            y = 920 - index * 185
            draw.ellipse(
                (width // 2 - radius, y - 82, width // 2 + radius, y + 82),
                fill=(*accent, 70 + index * 55),
                outline=(*cream, 120 + index * 35),
                width=12,
            )
        draw.line((512, 970, 512, 380), fill=(*coral, 255), width=30)
        draw.polygon(((512, 300), (420, 440), (604, 440)), fill=(*coral, 255))
    elif plan.template == SceneTemplate.COMPARISON:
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

    caption_shade = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shade_draw = ImageDraw.Draw(caption_shade, "RGBA")
    shade_top = round(height * 0.64)
    for y in range(shade_top, height):
        alpha = round(22 + 155 * ((y - shade_top) / (height - shade_top)))
        shade_draw.line((0, y, width, y), fill=(*background, alpha), width=1)
    image = Image.alpha_composite(image, caption_shade).filter(
        ImageFilter.GaussianBlur(radius=0.22)
    )
    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()
