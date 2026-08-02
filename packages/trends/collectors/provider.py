from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import cast

import httpx

from packages.domain.enums import TrendSourceKind
from packages.trends.schemas import RawTrendSignal, TrendMetrics


def _optional_integer(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value))
    except ValueError:
        return None


class GoogleTrendsProviderCollector:
    """Adapter for an approved provider that returns normalized Google Trends signals."""

    def __init__(self, provider_url: str, client: httpx.AsyncClient | None = None) -> None:
        self._provider_url = provider_url
        self._client = client

    @property
    def name(self) -> str:
        return "google-trends-provider"

    async def collect(
        self,
        categories: Sequence[str],
        limit: int,
    ) -> list[RawTrendSignal]:
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=20.0)
        captured_at = datetime.now(UTC)
        try:
            response = await client.get(
                self._provider_url,
                params={"country": "BR", "language": "pt-BR", "limit": limit},
            )
            response.raise_for_status()
            payload = cast(dict[str, object], response.json())
            raw_items = payload.get("items", [])
            items = cast(list[object], raw_items) if isinstance(raw_items, list) else []
            signals: list[RawTrendSignal] = []
            for raw_item in items[:limit]:
                if not isinstance(raw_item, dict):
                    continue
                item = cast(Mapping[str, object], raw_item)
                title = item.get("title")
                url = item.get("url")
                if not isinstance(title, str) or not isinstance(url, str):
                    continue
                published_at = item.get("published_at")
                raw_keywords = item.get("keywords", [])
                keywords = (
                    cast(list[object], raw_keywords) if isinstance(raw_keywords, list) else []
                )
                signals.append(
                    RawTrendSignal(
                        source_kind=TrendSourceKind.GOOGLE_TRENDS_PROVIDER,
                        external_id=str(item.get("id", title)),
                        title=title,
                        url=url,
                        category=str(
                            item.get("category", categories[0] if categories else "technology")
                        ),
                        captured_at=captured_at,
                        published_at=(
                            datetime.fromisoformat(str(published_at).replace("Z", "+00:00"))
                            if published_at
                            else None
                        ),
                        author=str(item.get("author", "")) or None,
                        description=str(item.get("description", "")) or None,
                        keywords=tuple(str(value) for value in keywords),
                        metrics=TrendMetrics(
                            views=_optional_integer(item.get("views")) or 0,
                            rank=_optional_integer(item.get("rank")),
                            raw=dict(item),
                        ),
                    )
                )
            return signals
        finally:
            if owns_client:
                await client.aclose()
