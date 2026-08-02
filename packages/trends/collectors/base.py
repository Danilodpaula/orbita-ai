import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol

from packages.trends.schemas import RawTrendSignal


class TrendCollector(Protocol):
    @property
    def name(self) -> str: ...

    async def collect(
        self,
        categories: Sequence[str],
        limit: int,
    ) -> list[RawTrendSignal]: ...


class CachedCollector:
    def __init__(self, collector: TrendCollector, ttl_seconds: int = 900) -> None:
        self._collector = collector
        self._ttl = timedelta(seconds=ttl_seconds)
        self._cache: dict[tuple[tuple[str, ...], int], tuple[datetime, list[RawTrendSignal]]] = {}
        self._lock = asyncio.Lock()

    @property
    def name(self) -> str:
        return self._collector.name

    async def collect(
        self,
        categories: Sequence[str],
        limit: int,
    ) -> list[RawTrendSignal]:
        key = (tuple(sorted(categories)), limit)
        now = datetime.now(UTC)
        cached = self._cache.get(key)
        if cached is not None and now - cached[0] < self._ttl:
            return list(cached[1])

        async with self._lock:
            cached = self._cache.get(key)
            if cached is not None and now - cached[0] < self._ttl:
                return list(cached[1])
            signals = await self._collector.collect(categories, limit)
            self._cache[key] = (now, signals)
            return list(signals)
