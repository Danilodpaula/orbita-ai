from __future__ import annotations

import io
import textwrap
from html import escape

from PIL import Image, ImageDraw, ImageFont

from packages.media.catalog import render_fallback_visual
from packages.media.schemas import ScenePlan
from packages.media.visual_identity import THEME


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/Montserrat-SemiBold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/usr/share/fonts/truetype/montserrat/Montserrat-SemiBold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_storyboard(plans: tuple[ScenePlan, ...]) -> bytes:
    if not plans:
        raise ValueError("storyboard requires at least one scene")
    columns = 4
    card_width = 270
    card_height = 405
    gutter = 28
    header = 100
    label_height = 72
    rows = (len(plans) + columns - 1) // columns
    width = columns * card_width + (columns + 1) * gutter
    height = header + rows * (card_height + label_height + gutter) + gutter
    canvas = Image.new("RGB", (width, height), THEME.background)
    draw = ImageDraw.Draw(canvas)
    draw.text((gutter, 26), "STORYBOARD SEMÂNTICO · SINAL FUTURO", font=_font(34), fill="#FFF9EE")

    for index, plan in enumerate(plans):
        row, column = divmod(index, columns)
        x = gutter + column * (card_width + gutter)
        y = header + row * (card_height + label_height + gutter)
        with Image.open(io.BytesIO(render_fallback_visual(plan))) as source:
            card = source.convert("RGB").resize(  # pyright: ignore[reportUnknownMemberType]
                (card_width, card_height), Image.Resampling.LANCZOS
            )
        canvas.paste(card, (x, y))
        anchor = plan.factual_anchors[0] if plan.factual_anchors else plan.template.value
        label = f"CENA {plan.position:02d} · {anchor}"
        draw.multiline_text(
            (x, y + card_height + 10),
            "\n".join(textwrap.wrap(label, width=24)[:2]),
            font=_font(18),
            fill="#FFF9EE",
            spacing=3,
        )

    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    return output.getvalue()


def storyboard_html(topic_title: str, plans: tuple[ScenePlan, ...]) -> str:
    rows: list[str] = []
    for plan in plans:
        anchors = ", ".join(plan.factual_anchors) or "—"
        rows.append(
            "<tr>"
            f"<td>{plan.position}</td>"
            f"<td>{escape(plan.narration)}</td>"
            f"<td>{escape(plan.visual_brief)}</td>"
            f"<td>{escape(anchors)}</td>"
            "</tr>"
        )
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>Storyboard semântico — {escape(topic_title)}</title>
<style>
body {{ background:#071A18; color:#FFF9EE; font-family:Montserrat,Arial,sans-serif; margin:40px; }}
h1 {{ max-width:1000px; }}
table {{ border-collapse:collapse; width:100%; }}
th,td {{ border:1px solid #105DFF; padding:14px; text-align:left; vertical-align:top; }}
th {{ color:#9D75FF; }}
td:first-child {{ font-weight:700; color:#FF5A36; }}
</style>
</head>
<body>
<h1>{escape(topic_title)}</h1>
<p>Prévia local. Nenhuma geração paga foi executada.</p>
<table>
<thead><tr><th>Cena</th><th>Narração</th><th>Brief visual factual</th><th>Âncoras</th></tr></thead>
<tbody>{"".join(rows)}</tbody>
</table>
</body>
</html>"""
