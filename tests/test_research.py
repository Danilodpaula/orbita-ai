import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from packages.contracts.messages import (
    MessageEnvelope,
    MessageType,
    ResearchTopicRequested,
)
from packages.domain.enums import SourceType, TopicStatus
from packages.research.provider import OpenAIResearchProvider
from packages.research.repository import ResearchPersistenceResult, ResearchRepository
from packages.research.schemas import (
    EditorialGate,
    FactualClaim,
    ProviderResult,
    ProviderUsage,
    PublicationMetadata,
    ResearchArtifact,
    ResearchedSource,
    ScriptHook,
    ScriptScene,
    TopicContext,
)
from packages.research.service import ResearchPricing, ResearchQualityError, ResearchService

TOPIC_ID = uuid.uuid4()


NOW = datetime.now(UTC)


def source(
    url: str,
    title: str,
    *,
    credibility_score: float = 95,
    source_type: SourceType = SourceType.DOCUMENTATION,
) -> ResearchedSource:
    return ResearchedSource(
        url=url,
        title=title,
        source_type=source_type,
        claims=["Afirmação sustentada pela fonte."],
        credibility_score=credibility_score,
        accessed_at=NOW,
        valid_until=NOW + timedelta(days=7),
    )


def scenes_for(script: str, source_urls: list[str]) -> list[ScriptScene]:
    words = script.split()
    scene_count = 14
    base_size, remainder = divmod(len(words), scene_count)
    durations = [3, *([4] * 13)]
    scenes: list[ScriptScene] = []
    offset = 0
    for index in range(scene_count):
        size = base_size + (1 if index < remainder else 0)
        narration = " ".join(words[offset : offset + size])
        offset += size
        scenes.append(
            ScriptScene(
                position=index + 1,
                narration=narration,
                visual_direction=f"Cena editorial dinâmica número {index + 1} sobre tecnologia.",
                evidence_urls=[source_urls[index % len(source_urls)]],
                on_screen_text=f"Cena {index + 1}",
                duration_seconds=durations[index],
            )
        )
    return scenes


def artifact(quality_score: float = 90) -> ResearchArtifact:
    source_urls = [
        "https://example.com/documentacao",
        "https://news.example/noticia",
    ]
    hooks = [
        ScriptHook(
            text="A tecnologia brasileira acabou de mudar de escala.",
            angle="impacto imediato",
            score=94,
        ),
        ScriptHook(
            text="O que esta novidade muda na sua vida digital?",
            angle="utilidade prática",
            score=90,
        ),
        ScriptHook(
            text="Há um detalhe ignorado nesta nova tecnologia.",
            angle="curiosidade técnica",
            score=88,
        ),
    ]
    script = (
        hooks[0].text
        + " "
        + " ".join(["Este roteiro revela um fato concreto para o Sinal Futuro."] * 15)
    )
    return ResearchArtifact(
        summary="Resumo verificável sobre a tendência tecnológica e seus efeitos no Brasil.",
        sources=[
            source(source_urls[0], "Documentação oficial"),
            source(source_urls[1], "Reportagem independente", source_type=SourceType.NEWS),
        ],
        contradictions_found=False,
        contradiction_notes=[],
        factual_claims=[
            FactualClaim(
                text="A tecnologia foi anunciada oficialmente.",
                evidence_urls=[source_urls[0]],
                confidence_score=95,
            ),
            FactualClaim(
                text="A novidade possui relevância para o Brasil.",
                evidence_urls=[source_urls[1]],
                confidence_score=90,
            ),
        ],
        hooks=hooks,
        selected_hook=hooks[0].text,
        script=script,
        scenes=scenes_for(script, source_urls),
        publication_metadata=PublicationMetadata(
            title="Nova tecnologia brasileira muda de escala",
            description=(
                "Entenda os fatos confirmados, o impacto no Brasil e a principal ressalva "
                "sobre esta tendência tecnológica."
            ),
            hashtags=["#Tecnologia", "#InteligenciaArtificial", "#SinalFuturo"],
            ai_disclosure="Conteúdo produzido com apoio de IA e revisão editorial humana.",
        ),
        estimated_duration_seconds=55,
        quality_score=quality_score,
        editorial_gate=EditorialGate(approved=True, confidence_score=92),
    )


def provider_result(quality_score: float = 90) -> ProviderResult:
    return ProviderResult(
        artifact=artifact(quality_score),
        usage=ProviderUsage(
            response_id="resp_test",
            request_id="req_test",
            model="gpt-5.6-luna",
            input_tokens=10_000,
            output_tokens=1_000,
            web_search_calls=2,
        ),
    )


def command() -> MessageEnvelope[ResearchTopicRequested]:
    return MessageEnvelope[ResearchTopicRequested](
        message_type=MessageType.RESEARCH_TOPIC_REQUESTED,
        producer="test",
        idempotency_key="research-test",
        payload=ResearchTopicRequested(topic_id=TOPIC_ID),
    )


class FakeProvider:
    def __init__(self, result: ProviderResult) -> None:
        self.result = result
        self.calls = 0

    async def research(self, *args, **kwargs) -> ProviderResult:
        self.calls += 1
        return self.result


class FakeParsedResponse:
    def __init__(self) -> None:
        self.output_parsed = artifact()
        self.usage = type("Usage", (), {"input_tokens": 100, "output_tokens": 50})()
        self.output = []
        self.id = "resp_test"
        self.model = "gpt-5.6-luna"
        self._request_id = "req_test"


class CapturingResponses:
    def __init__(self) -> None:
        self.kwargs = None

    async def parse(self, **kwargs):
        self.kwargs = kwargs
        return FakeParsedResponse()


class CapturingOpenAIClient:
    def __init__(self) -> None:
        self.responses = CapturingResponses()


class FakeRepository:
    def __init__(self) -> None:
        self.released = False
        self.persisted_costs: tuple[Decimal, Decimal] | None = None

    async def acquire(self, research_command):
        return TopicContext(
            id=research_command.payload.topic_id,
            title="Nova tecnologia brasileira",
            description="Uma descrição inicial.",
            category="technology",
            trend_score=Decimal("85"),
            risk_score=Decimal("5"),
        )

    async def release(self, research_command) -> None:
        self.released = True

    async def persist(self, research_command, result, *, cost_brl, cost_usd):
        self.persisted_costs = (cost_usd, cost_brl)
        return ResearchPersistenceResult(
            script_id=uuid.uuid4(),
            source_ids=(uuid.uuid4(), uuid.uuid4()),
        )


class FakeSession:
    def __init__(self, topic) -> None:
        self.topic = topic

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None

    def begin(self):
        return self

    async def get(self, model, key):
        return None

    async def scalar(self, statement):
        return self.topic


class FakeSessionFactory:
    def __init__(self, topic) -> None:
        self.topic = topic

    def __call__(self):
        return FakeSession(self.topic)


def pricing() -> ResearchPricing:
    return ResearchPricing(
        input_usd_per_million=Decimal("1"),
        output_usd_per_million=Decimal("6"),
        web_search_usd_per_call=Decimal("0.01"),
        usd_to_brl=Decimal("5.10"),
    )


def test_research_artifact_requires_independent_domains() -> None:
    with pytest.raises(ValidationError):
        ResearchArtifact(
            summary="Resumo verificável sobre uma tendência de tecnologia no mercado brasileiro.",
            sources=[
                source("https://example.com/a", "Fonte A"),
                source("https://example.com/b", "Fonte B"),
            ],
            contradictions_found=False,
            script=" ".join(["Roteiro factual validado."] * 30),
            estimated_duration_seconds=70,
            quality_score=90,
        )


def test_pricing_includes_tokens_and_web_search_calls() -> None:
    cost_usd, cost_brl = pricing().calculate(provider_result().usage)

    assert cost_usd == Decimal("0.036000")
    assert cost_brl == Decimal("0.1836")


@pytest.mark.asyncio
async def test_new_command_can_research_a_scripted_topic() -> None:
    topic = SimpleNamespace(
        id=TOPIC_ID,
        title="Nova tecnologia brasileira",
        description="Uma descrição inicial.",
        category="technology",
        trend_score=Decimal("85"),
        risk_score=Decimal("5"),
        status=TopicStatus.SCRIPTED,
        extra_data={},
    )
    repository = ResearchRepository(FakeSessionFactory(topic))  # type: ignore[arg-type]

    context = await repository.acquire(command())

    assert context is not None
    assert context.id == TOPIC_ID
    assert topic.status == TopicStatus.RESEARCHING


def test_fractional_model_scores_are_normalized_to_percentages() -> None:
    artifact_data = artifact().model_dump()
    artifact_data["sources"] = [
        ResearchedSource(
            url="https://example.com/documentacao",
            title="Fonte A",
            source_type=SourceType.DOCUMENTATION,
            claims=["Afirmação A"],
            credibility_score=0.95,
            accessed_at=NOW,
            valid_until=NOW + timedelta(days=7),
        ),
        ResearchedSource(
            url="https://news.example/noticia",
            title="Fonte B",
            source_type=SourceType.NEWS,
            claims=["Afirmação B"],
            credibility_score=0.8,
            accessed_at=NOW,
            valid_until=NOW + timedelta(days=7),
        ),
    ]
    artifact_data["quality_score"] = 0.92
    normalized = ResearchArtifact.model_validate(artifact_data)

    assert normalized.quality_score == 92
    assert normalized.sources[0].credibility_score == 95


@pytest.mark.asyncio
async def test_openai_provider_sends_verbosity_inside_text_configuration() -> None:
    client = CapturingOpenAIClient()
    provider = OpenAIResearchProvider(
        client,
        model="gpt-5.6-luna",
        max_output_tokens=2_000,
        max_web_search_calls=3,
    )
    topic = TopicContext(
        id=TOPIC_ID,
        title="Nova tecnologia brasileira",
        description=None,
        category="technology",
        trend_score=Decimal("85"),
        risk_score=Decimal("5"),
    )

    await provider.research(
        topic,
        minimum_sources=2,
        preferred_sources=3,
        idempotency_key="test-key",
    )

    assert client.responses.kwargs["text"] == {"verbosity": "medium"}
    assert "verbosity" not in client.responses.kwargs


@pytest.mark.asyncio
async def test_research_service_persists_valid_artifact() -> None:
    provider = FakeProvider(provider_result())
    repository = FakeRepository()
    service = ResearchService(
        provider,
        repository,
        logging.getLogger("test-research"),
        pricing=pricing(),
        minimum_quality_score=85,
        minimum_confidence_score=85,
    )

    result = await service.research(command())

    assert provider.calls == 1
    assert len(result.source_ids) == 2
    assert repository.persisted_costs == (Decimal("0.036000"), Decimal("0.1836"))
    assert repository.released is False


@pytest.mark.asyncio
async def test_research_service_rejects_failed_factual_gate() -> None:
    rejected_artifact = artifact().model_copy(
        update={
            "editorial_gate": EditorialGate(
                approved=False,
                confidence_score=60,
                rejection_reasons=["Afirmação principal sem confirmação suficiente."],
            )
        }
    )
    provider = FakeProvider(
        ProviderResult(artifact=rejected_artifact, usage=provider_result().usage)
    )
    repository = FakeRepository()
    service = ResearchService(
        provider,
        repository,
        logging.getLogger("test-research-gate"),
        pricing=pricing(),
        minimum_quality_score=85,
        minimum_confidence_score=85,
    )

    with pytest.raises(ResearchQualityError, match="editorial gate rejected"):
        await service.research(command())

    assert repository.released is True
    assert repository.persisted_costs is None


def test_research_artifact_rejects_undeclared_evidence_urls() -> None:
    artifact_data = artifact().model_dump()
    artifact_data["factual_claims"][0]["evidence_urls"] = ["https://unknown.example/fact"]

    with pytest.raises(ValidationError, match="declared source URLs"):
        ResearchArtifact.model_validate(artifact_data)


def test_research_artifact_normalizes_equivalent_evidence_urls() -> None:
    artifact_data = artifact().model_dump()
    declared = artifact_data["sources"][0]["url"]
    artifact_data["factual_claims"][0]["evidence_urls"] = [
        declared.upper().replace("/DOCUMENTACAO", "/documentacao/") + "?utm_source=chatgpt#evidence"
    ]

    normalized = ResearchArtifact.model_validate(artifact_data)

    assert normalized.factual_claims[0].evidence_urls == [declared]


def test_research_artifact_canonicalizes_script_from_scene_narration() -> None:
    artifact_data = artifact().model_dump()
    artifact_data["scenes"][1]["narration"] = artifact_data["scenes"][1]["narration"].replace(
        "fato concreto", "dado verificável"
    )

    normalized = ResearchArtifact.model_validate(artifact_data)

    assert normalized.script == " ".join(scene.narration for scene in normalized.scenes)
    assert "dado verificável" in normalized.script


def test_publication_metadata_requires_unique_valid_hashtags() -> None:
    artifact_data = artifact().model_dump()
    artifact_data["publication_metadata"]["hashtags"] = [
        "#Tecnologia",
        "#tecnologia",
        "sem prefixo",
    ]

    with pytest.raises(ValidationError, match="hashtags"):
        ResearchArtifact.model_validate(artifact_data)
