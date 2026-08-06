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

TARGET_RENDER_SCENES = 12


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
    return STYLE_PROFILES[(position - 1) % len(STYLE_PROFILES)]


def _semantic_family(scenes: tuple[SceneContext, ...]) -> str:
    text = " ".join(
        f"{scene.narration} {scene.visual_direction} {scene.on_screen_text}" for scene in scenes
    ).casefold()
    families = (
        ("verification", ("ressalva", "confirmação", "declarad", "divulgad", "métricas")),
        (
            "capital",
            ("capta", "rodada", "valuation", "avaliação", "investimento", "capital", "triplicou"),
        ),
        ("documents", ("documento", "evidência", "processos jurídicos")),
        ("human", ("revisão humana", "decisões sensíveis")),
        ("origin", ("2023", "são paulo", "nasceu")),
        ("latam", ("américa latina", "latino-americano", "unicórnio")),
        ("vertical-ai", ("ia vertical", "problema específico", "capital global")),
        ("legal-operations", ("operações jurídicas", "lentas", "caras", "cheias de dados")),
        ("future", ("futuro da ia", "trabalho é mais difícil")),
    )
    for family, terms in families:
        if any(term in text for term in terms):
            return family
    return "context"


def _group_similarity(left: tuple[SceneContext, ...], right: tuple[SceneContext, ...]) -> float:
    if _semantic_family(left) == _semantic_family(right):
        return 100.0
    left_words = set(re.findall(r"\b[\wÀ-ÿ]{5,}\b", " ".join(s.narration for s in left).casefold()))
    right_words = set(
        re.findall(r"\b[\wÀ-ÿ]{5,}\b", " ".join(s.narration for s in right).casefold())
    )
    return len(left_words & right_words) / max(len(left_words | right_words), 1)


def _compact_scenes(
    scenes: tuple[SceneContext, ...],
    *,
    target: int = TARGET_RENDER_SCENES,
) -> tuple[SceneContext, ...]:
    if len(scenes) <= target:
        return tuple(
            SceneContext(
                position=index,
                narration=scene.narration,
                visual_direction=scene.visual_direction,
                evidence_urls=scene.evidence_urls,
                on_screen_text=scene.on_screen_text,
                duration_seconds=scene.duration_seconds,
            )
            for index, scene in enumerate(scenes, start=1)
        )

    grouped: list[tuple[SceneContext, ...]] = [(scene,) for scene in scenes]
    while len(grouped) > target:
        candidates = range(1, len(grouped) - 2)
        merge_index = max(
            candidates,
            key=lambda index: (
                _group_similarity(grouped[index], grouped[index + 1]),
                -sum(scene.duration_seconds for scene in grouped[index] + grouped[index + 1]),
                index,
            ),
        )
        grouped[merge_index] = grouped[merge_index] + grouped[merge_index + 1]
        del grouped[merge_index + 1]

    compacted: list[SceneContext] = []
    for position, group in enumerate(grouped, start=1):
        directions = tuple(dict.fromkeys(scene.visual_direction.strip() for scene in group))
        evidence_urls = tuple(dict.fromkeys(url for scene in group for url in scene.evidence_urls))
        on_screen_candidates = [
            scene.on_screen_text.strip() for scene in group if scene.on_screen_text
        ]
        compacted.append(
            SceneContext(
                position=position,
                narration=" ".join(scene.narration.strip() for scene in group),
                visual_direction="; ".join(direction for direction in directions if direction),
                evidence_urls=evidence_urls,
                on_screen_text=max(on_screen_candidates, key=len, default=""),
                duration_seconds=sum(scene.duration_seconds for scene in group),
            )
        )
    return tuple(compacted)


def _factual_anchors(
    topic_title: str,
    narration: str,
    on_screen_text: str,
) -> tuple[str, ...]:
    anchors: list[str] = []
    if on_screen_text.strip():
        anchors.append(on_screen_text.strip())
    anchors.extend(
        match.group(0).strip()
        for match in re.finditer(
            r"(?:US\$|R\$)\s*\d+(?:[.,]\d+)?(?:\s+(?:milh(?:ão|ões)|bilh(?:ão|ões)))?"
            r"|\b\d+(?:[.,]\d+)?%",
            narration,
            flags=re.IGNORECASE,
        )
    )
    subject_match = re.match(r"\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ][\wÀ-ÿ.-]{1,40})", topic_title)
    if subject_match:
        anchors.append(subject_match.group(1))
    return tuple(dict.fromkeys(anchor for anchor in anchors if anchor))[:4]


def _visual_brief(scene: SceneContext, topic_title: str, anchors: tuple[str, ...]) -> str:
    combined = f"{scene.narration} {scene.visual_direction}".casefold()
    if any(term in combined for term in ("documento", "evidência", "próximos passos")):
        subject = (
            "camadas de documentos jurídicos físicos sendo conectadas por um único fio coral, "
            "com evidências convergindo para uma decisão clara"
        )
    elif any(term in combined for term in ("revisão humana", "decisões sensíveis", "humana")):
        subject = (
            "uma mão humana real, anônima, interrompendo um fluxo automatizado antes de duas "
            "rotas de decisão, com luz lateral quente"
        )
    elif any(term in combined for term in ("2023", "são paulo", "nasceu")):
        subject = (
            "horizonte reconhecível de São Paulo em gravura editorial, com uma única forma "
            "emergindo em primeiro plano para representar o início da empresa"
        )
    elif any(term in combined for term in ("américa latina", "latino-americano", "região")):
        subject = (
            "silhueta cartográfica reconhecível da América Latina com um único polo brasileiro "
            "irradiando para a região"
        )
    elif any(term in combined for term in ("capital global", "ia vertical", "problema específico")):
        subject = (
            "múltiplos fluxos globais convergindo para uma ferramenta vertical estreita e "
            "especializada, em vez de uma plataforma genérica"
        )
    elif any(term in combined for term in ("operações jurídicas", "lentas", "caras", "dados")):
        subject = (
            "um labirinto compacto de arquivos jurídicos, relógio e camadas de dados atravessado "
            "por uma passagem estreita"
        )
    elif any(term in combined for term in ("ressalva", "divulgados", "confirmação", "declarado")):
        subject = (
            "duas pilhas editoriais separadas: uma sustentada por várias fontes independentes e "
            "outra por uma única declaração, sem palavras dentro da arte"
        )
    elif any(term in combined for term in ("futuro da ia", "trabalho é mais difícil")):
        subject = (
            "paisagem brasileira tátil ao amanhecer, com um caminho preciso atravessando o relevo "
            "mais difícil até um horizonte luminoso"
        )
    elif any(term in combined for term in ("capta", "rodada", "investimento", "valuation")):
        subject = (
            "fluxo concreto de capital chegando a uma empresa brasileira de tecnologia jurídica, "
            "com círculos de escala crescente e um único ponto de chegada"
        )
    elif any(term in combined for term in ("crescimento", "expansão", "escala")):
        subject = (
            "progressão visual concreta de uma operação pequena para uma rede de grande escala"
        )
    else:
        subject = _redact_protected_terms(scene.visual_direction) or topic_title
    anchor_text = ", ".join(anchors) or topic_title
    return (
        f"Mostre {subject}. O vínculo factual obrigatório é: {anchor_text}. "
        "A cena deve ser compreensível sem depender da legenda."
    )


def plan_scenes(context: MediaContext) -> tuple[ScenePlan, ...]:
    if not 14 <= len(context.scenes) <= 18:
        raise VisualPolicyError("media rendering requires between 14 and 18 planned scenes")
    plans: list[ScenePlan] = []
    scenes = _compact_scenes(context.scenes)
    total = len(scenes)
    for scene in scenes:
        template = _template_for(scene, total)
        direction = _redact_protected_terms(scene.visual_direction)
        style_name, style_description = _style_for(scene.position, template)
        factual_anchors = _factual_anchors(
            context.topic_title,
            scene.narration,
            scene.on_screen_text,
        )
        visual_brief = _visual_brief(scene, context.topic_title, factual_anchors)
        semantic_key = hashlib.sha256(
            "|".join(
                (
                    context.topic_title.casefold(),
                    scene.narration.casefold(),
                    visual_brief.casefold(),
                    *[anchor.casefold() for anchor in factual_anchors],
                )
            ).encode("utf-8")
        ).hexdigest()
        prompt = (
            "Imagem editorial vertical 9:16 para o Sinal Futuro, publicação brasileira de "
            "tecnologia. Crie uma peça visual autoral, simples e memorável, com um ponto focal "
            "claro, profundidade em camadas e espaço negativo. "
            f"Tema geral: {_redact_protected_terms(context.topic_title)}. "
            f"Cena {scene.position} de {total}, estrutura visual {template.value}: {direction}. "
            f"Trecho narrado nesta cena: {_redact_protected_terms(scene.narration)}. "
            f"Brief visual factual: {visual_brief} "
            "A correspondência com o trecho narrado é mais importante que ornamentação estética. "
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
                visual_brief=visual_brief,
                factual_anchors=factual_anchors,
                semantic_key=semantic_key,
                prompt=prompt,
                prompt_hash=prompt_hash,
                style_profile=style_name,
                accent_color=_accent_for(template),
                motion=_motion_for(template),
            )
        )
    return tuple(plans)
