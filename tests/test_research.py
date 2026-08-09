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
    EntityRelation,
    FactualClaim,
    HookEvaluation,
    HookSelection,
    ProviderResult,
    ProviderUsage,
    PublicationMetadata,
    ResearchArtifact,
    ResearchDossier,
    ResearchedSource,
    ScriptHook,
    ScriptPackage,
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
        supporting_excerpts=["Afirmação sustentada pela fonte."],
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
    hook_selection = HookSelection(
        selected_hook=hooks[0].text,
        justification=(
            "O primeiro gancho combina impacto imediato, clareza e aderência direta às fontes."
        ),
        evaluations=[
            HookEvaluation(
                hook=hook.text,
                score=hook.score,
                justification=f"Avaliação editorial independente do gancho sobre {hook.angle}.",
            )
            for hook in hooks
        ],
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
        hook_selection=hook_selection,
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
        usages=(
            ProviderUsage(
                operation="research_dossier",
                prompt_version="research-dossier-v4",
                response_id="resp_research",
                request_id="req_research",
                model="gpt-5.6-luna",
                input_tokens=10_000,
                output_tokens=1_000,
                web_search_calls=2,
            ),
            ProviderUsage(
                operation="hook_selection_script",
                prompt_version="hook-selection-script-v1",
                response_id="resp_script",
                request_id="req_script",
                model="gpt-5.6-luna-mini",
                input_tokens=2_000,
                output_tokens=500,
                web_search_calls=0,
            ),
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


def dossier() -> ResearchDossier:
    value = artifact()
    return ResearchDossier(
        summary=value.summary,
        sources=value.sources,
        contradictions_found=value.contradictions_found,
        contradiction_notes=value.contradiction_notes,
        factual_claims=value.factual_claims,
        hooks=value.hooks,
    )


def script_package() -> ScriptPackage:
    value = artifact()
    return ScriptPackage(
        hook_selection=value.hook_selection,
        script=value.script,
        scenes=value.scenes,
        publication_metadata=value.publication_metadata,
        estimated_duration_seconds=value.estimated_duration_seconds,
        quality_score=value.quality_score,
        editorial_gate=value.editorial_gate,
    )


class FakeParsedResponse:
    def __init__(self, parsed, *, response_id: str, model: str, web_search: bool) -> None:
        self.output_parsed = parsed
        self.usage = type("Usage", (), {"input_tokens": 100, "output_tokens": 50})()
        self.output = [SimpleNamespace(type="web_search_call")] if web_search else []
        self.id = response_id
        self.model = model
        self._request_id = f"req_{response_id}"


class CapturingResponses:
    def __init__(self) -> None:
        self.calls = []
        self.responses = [
            FakeParsedResponse(
                dossier(),
                response_id="resp_dossier",
                model="gpt-5.6-luna",
                web_search=True,
            ),
            FakeParsedResponse(
                script_package(),
                response_id="resp_script",
                model="gpt-5.6-luna-mini",
                web_search=False,
            ),
        ]

    async def parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


class CapturingOpenAIClient:
    def __init__(self) -> None:
        self.responses = CapturingResponses()


class FakeRepository:
    def __init__(self, *, duplicate: bool = False) -> None:
        self.duplicate = duplicate
        self.released = False
        self.persisted_costs: tuple[Decimal, Decimal] | None = None
        self.persisted_charges = ()
        self.rejected_charges = ()
        self.rejection_report = None

    async def acquire(self, research_command):
        if self.duplicate:
            return None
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

    async def reject(self, research_command, report, result, charges) -> None:
        self.released = True
        self.rejection_report = report
        self.rejected_charges = charges

    async def persist(self, research_command, result, *, charges, audit_report):
        self.persisted_charges = charges
        self.persisted_costs = (
            sum((charge.cost_usd for charge in charges), Decimal(0)),
            sum((charge.cost_brl for charge in charges), Decimal(0)),
        )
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
        hook_selector_input_usd_per_million=Decimal("0.5"),
        hook_selector_output_usd_per_million=Decimal("2"),
    )


def test_research_artifact_requires_independent_domains() -> None:
    artifact_data = artifact().model_dump()
    artifact_data["sources"][1]["url"] = "https://example.com/noticia"
    artifact_data["factual_claims"][1]["evidence_urls"] = ["https://example.com/noticia"]
    for scene in artifact_data["scenes"]:
        if scene["evidence_urls"] == ["https://news.example/noticia"]:
            scene["evidence_urls"] = ["https://example.com/noticia"]

    with pytest.raises(ValidationError, match="distinct source domains"):
        ResearchArtifact.model_validate(artifact_data)


def test_pricing_includes_tokens_and_web_search_calls() -> None:
    charges = tuple(pricing().charge(usage) for usage in provider_result().usages)

    assert [charge.cost_usd for charge in charges] == [
        Decimal("0.036000"),
        Decimal("0.002000"),
    ]
    assert sum((charge.cost_brl for charge in charges), Decimal(0)) == Decimal("0.1938")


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
            supporting_excerpts=["Afirmação A"],
            credibility_score=0.95,
            accessed_at=NOW,
            valid_until=NOW + timedelta(days=7),
        ),
        ResearchedSource(
            url="https://news.example/noticia",
            title="Fonte B",
            source_type=SourceType.NEWS,
            claims=["Afirmação B"],
            supporting_excerpts=["Afirmação B"],
            credibility_score=0.8,
            accessed_at=NOW,
            valid_until=NOW + timedelta(days=7),
        ),
    ]
    artifact_data["quality_score"] = 0.92
    artifact_data["factual_claims"][0]["confidence_score"] = 0.93
    artifact_data["editorial_gate"]["confidence_score"] = 0.91
    artifact_data["hooks"][0]["score"] = 0.94
    artifact_data["hook_selection"]["evaluations"][0]["score"] = 0.94
    normalized = ResearchArtifact.model_validate(artifact_data)

    assert normalized.quality_score == 92
    assert normalized.sources[0].credibility_score == 95
    assert normalized.factual_claims[0].confidence_score == 93
    assert normalized.editorial_gate.confidence_score == 91
    assert normalized.hooks[0].score == 94
    assert normalized.hook_selection.evaluations[0].score == 94


@pytest.mark.asyncio
async def test_openai_provider_uses_two_versioned_idempotent_calls() -> None:
    client = CapturingOpenAIClient()
    provider = OpenAIResearchProvider(
        client,
        model="gpt-5.6-luna",
        hook_selector_model="gpt-5.6-luna-mini",
        max_output_tokens=2_000,
        hook_selector_max_output_tokens=3_000,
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

    result = await provider.research(
        topic,
        minimum_sources=2,
        preferred_sources=3,
        reference_time=NOW,
        idempotency_key="test-key",
    )

    dossier_call, script_call = client.responses.calls
    assert dossier_call["model"] == "gpt-5.6-luna"
    assert dossier_call["text_format"] is ResearchDossier
    assert dossier_call["text"] == {"verbosity": "medium"}
    assert dossier_call["tools"] == [{"type": "web_search"}]
    assert dossier_call["prompt_cache_key"] == "research-dossier-v4"
    assert script_call["model"] == "gpt-5.6-luna-mini"
    assert script_call["text_format"] is ScriptPackage
    assert script_call["prompt_cache_key"] == "hook-selection-script-v1"
    assert "tools" not in script_call
    assert "https://example.com/documentacao" in script_call["input"]
    assert (
        dossier_call["extra_headers"]["Idempotency-Key"]
        != script_call["extra_headers"]["Idempotency-Key"]
    )
    assert result.artifact.hook_selection.justification
    assert [usage.operation for usage in result.usages] == [
        "research_dossier",
        "hook_selection_script",
    ]

    retry_client = CapturingOpenAIClient()
    retry_provider = OpenAIResearchProvider(
        retry_client,
        model="gpt-5.6-luna",
        hook_selector_model="gpt-5.6-luna-mini",
        max_output_tokens=2_000,
        hook_selector_max_output_tokens=3_000,
        max_web_search_calls=3,
    )
    await retry_provider.research(
        topic,
        minimum_sources=2,
        preferred_sources=3,
        reference_time=NOW,
        idempotency_key="test-key",
    )
    assert [call["extra_headers"] for call in retry_client.responses.calls] == [
        call["extra_headers"] for call in client.responses.calls
    ]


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
    assert repository.persisted_costs == (Decimal("0.038000"), Decimal("0.1938"))
    assert [charge.usage.operation for charge in repository.persisted_charges] == [
        "research_dossier",
        "hook_selection_script",
    ]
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
        ProviderResult(artifact=rejected_artifact, usages=provider_result().usages)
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
    assert repository.rejection_report is not None
    assert len(repository.rejected_charges) == 2


@pytest.mark.asyncio
async def test_research_service_rejects_sensitive_claims_with_durable_report() -> None:
    sensitive_claim = (
        artifact()
        .factual_claims[0]
        .model_copy(update={"sensitive": True, "risk_category": "accusation"})
    )
    rejected_artifact = artifact().model_copy(
        update={"factual_claims": [sensitive_claim, artifact().factual_claims[1]]}
    )
    repository = FakeRepository()
    service = ResearchService(
        FakeProvider(ProviderResult(artifact=rejected_artifact, usages=provider_result().usages)),
        repository,
        logging.getLogger("test-research-sensitive-gate"),
        pricing=pricing(),
        minimum_quality_score=85,
        minimum_confidence_score=85,
    )

    with pytest.raises(ResearchQualityError, match="blocked risk category accusation"):
        await service.research(command())

    assert repository.rejection_report.decision == "reject"
    assert repository.rejection_report.thresholds.minimum_confidence_score == 85
    assert len(repository.rejected_charges) == 2


@pytest.mark.asyncio
async def test_processed_command_skips_both_provider_calls() -> None:
    provider = FakeProvider(provider_result())
    service = ResearchService(
        provider,
        FakeRepository(duplicate=True),
        logging.getLogger("test-research-duplicate"),
        pricing=pricing(),
        minimum_quality_score=85,
        minimum_confidence_score=85,
    )

    result = await service.research(command())

    assert result.duplicate_message is True
    assert provider.calls == 0


def test_research_sources_require_short_supporting_excerpts() -> None:
    source_data = source("https://example.com/source", "Fonte").model_dump()
    source_data["supporting_excerpts"] = []

    with pytest.raises(ValidationError, match="at least 1"):
        ResearchedSource.model_validate(source_data)

    source_data["supporting_excerpts"] = ["palavra " * 26]
    with pytest.raises(ValidationError, match="at most 25 words"):
        ResearchedSource.model_validate(source_data)


def test_inferences_require_an_evidence_based_explanation() -> None:
    claim_data = artifact().factual_claims[0].model_dump()
    claim_data["kind"] = "inference"

    with pytest.raises(ValidationError, match="declare their evidence-based reasoning"):
        FactualClaim.model_validate(claim_data)


@pytest.mark.asyncio
async def test_gate_rejects_entity_relations_absent_from_supporting_sources() -> None:
    unsupported_relation = EntityRelation(
        subject="Empresa A",
        predicate="comprou",
        object="Empresa B",
    )
    unsupported_claim = (
        artifact()
        .factual_claims[0]
        .model_copy(
            update={
                "text": "Empresa A comprou Empresa B segundo o anúncio.",
                "verified_relations": [unsupported_relation],
            }
        )
    )
    rejected_artifact = artifact().model_copy(
        update={"factual_claims": [unsupported_claim, artifact().factual_claims[1]]}
    )
    repository = FakeRepository()
    service = ResearchService(
        FakeProvider(ProviderResult(artifact=rejected_artifact, usages=provider_result().usages)),
        repository,
        logging.getLogger("test-research-relations-gate"),
        pricing=pricing(),
        minimum_quality_score=85,
        minimum_confidence_score=85,
    )

    with pytest.raises(ResearchQualityError, match="unsupported entity relation"):
        await service.research(command())

    assert repository.rejection_report.decision == "reject"
    assert len(repository.rejected_charges) == 2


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
