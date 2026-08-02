"""External trend signal collectors."""

from packages.trends.collectors.base import CachedCollector, TrendCollector
from packages.trends.collectors.provider import GoogleTrendsProviderCollector
from packages.trends.collectors.rss import RssCollector
from packages.trends.collectors.youtube import YouTubeCollector

__all__ = [
    "CachedCollector",
    "GoogleTrendsProviderCollector",
    "RssCollector",
    "TrendCollector",
    "YouTubeCollector",
]
