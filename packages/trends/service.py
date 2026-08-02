import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime

from packages.contracts.messages import MessageEnvelope, TrendScanRequested
from packages.domain.enums import TrendCandidateStatus
from packages.trends.collectors import TrendCollector
from packages.trends.deduplication import assign_cluster_keys
from packages.trends.normalization import normalize_signal
from packages.trends.policy import evaluate_policy, select_editorial_queue
from packages.trends.repository import PersistenceResult, TrendRepository
from packages.trends.schemas import EvaluatedTrend, RawTrendSignal
from packages.trends.scoring import TrendScoringWeights, score_signal


class TrendScanService:
    def __init__(
        self,
        collectors: list[TrendCollector],
        repository: TrendRepository,
        logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
        *,
        minimum_score: float,
        maximum_risk_score: float,
        maximum_age_hours: int,
        maximum_topics: int,
        scoring_weights: TrendScoringWeights | None = None,
    ) -> None:
        self._collectors = collectors
        self._repository = repository
        self._logger = logger
        self._minimum_score = minimum_score
        self._maximum_risk_score = maximum_risk_score
        self._maximum_age_hours = maximum_age_hours
        self._maximum_topics = maximum_topics
        self._scoring_weights = scoring_weights

    async def _collect(
        self,
        categories: list[str],
        limit: int,
    ) -> list[RawTrendSignal]:
        outcomes = await asyncio.gather(
            *(collector.collect(categories, limit) for collector in self._collectors),
            return_exceptions=True,
        )
        signals: list[RawTrendSignal] = []
        for collector, outcome in zip(self._collectors, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                self._logger.error(
                    "trend_collector_failed",
                    extra={"collector": collector.name, "error_type": type(outcome).__name__},
                )
                continue
            signals.extend(outcome)
        return signals

    async def scan(
        self,
        command: MessageEnvelope[TrendScanRequested],
    ) -> PersistenceResult:
        raw_signals = await self._collect(command.payload.categories, command.payload.limit)
        normalized_by_key = {
            signal.stable_key: signal for signal in map(normalize_signal, raw_signals)
        }
        normalized = list(normalized_by_key.values())
        cluster_keys = assign_cluster_keys(normalized)
        cluster_sizes = Counter(cluster_keys.values())
        previous = await self._repository.previous_observations(list(normalized_by_key))
        now = datetime.now(UTC)
        evaluated: list[EvaluatedTrend] = []
        for signal in normalized:
            observation = previous.get(signal.stable_key)
            elapsed_hours = None
            if observation is not None:
                elapsed_hours = max(
                    (signal.captured_at - observation.captured_at).total_seconds() / 3600,
                    0.0,
                )
            score = score_signal(
                signal,
                previous_metrics=observation.metrics if observation else None,
                elapsed_hours=elapsed_hours,
                cluster_size=cluster_sizes[cluster_keys[signal.stable_key]],
                now=now,
                weights=self._scoring_weights,
            )
            evaluated.append(
                evaluate_policy(
                    signal,
                    score,
                    cluster_keys[signal.stable_key],
                    minimum_score=self._minimum_score,
                    maximum_risk_score=self._maximum_risk_score,
                    maximum_age_hours=self._maximum_age_hours,
                    now=now,
                )
            )

        selected = select_editorial_queue(evaluated, self._maximum_topics)
        selected_keys = {item.signal.stable_key for item in selected}
        final_results = [
            item.model_copy(update={"status": TrendCandidateStatus.APPROVED})
            if item.signal.stable_key in selected_keys
            else item
            for item in evaluated
        ]
        result = await self._repository.persist_scan(
            final_results,
            command,
            self._maximum_age_hours,
        )
        self._logger.info(
            "trend_scan_completed",
            extra={
                "message_id": str(command.message_id),
                "collected": len(raw_signals),
                "normalized": len(normalized),
                "approved": result.approved,
            },
        )
        return result
