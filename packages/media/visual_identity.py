from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from packages.media.schemas import MediaContext, SceneContext, ScenePlan, SceneTemplate


@dataclass(frozen=True, slots=True)
class BrandTheme:
    name: str = "sinal-futuro-v1"
    background: str = "#080B14"
    foreground: str = "#F7FAFF"
    cyan: str = "#2DE2E6"
    violet: str = "#7A5CFF"
    amber: str = "#FFB347"
    top_safe_px: int = 180
    right_safe_px: int = 120
    bottom_safe_px: int = 360
    font: str = "DejaVu Sans"


THEME = BrandTheme()

PROTECTED_TERMS = (
    "celebridade",
    "celebrity",
    "personagem protegido",
    "disney",
    "marvel",
    "pixar",
    "star wars",
    "superman",
    "batman",
    "barbie",
    "mickey",
    "logotipo",
    "logo",
    "marca d'água",
    "watermark",
)


class VisualPolicyError(ValueError):
    pass


def _redact_protected_terms(value: str) -> str:
    cleaned = value
    for term in PROTECTED_TERMS:
        cleaned = re.sub(re.escape(term), "elemento abstrato", cleaned, flags=re.IGNORECASE)
    return " ".join(cleaned.split())


def _template_for(scene: SceneContext, total: int) -> SceneTemplate:
    if scene.position == 1:
        return SceneTemplate.OPENER
    if scene.position == total:
        return SceneTemplate.CONCLUSION
    direction = scene.visual_direction.casefold()
    narration = scene.narration.casefold()
    if any(
        term in direction or term in narration for term in ("compar", "versus", "antes e depois")
    ):
        return SceneTemplate.COMPARISON
    if any(
        term in direction or term in narration
        for term in ("linha do tempo", "cronologia", "evolução")
    ):
        return SceneTemplate.TIMELINE
    if any(term in direction or term in narration for term in ("mapa", "região", "território")):
        return SceneTemplate.MAP
    if re.search(r"\b\d+(?:[.,]\d+)?%?\b", scene.narration):
        return SceneTemplate.DATA
    if any(term in direction for term in ("lista", "etapas", "pontos", "itens")):
        return SceneTemplate.LIST
    cycle = (SceneTemplate.CONTEXT, SceneTemplate.LIST, SceneTemplate.DATA, SceneTemplate.TIMELINE)
    return cycle[(scene.position - 2) % len(cycle)]


def _motion_for(template: SceneTemplate) -> str:
    return {
        SceneTemplate.OPENER: "punch_in",
        SceneTemplate.CONTEXT: "slow_zoom",
        SceneTemplate.LIST: "pan_right",
        SceneTemplate.COMPARISON: "pan_left",
        SceneTemplate.DATA: "zoom_out",
        SceneTemplate.TIMELINE: "pan_up",
        SceneTemplate.MAP: "pan_right",
        SceneTemplate.CONCLUSION: "slow_zoom",
    }[template]


def _accent_for(template: SceneTemplate) -> str:
    if template in {
        SceneTemplate.OPENER,
        SceneTemplate.DATA,
        SceneTemplate.TIMELINE,
        SceneTemplate.MAP,
    }:
        return THEME.cyan
    if template in {SceneTemplate.COMPARISON, SceneTemplate.CONCLUSION}:
        return THEME.violet
    return THEME.amber


def plan_scenes(context: MediaContext) -> tuple[ScenePlan, ...]:
    if not 8 <= len(context.scenes) <= 12:
        raise VisualPolicyError("media rendering requires between 8 and 12 planned scenes")
    plans: list[ScenePlan] = []
    total = len(context.scenes)
    for scene in context.scenes:
        template = _template_for(scene, total)
        direction = _redact_protected_terms(scene.visual_direction)
        prompt = (
            "Ilustração editorial vertical 9:16 para o Sinal Futuro, publicação brasileira de "
            "tecnologia. Estética documental contemporânea, composição cinematográfica, textura "
            "natural, iluminação realista e contraste forte. "
            f"Tema geral: {_redact_protected_terms(context.topic_title)}. "
            f"Cena {scene.position} de {total}, estrutura visual {template.value}: {direction}. "
            f"Acento cromático {_accent_for(template)} sobre fundo escuro. "
            "Reserve a faixa inferior central para legendas e as bordas superior e direita para "
            "interfaces de plataformas. Não inclua palavras, letras, números, logotipos, marcas "
            "d'água, interfaces copiadas, pessoas reais reconhecíveis, celebridades ou personagens "
            "protegidos. Não simule uma captura de tela."
        )
        prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        plans.append(
            ScenePlan(
                position=scene.position,
                template=template,
                narration=scene.narration,
                visual_direction=direction,
                evidence_urls=scene.evidence_urls,
                on_screen_text=scene.on_screen_text,
                duration_seconds=scene.duration_seconds,
                prompt=prompt,
                prompt_hash=prompt_hash,
                accent_color=_accent_for(template),
                motion=_motion_for(template),
            )
        )
    return tuple(plans)
