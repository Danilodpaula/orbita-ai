from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Protocol

from openai import AsyncOpenAI

from packages.research.schemas import (
    ProviderResult,
    ProviderUsage,
    ResearchArtifact,
    ResearchDossier,
    ScriptPackage,
    TopicContext,
)

RESEARCH_PROMPT_VERSION = "research-dossier-v4"
HOOK_SELECTION_PROMPT_VERSION = "hook-selection-script-v1"

RESEARCH_SYSTEM_INSTRUCTIONS = """Você é o agente pesquisador do Sinal Futuro, publicação
brasileira sobre tecnologia, inteligência artificial e internet. Use busca na web e entregue
somente um dossiê factual verificável em português do Brasil. Não escreva o roteiro final.

Regras:
- priorize documentação oficial, fontes primárias e veículos reconhecidos;
- use fontes independentes e inclua somente URLs efetivamente consultadas;
- registre título, tipo, publicação, acesso, validade, afirmações e trechos de suporte;
- cada trecho de suporte deve ter no máximo 25 palavras e sustentar diretamente uma afirmação;
- use validade conservadora de até 72 horas para notícias e menor para fatos em mudança rápida;
- identifique contradições materiais e não invente consenso;
- separe fatos confirmados de inferências; toda inferência deve explicar sua base nas evidências;
- marque afirmações que exigem corroboração e use dois domínios independentes quando aplicável;
- extraia em verified_values datas, números e nomes que precisam permanecer idênticos às fontes;
- extraia em verified_relations sujeito, relação e objeto que precisam estar explícitos nas fontes;
- classifique acusações, aconselhamento médico, jurídico ou financeiro e tragédias na categoria
  de risco correspondente;
- preserve números, datas, nomes e relações entre entidades exatamente como sustentados;
- gere exatamente três alternativas distintas de gancho, com no máximo 12 palavras cada;
- os ganchos devem ser compreensíveis sem contexto e não podem inventar fatos além do dossiê;
- não selecione o gancho vencedor e não escreva cenas, roteiro ou metadados de publicação.
"""

HOOK_SELECTION_SYSTEM_INSTRUCTIONS = """Você é o segundo editor independente do Sinal Futuro.
Receba um dossiê fechado, avalie exatamente seus três ganchos e produza o pacote final de roteiro.
Não use busca, conhecimento externo nem qualquer afirmação ausente das fontes fornecidas.

Regras:
- avalie os três ganchos usando exatamente os textos recebidos;
- atribua nota e justificativa individual a cada gancho;
- selecione um único vencedor e registre uma justificativa editorial explícita;
- o gancho escolhido deve abrir literalmente a primeira cena e o roteiro;
- escreva um roteiro falado de 50 a 65 segundos, com frases curtas e voz ativa;
- progrida por ruptura, consequência concreta, explicação, contraponto e conclusão memorável;
- elimine saudações, recapitulações, listas burocráticas, repetição e promessas enganosas;
- divida todo o roteiro em 14 a 18 cenas sequenciais de 2 a 6 segundos;
- a primeira cena deve durar no máximo 3 segundos;
- scenes.narration deve particionar literalmente o roteiro, sem remover ou repetir palavras;
- cada cena deve indicar um visual, texto curto e URLs copiadas literalmente do dossiê;
- descreva visuais com foco único, composição, material ou textura e paleta controlada;
- gere título, descrição, 3 a 8 hashtags únicas e disclosure transparente de uso de IA;
- reprove o gate quando houver contradição, baixa confiança ou afirmação sensível;
- preserve datas, números, nomes e relações exatamente como aparecem nas evidências.
"""


def _stage_idempotency_key(value: str, stage: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"orbita-research:{stage}:{digest}"


class ResearchProvider(Protocol):
    async def research(
        self,
        topic: TopicContext,
        *,
        minimum_sources: int,
        preferred_sources: int,
        reference_time: datetime,
        idempotency_key: str,
    ) -> ProviderResult: ...


class OpenAIResearchProvider:
    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str,
        hook_selector_model: str,
        max_output_tokens: int,
        hook_selector_max_output_tokens: int,
        max_web_search_calls: int,
    ) -> None:
        self._client = client
        self._model = model
        self._hook_selector_model = hook_selector_model
        self._max_output_tokens = max_output_tokens
        self._hook_selector_max_output_tokens = hook_selector_max_output_tokens
        self._max_web_search_calls = max_web_search_calls

    async def research(
        self,
        topic: TopicContext,
        *,
        minimum_sources: int,
        preferred_sources: int,
        reference_time: datetime,
        idempotency_key: str,
    ) -> ProviderResult:
        normalized_reference_time = reference_time.astimezone(UTC)
        prompt = (
            f"Data de referência UTC: {normalized_reference_time.isoformat()}\n"
            f"Tema: {topic.title}\n"
            f"Descrição inicial: {topic.description or 'não informada'}\n"
            f"Categoria: {topic.category}\n"
            f"Pontuação de tendência: {topic.trend_score}\n"
            f"Pontuação de risco: {topic.risk_score}\n\n"
            f"Use no mínimo {minimum_sources} fontes e tente obter {preferred_sources} fontes "
            "de domínios distintos."
        )
        dossier_response = await self._client.responses.parse(
            model=self._model,
            instructions=RESEARCH_SYSTEM_INSTRUCTIONS,
            input=prompt,
            text_format=ResearchDossier,
            text={"verbosity": "medium"},
            tools=[{"type": "web_search"}],
            reasoning={"effort": "low"},
            max_output_tokens=self._max_output_tokens,
            max_tool_calls=self._max_web_search_calls,
            prompt_cache_key=RESEARCH_PROMPT_VERSION,
            metadata={
                "topic_id": str(topic.id),
                "stage": "research_dossier",
                "idempotency_key": idempotency_key[:255],
            },
            extra_headers={"Idempotency-Key": _stage_idempotency_key(idempotency_key, "dossier")},
            store=False,
        )
        dossier = dossier_response.output_parsed
        if dossier is None:
            raise RuntimeError("OpenAI response did not contain a parsed research dossier")
        dossier_usage = dossier_response.usage
        if dossier_usage is None:
            raise RuntimeError("OpenAI dossier response did not contain usage information")
        web_search_calls = sum(
            1 for output_item in dossier_response.output if output_item.type == "web_search_call"
        )

        closed_dossier = json.dumps(
            dossier.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
        )
        script_response = await self._client.responses.parse(
            model=self._hook_selector_model,
            instructions=HOOK_SELECTION_SYSTEM_INSTRUCTIONS,
            input=(
                "Avalie e transforme somente o dossiê JSON delimitado abaixo.\n"
                f"<dossie>{closed_dossier}</dossie>"
            ),
            text_format=ScriptPackage,
            text={"verbosity": "medium"},
            reasoning={"effort": "low"},
            max_output_tokens=self._hook_selector_max_output_tokens,
            prompt_cache_key=HOOK_SELECTION_PROMPT_VERSION,
            metadata={
                "topic_id": str(topic.id),
                "stage": "hook_selection_script",
                "idempotency_key": idempotency_key[:255],
            },
            extra_headers={"Idempotency-Key": _stage_idempotency_key(idempotency_key, "script")},
            store=False,
        )
        script_package = script_response.output_parsed
        if script_package is None:
            raise RuntimeError("OpenAI response did not contain a parsed script package")
        script_usage = script_response.usage
        if script_usage is None:
            raise RuntimeError("OpenAI script response did not contain usage information")

        artifact = ResearchArtifact.model_validate(
            {
                **dossier.model_dump(mode="python"),
                **script_package.model_dump(mode="python"),
                "selected_hook": script_package.hook_selection.selected_hook,
            }
        )
        return ProviderResult(
            artifact=artifact,
            usages=(
                ProviderUsage(
                    operation="research_dossier",
                    prompt_version=RESEARCH_PROMPT_VERSION,
                    response_id=dossier_response.id,
                    request_id=dossier_response._request_id,  # pyright: ignore[reportPrivateUsage]
                    model=dossier_response.model,
                    input_tokens=dossier_usage.input_tokens,
                    output_tokens=dossier_usage.output_tokens,
                    web_search_calls=web_search_calls,
                ),
                ProviderUsage(
                    operation="hook_selection_script",
                    prompt_version=HOOK_SELECTION_PROMPT_VERSION,
                    response_id=script_response.id,
                    request_id=script_response._request_id,  # pyright: ignore[reportPrivateUsage]
                    model=script_response.model,
                    input_tokens=script_usage.input_tokens,
                    output_tokens=script_usage.output_tokens,
                    web_search_calls=0,
                ),
            ),
        )
