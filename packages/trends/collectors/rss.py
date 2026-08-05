from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

import httpx

from packages.domain.enums import TrendSourceKind
from packages.trends.schemas import RawTrendSignal, TrendMetrics


def _child_text(element: ElementTree.Element, names: tuple[str, ...]) -> str | None:
    for child in element:
        local_name = child.tag.rsplit("}", 1)[-1].lower()
        if local_name in names and child.text:
            return child.text.strip()
    return None


def _entry_url(element: ElementTree.Element) -> str | None:
    direct = _child_text(element, ("link",))
    if direct:
        return direct
    for child in element:
        if child.tag.rsplit("}", 1)[-1].lower() == "link" and child.attrib.get("href"):
            return child.attrib["href"]
    return None


def _parse_date(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


class RssCollector:
    def __init__(
        self,
        feed_urls: Sequence[str],
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._feed_urls = tuple(feed_urls)
        self._client = client

    @property
    def name(self) -> str:
        return "rss"

    async def collect(
        self,
        categories: Sequence[str],
        limit: int,
    ) -> list[RawTrendSignal]:
        if not self._feed_urls or limit <= 0:
            return []
        category = categories[0] if categories else "technology"
        captured_at = datetime.now(UTC)
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=15.0, follow_redirects=True)
        signals: list[RawTrendSignal] = []
        errors: list[Exception] = []
        per_feed_limit = max(1, (limit + len(self._feed_urls) - 1) // len(self._feed_urls))
        try:
            for feed_url in self._feed_urls:
                try:
                    response = await client.get(feed_url)
                    response.raise_for_status()
                    root = ElementTree.fromstring(response.content)
                except (httpx.HTTPError, ElementTree.ParseError) as exc:
                    errors.append(exc)
                    continue
                entries = [
                    element
                    for element in root.iter()
                    if element.tag.rsplit("}", 1)[-1].lower() in {"item", "entry"}
                ]
                feed_signal_count = 0
                for entry in entries:
                    title = _child_text(entry, ("title",))
                    url = _entry_url(entry)
                    if not title or not url:
                        continue
                    signals.append(
                        RawTrendSignal(
                            source_kind=TrendSourceKind.RSS,
                            external_id=_child_text(entry, ("guid", "id")) or url,
                            title=title,
                            url=url,
                            category=category,
                            captured_at=captured_at,
                            published_at=_parse_date(
                                _child_text(entry, ("pubdate", "published", "updated"))
                            ),
                            author=_child_text(entry, ("author", "creator")),
                            description=_child_text(entry, ("description", "summary", "content")),
                            metrics=TrendMetrics(
                                rank=len(signals) + 1,
                                raw={"feed_url": feed_url},
                            ),
                        )
                    )
                    feed_signal_count += 1
                    if feed_signal_count >= per_feed_limit:
                        break
        finally:
            if owns_client:
                await client.aclose()
        if not signals and errors:
            raise errors[0]
        return signals[:limit]
