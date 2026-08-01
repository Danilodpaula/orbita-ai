from datetime import UTC, datetime

from packages.domain.enums import TrendCandidateStatus
from packages.trends.schemas import EvaluatedTrend, NormalizedTrendSignal, TrendScore

DEFAULT_BLOCKED_CATEGORIES = frozenset(
    {
        "adult content",
        "crimes and accusations",
        "deepfakes",
        "disasters",
        "elections",
        "financial advice",
        "gambling",
        "harassment",
        "health",
        "ongoing conflicts",
        "ongoing tragedies",
        "politics",
    }
)


def evaluate_policy(
    signal: NormalizedTrendSignal,
    score: TrendScore,
    cluster_key: str,
    *,
    minimum_score: float,
    maximum_risk_score: float,
    maximum_age_hours: int,
    blocked_categories: frozenset[str] = DEFAULT_BLOCKED_CATEGORIES,
    now: datetime | None = None,
) -> EvaluatedTrend:
    current_time = now or datetime.now(UTC)
    reason: str | None = None
    status = TrendCandidateStatus.CANDIDATE

    if signal.category in blocked_categories:
        status = TrendCandidateStatus.REJECTED
        reason = "blocked_category"
    elif score.risk > maximum_risk_score:
        status = TrendCandidateStatus.REJECTED
        reason = "risk_score_above_limit"
    elif signal.published_at is not None:
        published_at = signal.published_at
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=UTC)
        age_hours = (current_time - published_at).total_seconds() / 3600
        if age_hours > maximum_age_hours:
            status = TrendCandidateStatus.EXPIRED
            reason = "content_expired"

    if status == TrendCandidateStatus.CANDIDATE and score.total < minimum_score:
        status = TrendCandidateStatus.REJECTED
        reason = "trend_score_below_limit"

    return EvaluatedTrend(
        signal=signal,
        cluster_key=cluster_key,
        score=score,
        status=status,
        rejection_reason=reason,
    )


def select_editorial_queue(
    evaluated: list[EvaluatedTrend],
    maximum_topics: int = 2,
) -> list[EvaluatedTrend]:
    selected: list[EvaluatedTrend] = []
    selected_clusters: set[str] = set()
    for candidate in sorted(evaluated, key=lambda item: item.score.total, reverse=True):
        if candidate.status != TrendCandidateStatus.CANDIDATE:
            continue
        if candidate.cluster_key in selected_clusters:
            continue
        selected.append(candidate.model_copy(update={"status": TrendCandidateStatus.APPROVED}))
        selected_clusters.add(candidate.cluster_key)
        if len(selected) == maximum_topics:
            break
    return selected
