from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import cast

import httpx

from packages.domain.enums import TrendSourceKind
from packages.trends.schemas import RawTrendSignal, TrendMetrics

YOUTUBE_API_BASE_URL = "https://www.googleapis.com/youtube/v3"


def _integer(value: object) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


class YouTubeCollector:
    def __init__(self, api_key: str, client: httpx.AsyncClient | None = None) -> None:
        if not api_key:
            raise ValueError("YouTube API key is required")
        self._api_key = api_key
        self._client = client

    @property
    def name(self) -> str:
        return "youtube"

    async def collect(
        self,
        categories: Sequence[str],
        limit: int,
    ) -> list[RawTrendSignal]:
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=20.0)
        captured_at = datetime.now(UTC)
        category_queries = list(categories) or ["tecnologia inteligência artificial"]
        try:
            search_response = await client.get(
                f"{YOUTUBE_API_BASE_URL}/search",
                params={
                    "part": "snippet",
                    "type": "video",
                    "order": "viewCount",
                    "regionCode": "BR",
                    "relevanceLanguage": "pt",
                    "q": " OR ".join(category_queries),
                    "maxResults": min(limit, 50),
                    "key": self._api_key,
                },
            )
            search_response.raise_for_status()
            search_data = cast(dict[str, object], search_response.json())
            raw_search_items = search_data.get("items", [])
            search_items = (
                cast(list[object], raw_search_items) if isinstance(raw_search_items, list) else []
            )
            video_ids: list[str] = []
            for raw_item in search_items:
                if not isinstance(raw_item, dict):
                    continue
                item = cast(Mapping[str, object], raw_item)
                raw_identifier = item.get("id", {})
                if not isinstance(raw_identifier, dict):
                    continue
                identifier = cast(Mapping[str, object], raw_identifier)
                video_id = str(identifier.get("videoId", ""))
                if video_id:
                    video_ids.append(video_id)
            if not video_ids:
                return []

            videos_response = await client.get(
                f"{YOUTUBE_API_BASE_URL}/videos",
                params={
                    "part": "snippet,statistics",
                    "id": ",".join(video_ids),
                    "key": self._api_key,
                },
            )
            videos_response.raise_for_status()
            videos_data = cast(dict[str, object], videos_response.json())
            raw_items = videos_data.get("items", [])
            items = cast(list[object], raw_items) if isinstance(raw_items, list) else []
            signals: list[RawTrendSignal] = []
            for raw_item in items:
                if not isinstance(raw_item, dict):
                    continue
                item = cast(Mapping[str, object], raw_item)
                video_id = str(item.get("id", ""))
                raw_snippet = item.get("snippet", {})
                raw_statistics = item.get("statistics", {})
                if (
                    not video_id
                    or not isinstance(raw_snippet, dict)
                    or not isinstance(raw_statistics, dict)
                ):
                    continue
                snippet = cast(Mapping[str, object], raw_snippet)
                statistics = cast(Mapping[str, object], raw_statistics)
                raw_tags = snippet.get("tags", [])
                tags = cast(list[object], raw_tags) if isinstance(raw_tags, list) else []
                published_at = datetime.fromisoformat(
                    str(snippet.get("publishedAt", captured_at.isoformat())).replace("Z", "+00:00")
                )
                signals.append(
                    RawTrendSignal(
                        source_kind=TrendSourceKind.YOUTUBE,
                        external_id=video_id,
                        title=str(snippet.get("title", video_id)),
                        url=f"https://www.youtube.com/watch?v={video_id}",
                        category=category_queries[0],
                        captured_at=captured_at,
                        published_at=published_at,
                        author=str(snippet.get("channelTitle", "")) or None,
                        description=str(snippet.get("description", "")) or None,
                        keywords=tuple(str(tag) for tag in tags),
                        metrics=TrendMetrics(
                            views=_integer(statistics.get("viewCount")),
                            likes=_integer(statistics.get("likeCount")),
                            comments=_integer(statistics.get("commentCount")),
                            raw=dict(statistics),
                        ),
                    )
                )
            return signals
        finally:
            if owns_client:
                await client.aclose()
