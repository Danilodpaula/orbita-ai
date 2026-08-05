from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from packages.media.schemas import MediaContext, SceneContext, ScenePlan, SceneTemplate


@dataclass(frozen=True, slots=True)
class BrandTheme:
    name: str = "sinal-futuro-v3"
    background: str = "#071A18"
    foreground: str = "#FFF9EE"
    cyan: str = "#105DFF"
    violet: str = "#9D75FF"
    amber: str = "#FF5A36"
    top_safe_px: int = 180
    right_safe_px: int = 120
    bottom_safe_px: int = 360
    font: str = "Montserrat"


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
        SceneTemplate.CONTEXT: "drift_zoom",
        SceneTemplate.LIST: "pan_right",
        SceneTemplate.COMPARISON: "pan_left",
        SceneTemplate.DATA: "zoom_out",
        SceneTemplate.TIMELINE: "pan_up",
        SceneTemplate.MAP: "pan_right",
        SceneTemplate.CONCLUSION: "drift_zoom",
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


STYLE_PROFILES = (
    (
        "halftone-editorial",
        "gravura editorial contemporânea com retícula halftone visível, grão de impressão, "
        "azul-cobalto dominante, verde profundo e pequenos acentos coral",
    ),
    (
        "textile-relief",
        "paisagem conceitual construída em bordado e fios espessos, relevo tátil, sombras "
        "naturais, verde-musgo, creme, azul-petróleo e amarelo-girassol",
    ),
    (
        "macro-material",
        "fotografia macro editorial de material orgânico ou tecido, foco seletivo, luz lateral "
        "quente, textura real e composição abstrata sofisticada",
    ),
    (
        "archival-collage",
        "colagem gráfica de gravura histórica e formas contemporâneas, impressão em duas ou três "
        "cores, detalhes pontilhados e contraste elegante",
    ),
    (
        "luminous-landscape",
        "paisagem surreal minimalista com volumes simples, horizonte amplo, grão analógico, cores "
        "ousadas porém harmônicas e um único ponto focal luminoso",
    ),
)


def _style_for(position: int, template: SceneTemplate) -> tuple[str, str]:
    offset = 1 if template in {SceneTemplate.DATA, SceneTemplate.COMPARISON} else 0
    return STYLE_PROFILES[(position - 1 + offset) % len(STYLE_PROFILES)]


def plan_scenes(context: MediaContext) -> tuple[ScenePlan, ...]:
    if not 14 <= len(context.scenes) <= 18:
        raise VisualPolicyError("media rendering requires between 14 and 18 planned scenes")
    plans: list[ScenePlan] = []
    total = len(context.scenes)
    for scene in context.scenes:
        template = _template_for(scene, total)
        direction = _redact_protected_terms(scene.visual_direction)
        style_name, style_description = _style_for(scene.position, template)
        prompt = (
            "Imagem editorial vertical 9:16 para o Sinal Futuro, publicação brasileira de "
            "tecnologia. Crie uma peça visual autoral, simples e memorável, com um ponto focal "
            "claro, profundidade em camadas e espaço negativo. "
            f"Tema geral: {_redact_protected_terms(context.topic_title)}. "
            f"Cena {scene.position} de {total}, estrutura visual {template.value}: {direction}. "
            f"Direção estética {style_name}: {style_description}. "
            f"Use {_accent_for(template)} como acento, com no máximo quatro cores principais. "
            "A imagem deve parecer produzida com uma técnica física e direção de arte humana, "
            "não uma renderização digital genérica. Reserve a faixa inferior central para "
            "legendas e as bordas superior e direita para interfaces de plataformas. Não inclua "
            "palavras, letras, números, logotipos, marcas "
            "d'água, interfaces copiadas, pessoas reais reconhecíveis, celebridades ou personagens "
            "protegidos. Evite robôs humanoides, cérebros brilhantes, hologramas, circuitos neon, "
            "interfaces flutuantes, 3D plástico, excesso de objetos, simetria perfeita e aparência "
            "de banco de imagens. Não simule uma captura de tela."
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
                style_profile=style_name,
                accent_color=_accent_for(template),
                motion=_motion_for(template),
            )
        )
    return tuple(plans)
