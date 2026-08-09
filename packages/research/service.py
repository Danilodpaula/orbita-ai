from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal

from packages.contracts.messages import MessageEnvelope, ResearchTopicRequested
from packages.research.editorial import (
    EditorialAuditReport,
    EditorialDecision,
    EditorialThresholds,
    audit_artifact,
)
from packages.research.provider import ResearchProvider
from packages.research.repository import ResearchPersistenceResult, ResearchRepository
from packages.research.schemas import (
    ProviderCharge,
    ProviderResult,
    ProviderUsage,
    ResearchArtifact,
)

ONE_MILLION = Decimal(1_000_000)


class ResearchQualityError(ValueError):
    def __init__(self, message: str, report: EditorialAuditReport | None = None) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True, slots=True)
class ResearchPricing:
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    web_search_usd_per_call: Decimal
    usd_to_brl: Decimal
    hook_selector_input_usd_per_million: Decimal | None = None
    hook_selector_output_usd_per_million: Decimal | None = None

    def calculate(self, usage: ProviderUsage) -> tuple[Decimal, Decimal]:
        input_rate = self.input_usd_per_million
        output_rate = self.output_usd_per_million
        if usage.operation == "hook_selection_script":
            if self.hook_selector_input_usd_per_million is not None:
                input_rate = self.hook_selector_input_usd_per_million
            if self.hook_selector_output_usd_per_million is not None:
                output_rate = self.hook_selector_output_usd_per_million
        cost_usd = (
            Decimal(usage.input_tokens) * input_rate / ONE_MILLION
            + Decimal(usage.output_tokens) * output_rate / ONE_MILLION
            + Decimal(usage.web_search_calls) * self.web_search_usd_per_call
        )
        return cost_usd.quantize(Decimal("0.000001")), (cost_usd * self.usd_to_brl).quantize(
            Decimal("0.0001")
        )

    def charge(self, usage: ProviderUsage) -> ProviderCharge:
        cost_usd, cost_brl = self.calculate(usage)
        return ProviderCharge(usage=usage, cost_usd=cost_usd, cost_brl=cost_brl)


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
        self._thresholds = EditorialThresholds(
            minimum_quality_score=minimum_quality_score,
            minimum_confidence_score=minimum_confidence_score,
        )

    def _validate_artifact(
        self,
        artifact: ResearchArtifact,
        minimum_sources: int,
    ) -> EditorialAuditReport:
        thresholds = self._thresholds.model_copy(update={"minimum_source_count": minimum_sources})
        report = audit_artifact(
            artifact,
            thresholds=thresholds,
        )
        if report.decision == EditorialDecision.REJECT:
            raise ResearchQualityError("; ".join(report.rejection_reasons), report)
        return report

    async def research(
        self,
        command: MessageEnvelope[ResearchTopicRequested],
    ) -> ResearchPersistenceResult:
        topic = await self._repository.acquire(command)
        if topic is None:
            return ResearchPersistenceResult(script_id=None, duplicate_message=True)
        provider_result: ProviderResult | None = None
        charges: tuple[ProviderCharge, ...] = ()
        try:
            provider_result = await self._provider.research(
                topic,
                minimum_sources=command.payload.minimum_sources,
                preferred_sources=command.payload.preferred_sources,
                reference_time=command.occurred_at,
                idempotency_key=str(command.message_id),
            )
            charges = tuple(self._pricing.charge(usage) for usage in provider_result.usages)
            audit_report = self._validate_artifact(
                provider_result.artifact,
                command.payload.minimum_sources,
            )
            persistence = await self._repository.persist(
                command,
                provider_result,
                charges=charges,
                audit_report=audit_report,
            )
        except ResearchQualityError as exc:
            if exc.report is not None and provider_result is not None:
                await self._repository.reject(command, exc.report, provider_result, charges)
            else:
                await self._repository.release(command)
            raise
        except Exception:
            await self._repository.release(command)
            raise
        total_cost_brl = sum((charge.cost_brl for charge in charges), Decimal(0))
        self._logger.info(
            "research_completed",
            extra={
                "message_id": str(command.message_id),
                "topic_id": str(command.payload.topic_id),
                "source_count": len(persistence.source_ids),
                "models": [usage.model for usage in provider_result.usages],
                "input_tokens": sum(usage.input_tokens for usage in provider_result.usages),
                "output_tokens": sum(usage.output_tokens for usage in provider_result.usages),
                "web_search_calls": sum(usage.web_search_calls for usage in provider_result.usages),
                "cost_brl": str(total_cost_brl),
            },
        )
        return persistence
