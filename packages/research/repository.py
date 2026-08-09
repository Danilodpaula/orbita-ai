from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.contracts.messages import (
    MessageEnvelope,
    MessageType,
    ResearchCompleted,
    ResearchTopicRequested,
    ScriptReady,
)
from packages.database.models import (
    OutboxMessage,
    ProcessedMessage,
    Script,
    Source,
    Topic,
    UsageRecord,
)
from packages.domain.enums import ScriptStatus, TopicStatus
from packages.research.editorial import EditorialAuditReport
from packages.research.schemas import ProviderCharge, ProviderResult, TopicContext

CONSUMER_NAME = "research-agent"
LEASE_DURATION = timedelta(minutes=5)


class ResearchInProgressError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ResearchPersistenceResult:
    script_id: uuid.UUID | None
    source_ids: tuple[uuid.UUID, ...] = ()
    duplicate_message: bool = False


def _provider_calls(
    result: ProviderResult,
    charges: tuple[ProviderCharge, ...],
) -> list[dict[str, object]]:
    costs = {charge.usage.response_id: charge for charge in charges}
    return [
        {
            "operation": usage.operation,
            "prompt_version": usage.prompt_version,
            "model": usage.model,
            "response_id": usage.response_id,
            "request_id": usage.request_id,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "web_search_calls": usage.web_search_calls,
            "cost_usd": str(costs[usage.response_id].cost_usd),
            "cost_brl": str(costs[usage.response_id].cost_brl),
        }
        for usage in result.usages
    ]


def _usage_record(topic_id: uuid.UUID, charge: ProviderCharge) -> UsageRecord:
    usage = charge.usage
    return UsageRecord(
        id=uuid.uuid4(),
        topic_id=topic_id,
        provider="openai",
        operation=usage.operation,
        quantity=Decimal(usage.total_tokens),
        unit="tokens",
        cost_brl=charge.cost_brl,
        occurred_at=datetime.now(UTC),
        extra_data={
            "prompt_version": usage.prompt_version,
            "model": usage.model,
            "response_id": usage.response_id,
            "request_id": usage.request_id,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "web_search_calls": usage.web_search_calls,
            "cost_usd": str(charge.cost_usd),
        },
    )


def _research_dossier(result: ProviderResult) -> dict[str, object]:
    artifact = result.artifact
    return {
        "summary": artifact.summary,
        "sources": [source.model_dump(mode="json") for source in artifact.sources],
        "contradictions_found": artifact.contradictions_found,
        "contradiction_notes": artifact.contradiction_notes,
        "factual_claims": [claim.model_dump(mode="json") for claim in artifact.factual_claims],
        "hooks": [hook.model_dump(mode="json") for hook in artifact.hooks],
    }


class ResearchRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def acquire(
        self,
        command: MessageEnvelope[ResearchTopicRequested],
    ) -> TopicContext | None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": CONSUMER_NAME},
            )
            if processed is not None:
                return None

            topic = await session.scalar(
                select(Topic).where(Topic.id == command.payload.topic_id).with_for_update()
            )
            if topic is None:
                raise LookupError(f"topic {command.payload.topic_id} does not exist")
            now = datetime.now(UTC)
            lease_message_id = topic.extra_data.get("research_message_id")
            lease_started_raw = topic.extra_data.get("research_started_at")
            if (
                topic.status == TopicStatus.RESEARCHING
                and lease_message_id == str(command.message_id)
                and isinstance(lease_started_raw, str)
            ):
                lease_started = datetime.fromisoformat(lease_started_raw)
                if now - lease_started < LEASE_DURATION:
                    raise ResearchInProgressError("research command already has an active lease")

            topic.status = TopicStatus.RESEARCHING
            topic.extra_data = {
                **topic.extra_data,
                "research_message_id": str(command.message_id),
                "research_started_at": now.isoformat(),
            }
            return TopicContext(
                id=topic.id,
                title=topic.title,
                description=topic.description,
                category=topic.category,
                trend_score=topic.trend_score,
                risk_score=topic.risk_score,
            )

    async def release(self, command: MessageEnvelope[ResearchTopicRequested]) -> None:
        async with self._session_factory() as session, session.begin():
            topic = await session.get(Topic, command.payload.topic_id, with_for_update=True)
            if topic is None or topic.extra_data.get("research_message_id") != str(
                command.message_id
            ):
                return
            topic.status = TopicStatus.DISCOVERED
            topic.extra_data = {
                key: value
                for key, value in topic.extra_data.items()
                if key not in {"research_message_id", "research_started_at"}
            }

    async def reject(
        self,
        command: MessageEnvelope[ResearchTopicRequested],
        report: EditorialAuditReport,
        result: ProviderResult,
        charges: tuple[ProviderCharge, ...],
    ) -> None:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": CONSUMER_NAME},
            )
            if processed is not None:
                return
            topic = await session.get(Topic, command.payload.topic_id, with_for_update=True)
            if topic is None:
                raise LookupError(f"topic {command.payload.topic_id} does not exist")
            topic.status = TopicStatus.REJECTED
            rejection_payload = report.model_dump(mode="json")
            rejection_payload.update(
                {
                    "provider_calls": _provider_calls(result, charges),
                    "hook_selection": result.artifact.hook_selection.model_dump(mode="json"),
                    "research_dossier": _research_dossier(result),
                }
            )
            topic.extra_data = {
                **{
                    key: value
                    for key, value in topic.extra_data.items()
                    if key not in {"research_message_id", "research_started_at"}
                },
                "last_research_rejection": rejection_payload,
                "last_research_rejection_at": datetime.now(UTC).isoformat(),
            }
            for charge in charges:
                session.add(_usage_record(topic.id, charge))
            topic.accumulated_cost_brl += sum((charge.cost_brl for charge in charges), Decimal(0))
            session.add(ProcessedMessage(message_id=command.message_id, consumer=CONSUMER_NAME))

    async def persist(
        self,
        command: MessageEnvelope[ResearchTopicRequested],
        result: ProviderResult,
        *,
        charges: tuple[ProviderCharge, ...],
        audit_report: EditorialAuditReport,
    ) -> ResearchPersistenceResult:
        async with self._session_factory() as session, session.begin():
            processed = await session.get(
                ProcessedMessage,
                {"message_id": command.message_id, "consumer": CONSUMER_NAME},
            )
            if processed is not None:
                return ResearchPersistenceResult(script_id=None, duplicate_message=True)

            topic = await session.scalar(
                select(Topic).where(Topic.id == command.payload.topic_id).with_for_update()
            )
            if topic is None:
                raise LookupError(f"topic {command.payload.topic_id} does not exist")

            source_ids: list[uuid.UUID] = []
            for researched_source in result.artifact.sources:
                content_hash = hashlib.sha256(researched_source.url.encode()).hexdigest()
                source = await session.scalar(
                    select(Source).where(
                        Source.topic_id == topic.id,
                        Source.content_hash == content_hash,
                    )
                )
                if source is None:
                    source = Source(
                        id=uuid.uuid4(),
                        topic_id=topic.id,
                        url=researched_source.url,
                        domain=researched_source.url.split("/", 3)[2].casefold(),
                        title=researched_source.title,
                        source_type=researched_source.source_type,
                        published_at=researched_source.published_at,
                        retrieved_at=datetime.now(UTC),
                        content_hash=content_hash,
                        is_primary=researched_source.source_type.value
                        in {"primary", "documentation"},
                        credibility_score=Decimal(str(researched_source.credibility_score)),
                        extracted_claims=[
                            {
                                "claim": claim,
                                "accessed_at": researched_source.accessed_at.isoformat(),
                                "valid_until": researched_source.valid_until.isoformat(),
                            }
                            for claim in researched_source.claims
                        ]
                        + [
                            {
                                "supporting_excerpt": excerpt,
                                "accessed_at": researched_source.accessed_at.isoformat(),
                                "valid_until": researched_source.valid_until.isoformat(),
                            }
                            for excerpt in researched_source.supporting_excerpts
                        ],
                    )
                    session.add(source)
                source_ids.append(source.id)

            current_version = await session.scalar(
                select(func.max(Script.version)).where(Script.topic_id == topic.id)
            )
            script = Script(
                id=uuid.uuid4(),
                topic_id=topic.id,
                version=(current_version or 0) + 1,
                status=ScriptStatus.VALIDATED,
                language="pt-BR",
                content=result.artifact.script,
                estimated_duration_seconds=result.artifact.estimated_duration_seconds,
                quality_score=Decimal(str(result.artifact.quality_score)),
                gate_result={
                    "summary": result.artifact.summary,
                    "source_count": len(source_ids),
                    "contradictions_found": result.artifact.contradictions_found,
                    "contradiction_notes": result.artifact.contradiction_notes,
                    "factual_claims": [
                        claim.model_dump(mode="json") for claim in result.artifact.factual_claims
                    ],
                    "hooks": [hook.model_dump(mode="json") for hook in result.artifact.hooks],
                    "selected_hook": result.artifact.selected_hook,
                    "hook_selection": result.artifact.hook_selection.model_dump(mode="json"),
                    "scenes": [scene.model_dump(mode="json") for scene in result.artifact.scenes],
                    "publication_metadata": result.artifact.publication_metadata.model_dump(
                        mode="json"
                    ),
                    "editorial_gate": result.artifact.editorial_gate.model_dump(mode="json"),
                    "deterministic_editorial_audit": audit_report.model_dump(mode="json"),
                    "research_dossier": _research_dossier(result),
                    "provider_calls": _provider_calls(result, charges),
                    "provider_response_id": result.usages[0].response_id,
                },
            )
            session.add(script)
            for charge in charges:
                session.add(_usage_record(topic.id, charge))
            topic.status = TopicStatus.SCRIPTED
            topic.accumulated_cost_brl += sum((charge.cost_brl for charge in charges), Decimal(0))
            topic.extra_data = {
                key: value
                for key, value in topic.extra_data.items()
                if key not in {"research_message_id", "research_started_at"}
            }

            research_event = MessageEnvelope[ResearchCompleted](
                message_type=MessageType.RESEARCH_COMPLETED,
                producer=CONSUMER_NAME,
                correlation_id=command.correlation_id,
                causation_id=command.message_id,
                trace_id=command.trace_id,
                idempotency_key=f"research-completed:{command.message_id}",
                payload=ResearchCompleted(
                    topic_id=topic.id,
                    source_ids=source_ids,
                    contradictions_found=result.artifact.contradictions_found,
                ),
            )
            script_event = MessageEnvelope[ScriptReady](
                message_type=MessageType.SCRIPT_READY,
                producer=CONSUMER_NAME,
                correlation_id=command.correlation_id,
                causation_id=research_event.message_id,
                trace_id=command.trace_id,
                idempotency_key=f"script-ready:{command.message_id}",
                payload=ScriptReady(
                    topic_id=topic.id,
                    script_id=script.id,
                    quality_score=result.artifact.quality_score,
                ),
            )
            for event in (research_event, script_event):
                session.add(
                    OutboxMessage(
                        id=uuid.uuid4(),
                        message_type=event.message_type.value,
                        idempotency_key=event.idempotency_key,
                        payload=event.model_dump(mode="json"),
                        correlation_id=command.correlation_id,
                    )
                )
            session.add(ProcessedMessage(message_id=command.message_id, consumer=CONSUMER_NAME))
            return ResearchPersistenceResult(
                script_id=script.id,
                source_ids=tuple(source_ids),
            )
