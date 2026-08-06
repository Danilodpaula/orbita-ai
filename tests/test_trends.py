from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.orm import configure_mappers

from packages.database import models as database_models
from packages.database.base import Base
from packages.domain.enums import TrendCandidateStatus, TrendSourceKind
from packages.trends.collectors.base import CachedCollector
from packages.trends.collectors.rss import RssCollector
from packages.trends.deduplication import assign_cluster_keys, title_similarity
from packages.trends.normalization import canonicalize_url, normalize_signal, normalize_text
from packages.trends.policy import evaluate_policy, select_editorial_queue
from packages.trends.schemas import RawTrendSignal, TrendMetrics
from packages.trends.scoring import TrendScoringWeights, score_signal

NOW = datetime(2026, 8, 1, 12, tzinfo=UTC)


def test_trend_database_mappings_are_configured() -> None:
    configure_mappers()

    assert database_models.TrendCandidate.__tablename__ in Base.metadata.tables
    assert database_models.TrendSnapshot.__tablename__ in Base.metadata.tables
    assert "idempotency_key" in Base.metadata.tables["outbox_messages"].columns


def raw_signal(
    title: str,
    *,
    category: str = "tecnologia",
    url: str = "https://example.com/noticia?utm_source=test&id=1",
    views: int = 100_000,
    risk_flags: tuple[str, ...] = (),
) -> RawTrendSignal:
    return RawTrendSignal(
        source_kind=TrendSourceKind.RSS,
        external_id=title,
        title=title,
        url=url,
        category=category,
        captured_at=NOW,
        published_at=NOW - timedelta(hours=2),
        metrics=TrendMetrics(
            views=views,
            likes=8_000,
            comments=1_000,
            shares=500,
        ),
        risk_flags=risk_flags,
    )


def test_normalization_is_stable_and_removes_tracking_parameters() -> None:
    normalized = normalize_signal(raw_signal("IA: avanço no Brasil!"))

    assert normalized.normalized_title == "ia avanco no brasil"
    assert normalized.canonical_url == "https://example.com/noticia?id=1"
    assert len(normalized.stable_key) == 64
    assert canonicalize_url("HTTPS://EXAMPLE.COM/a/?gclid=x&b=2") == "https://example.com/a?b=2"
    assert normalize_text("Inteligência Artificial") == "inteligencia artificial"


def test_similar_titles_share_a_cluster() -> None:
    left = normalize_signal(raw_signal("OpenAI lança novo modelo GPT no Brasil"))
    right = normalize_signal(
        raw_signal(
            "OpenAI lança modelo GPT novo no Brasil",
            url="https://another.example/gpt",
        )
    )

    assignments = assign_cluster_keys([left, right])

    assert title_similarity(left.normalized_title, right.normalized_title) >= 0.62
    assert assignments[left.stable_key] == assignments[right.stable_key]


def test_scoring_is_explainable_and_weights_are_configurable() -> None:
    normalized = normalize_signal(raw_signal("Nova ferramenta de IA cresce no Brasil"))

    score = score_signal(normalized, now=NOW, weights=TrendScoringWeights())

    assert score.total >= 60
    assert score.velocity_per_hour == 50_000
    assert score.risk == 0
    assert set(score.explanation) >= {
        "velocity",
        "acceleration",
        "engagement",
        "saturation_penalty",
        "risk_penalty",
    }


def test_policy_rejects_blocked_and_risky_content() -> None:
    blocked = normalize_signal(raw_signal("Dica de investimento", category="financial advice"))
    risky = normalize_signal(
        raw_signal("Deepfake viral", risk_flags=("impersonation", "copyright"))
    )

    blocked_result = evaluate_policy(
        blocked,
        score_signal(blocked, now=NOW),
        "a" * 64,
        minimum_score=0,
        maximum_risk_score=35,
        maximum_age_hours=72,
        now=NOW,
    )
    risky_result = evaluate_policy(
        risky,
        score_signal(risky, now=NOW),
        "b" * 64,
        minimum_score=0,
        maximum_risk_score=35,
        maximum_age_hours=72,
        now=NOW,
    )

    assert blocked_result.status == TrendCandidateStatus.REJECTED
    assert blocked_result.rejection_reason == "blocked_category"
    assert risky_result.status == TrendCandidateStatus.REJECTED
    assert risky_result.rejection_reason == "risk_score_above_limit"


def test_editorial_queue_selects_at_most_two_distinct_clusters() -> None:
    evaluated = []
    for index in range(3):
        signal = normalize_signal(
            raw_signal(
                f"Tendência de tecnologia {index}",
                url=f"https://example.com/{index}",
            )
        )
        score = score_signal(signal, now=NOW)
        evaluated.append(
            evaluate_policy(
                signal,
                score,
                f"{index:064d}",
                minimum_score=0,
                maximum_risk_score=35,
                maximum_age_hours=72,
                now=NOW,
            )
        )

    selected = select_editorial_queue(evaluated, maximum_topics=2)

    assert len(selected) == 2
    assert all(item.status == TrendCandidateStatus.APPROVED for item in selected)


@pytest.mark.asyncio
async def test_rss_collector_parses_feed_and_cache_avoids_duplicate_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            request=request,
            text="""
                <rss><channel><item>
                  <guid>item-1</guid>
                  <title>IA brasileira ganha destaque</title>
                  <link>https://example.com/ia</link>
                  <pubDate>Sat, 01 Aug 2026 10:00:00 GMT</pubDate>
                </item></channel></rss>
            """,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector = CachedCollector(RssCollector(["https://feed.example/rss"], client), 900)
        first = await collector.collect(["tecnologia"], 10)
        second = await collector.collect(["tecnologia"], 10)

    assert calls == 1
    assert first == second
    assert first[0].source_kind == TrendSourceKind.RSS
    assert first[0].external_id == "item-1"
    assert first[0].metrics.rank == 1


@pytest.mark.asyncio
async def test_rss_collector_balances_results_across_brazilian_feeds() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        domain = request.url.host
        items = "".join(
            f"<item><guid>{domain}-{index}</guid><title>{domain} notícia {index}</title>"
            f"<link>https://{domain}/noticia-{index}</link></item>"
            for index in range(5)
        )
        return httpx.Response(200, request=request, text=f"<rss><channel>{items}</channel></rss>")

    feeds = ["https://tecnoblog.net/feed/", "https://canaltech.com.br/rss/"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        signals = await RssCollector(feeds, client).collect(["tecnologia"], 4)

    assert len(signals) == 4
    assert {signal.url.split("/", 3)[2] for signal in signals} == {
        "tecnoblog.net",
        "canaltech.com.br",
    }
