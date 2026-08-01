from dataclasses import dataclass
from datetime import UTC, datetime

from packages.trends.schemas import NormalizedTrendSignal, TrendMetrics, TrendScore


@dataclass(frozen=True, slots=True)
class TrendScoringWeights:
    velocity: float = 0.25
    acceleration: float = 0.15
    engagement: float = 0.15
    brazil_relevance: float = 0.15
    niche_relevance: float = 0.10
    content_gap: float = 0.10
    freshness: float = 0.10

    def __post_init__(self) -> None:
        if abs(sum(self.as_dict().values()) - 1.0) > 0.0001:
            raise ValueError("trend scoring weights must sum to 1.0")

    def as_dict(self) -> dict[str, float]:
        return {
            "velocity": self.velocity,
            "acceleration": self.acceleration,
            "engagement": self.engagement,
            "brazil_relevance": self.brazil_relevance,
            "niche_relevance": self.niche_relevance,
            "content_gap": self.content_gap,
            "freshness": self.freshness,
        }


def bounded_score(value: float, ceiling: float) -> float:
    return min(max(value / ceiling, 0.0), 1.0) * 100.0


def calculate_velocity(signal: NormalizedTrendSignal, now: datetime) -> float:
    if signal.published_at is None:
        return 0.0
    published_at = signal.published_at
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    age_hours = max((now - published_at).total_seconds() / 3600, 0.25)
    return signal.metrics.views / age_hours


def calculate_acceleration(
    current: TrendMetrics,
    previous: TrendMetrics | None,
    elapsed_hours: float | None,
) -> float:
    if previous is None or elapsed_hours is None or elapsed_hours <= 0:
        return 0.0
    return (current.views - previous.views) / elapsed_hours


def score_signal(
    signal: NormalizedTrendSignal,
    *,
    previous_metrics: TrendMetrics | None = None,
    elapsed_hours: float | None = None,
    cluster_size: int = 1,
    now: datetime | None = None,
    weights: TrendScoringWeights | None = None,
) -> TrendScore:
    current_time = now or datetime.now(UTC)
    scoring_weights = weights or TrendScoringWeights()
    velocity = calculate_velocity(signal, current_time)
    acceleration = calculate_acceleration(signal.metrics, previous_metrics, elapsed_hours)
    views = max(signal.metrics.views, 1)
    engagement_rate = (
        signal.metrics.likes + signal.metrics.comments * 2 + signal.metrics.shares * 3
    ) / views
    age_hours = 72.0
    if signal.published_at is not None:
        published_at = signal.published_at
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=UTC)
        age_hours = max((current_time - published_at).total_seconds() / 3600, 0.0)

    velocity_score = bounded_score(velocity, 10_000)
    if signal.metrics.views == 0 and signal.metrics.rank is not None:
        velocity_score = max(20.0, 100.0 - (signal.metrics.rank - 1) * 8.0)

    components = {
        "velocity": velocity_score,
        "acceleration": bounded_score(acceleration, 5_000),
        "engagement": bounded_score(engagement_rate, 0.12),
        "brazil_relevance": 100.0 if signal.country == "BR" else 20.0,
        "niche_relevance": 100.0
        if signal.category in {"technology", "tecnologia", "ia", "ai"}
        else 60.0,
        "content_gap": max(0.0, 100.0 - min(cluster_size - 1, 5) * 18.0),
        "freshness": max(0.0, 100.0 - age_hours / 72.0 * 100.0),
    }
    weighted = sum(components[name] * weight for name, weight in scoring_weights.as_dict().items())
    saturation_penalty = min(max(cluster_size - 3, 0) * 4.0, 20.0)
    risk = min(len(signal.risk_flags) * 25.0, 100.0)
    total = min(max(weighted - saturation_penalty - risk * 0.25, 0.0), 100.0)
    explanation = {
        **{name: round(value, 4) for name, value in components.items()},
        "saturation_penalty": saturation_penalty,
        "risk_penalty": risk * 0.25,
    }
    return TrendScore(
        total=round(total, 2),
        risk=round(risk, 2),
        velocity_per_hour=round(velocity, 4),
        acceleration_per_hour=round(acceleration, 4),
        explanation=explanation,
    )
