from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlparse

from packages.contracts.messages import MessageEnvelope, ResearchTopicRequested
from packages.research.provider import ResearchProvider
from packages.research.repository import ResearchPersistenceResult, ResearchRepository
from packages.research.schemas import ProviderUsage, ResearchArtifact

ONE_MILLION = Decimal(1_000_000)


class ResearchQualityError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ResearchPricing:
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    web_search_usd_per_call: Decimal
    usd_to_brl: Decimal

    def calculate(self, usage: ProviderUsage) -> tuple[Decimal, Decimal]:
        cost_usd = (
            Decimal(usage.input_tokens) * self.input_usd_per_million / ONE_MILLION
            + Decimal(usage.output_tokens) * self.output_usd_per_million / ONE_MILLION
            + Decimal(usage.web_search_calls) * self.web_search_usd_per_call
        )
        return cost_usd.quantize(Decimal("0.000001")), (cost_usd * self.usd_to_brl).quantize(
            Decimal("0.0001")
        )


class ResearchService:
    def __init__(
        self,
        provider: ResearchProvider,
        repository: ResearchRepository,
        logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
        *,
        pricing: ResearchPricing,
        minimum_quality_score: float,
        minimum_confidence_score: float,
    ) -> None:
        self._provider = provider
        self._repository = repository
        self._logger = logger
        self._pricing = pricing
        self._minimum_quality_score = minimum_quality_score
        self._minimum_confidence_score = minimum_confidence_score

    def _validate_artifact(
        self,
        artifact: ResearchArtifact,
        minimum_sources: int,
    ) -> None:
        domains = {urlparse(source.url).netloc.casefold() for source in artifact.sources}
        if len(artifact.sources) < minimum_sources or len(domains) < minimum_sources:
            raise ResearchQualityError("research did not meet the minimum independent sources")
        if artifact.contradictions_found:
            raise ResearchQualityError("research found material contradictions")
        if not artifact.editorial_gate.approved:
            raise ResearchQualityError("provider editorial gate rejected the artifact")
        if artifact.quality_score < self._minimum_quality_score:
            raise ResearchQualityError("research quality score is below the configured minimum")
        if artifact.editorial_gate.confidence_score < self._minimum_confidence_score:
            raise ResearchQualityError("factual confidence is below the configured minimum")
        if any(
            claim.confidence_score < self._minimum_confidence_score
            for claim in artifact.factual_claims
        ):
            raise ResearchQualityError("one or more factual claims have insufficient confidence")
        if any(source.valid_until <= datetime.now(UTC) for source in artifact.sources):
            raise ResearchQualityError("research contains an expired source validity window")

    async def research(
        self,
        command: MessageEnvelope[ResearchTopicRequested],
    ) -> ResearchPersistenceResult:
        topic = await self._repository.acquire(command)
        if topic is None:
            return ResearchPersistenceResult(script_id=None, duplicate_message=True)
        try:
            provider_result = await self._provider.research(
                topic,
                minimum_sources=command.payload.minimum_sources,
                preferred_sources=command.payload.preferred_sources,
                idempotency_key=command.idempotency_key,
            )
            self._validate_artifact(provider_result.artifact, command.payload.minimum_sources)
            cost_usd, cost_brl = self._pricing.calculate(provider_result.usage)
            persistence = await self._repository.persist(
                command,
                provider_result,
                cost_brl=cost_brl,
                cost_usd=cost_usd,
            )
        except Exception:
            await self._repository.release(command)
            raise
        self._logger.info(
            "research_completed",
            extra={
                "message_id": str(command.message_id),
                "topic_id": str(command.payload.topic_id),
                "source_count": len(persistence.source_ids),
                "model": provider_result.usage.model,
                "input_tokens": provider_result.usage.input_tokens,
                "output_tokens": provider_result.usage.output_tokens,
                "web_search_calls": provider_result.usage.web_search_calls,
                "cost_brl": str(cost_brl),
            },
        )
        return persistence
