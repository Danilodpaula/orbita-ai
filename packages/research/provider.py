from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from openai import AsyncOpenAI

from packages.research.schemas import ProviderResult, ProviderUsage, ResearchArtifact, TopicContext

SYSTEM_INSTRUCTIONS = """Você é o agente editorial do Sinal Futuro, publicação brasileira sobre
tecnologia, inteligência artificial e internet. Pesquise fatos atuais usando busca na web e
entregue um pacote editorial verificável em português do Brasil.

Regras:
- use fontes independentes e priorize documentação oficial, fontes primárias e veículos confiáveis;
- inclua somente URLs efetivamente consultadas, com afirmações sustentadas por cada fonte;
- registre quando cada fonte foi acessada e uma validade conservadora para nova verificação;
- identifique contradições materiais e não invente consenso;
- não transforme especulação em fato;
- gere três ganchos diferentes, selecione o melhor e justifique o ângulo pela pontuação;
- escreva um roteiro falado de 65 a 85 segundos, com gancho, fatos, ressalva e encerramento;
- divida o roteiro integralmente em 8 a 12 cenas sequenciais de 3 a 15 segundos;
- cada cena deve indicar visual, texto curto na tela e URLs que sustentam sua narração;
- entregue metadados de publicação: título claro, descrição factual, 3 a 8 hashtags únicas e
  uma declaração transparente de que houve apoio de IA e revisão editorial;
- mapeie cada afirmação factual relevante para uma ou mais URLs consultadas;
- reprove o gate quando houver contradição material, baixa confiança ou alegação sensível;
- expresse pontuações de credibilidade e qualidade editorial na escala de 0 a 100;
- preserve números, datas e nomes próprios exatamente como sustentados pelas fontes;
- não inclua recomendações médicas, jurídicas ou financeiras.
"""


class ResearchProvider(Protocol):
    async def research(
        self,
        topic: TopicContext,
        *,
        minimum_sources: int,
        preferred_sources: int,
        idempotency_key: str,
    ) -> ProviderResult: ...


class OpenAIResearchProvider:
    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str,
        max_output_tokens: int,
        max_web_search_calls: int,
    ) -> None:
        self._client = client
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._max_web_search_calls = max_web_search_calls

    async def research(
        self,
        topic: TopicContext,
        *,
        minimum_sources: int,
        preferred_sources: int,
        idempotency_key: str,
    ) -> ProviderResult:
        prompt = (
            f"Data de referência UTC: {datetime.now(UTC).isoformat()}\n"
            f"Tema: {topic.title}\n"
            f"Descrição inicial: {topic.description or 'não informada'}\n"
            f"Categoria: {topic.category}\n"
            f"Pontuação de tendência: {topic.trend_score}\n"
            f"Pontuação de risco: {topic.risk_score}\n\n"
            f"Use no mínimo {minimum_sources} fontes e tente obter {preferred_sources} fontes "
            "de domínios distintos. Use uma validade conservadora de até 72 horas para notícias "
            "e indique prazo menor quando o fato estiver mudando rapidamente."
        )
        response = await self._client.responses.parse(
            model=self._model,
            instructions=SYSTEM_INSTRUCTIONS,
            input=prompt,
            text_format=ResearchArtifact,
            text={"verbosity": "medium"},
            tools=[{"type": "web_search"}],
            reasoning={"effort": "low"},
            max_output_tokens=self._max_output_tokens,
            max_tool_calls=self._max_web_search_calls,
            prompt_cache_key="orbita-research-v2",
            metadata={"topic_id": str(topic.id), "idempotency_key": idempotency_key[:255]},
            store=False,
        )
        artifact = response.output_parsed
        if artifact is None:
            raise RuntimeError("OpenAI response did not contain a parsed research artifact")
        usage = response.usage
        if usage is None:
            raise RuntimeError("OpenAI response did not contain usage information")
        web_search_calls = sum(
            1 for output_item in response.output if output_item.type == "web_search_call"
        )
        return ProviderResult(
            artifact=artifact,
            usage=ProviderUsage(
                response_id=response.id,
                request_id=response._request_id,  # pyright: ignore[reportPrivateUsage]
                model=response.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                web_search_calls=web_search_calls,
            ),
        )
