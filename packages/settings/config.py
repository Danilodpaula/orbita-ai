from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://orbita:@localhost:5432/orbita"
    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint: str = "http://localhost:9000"
    s3_access_key: SecretStr = SecretStr("")
    s3_secret_key: SecretStr = SecretStr("")
    s3_bucket: str = "orbita-media"
    s3_region: str = "auto"

    n8n_webhook_base_url: str = "http://localhost:5678"
    ops_smoke_enabled: bool = False

    trend_rss_feeds: str = ""
    youtube_api_key: SecretStr = SecretStr("")
    google_trends_provider_url: str = ""
    trend_cache_ttl_seconds: int = 900
    trend_minimum_score: float = 60.0
    trend_maximum_risk_score: float = 35.0
    trend_maximum_age_hours: int = 72
    trend_publications_per_day: int = 2
    trend_weight_velocity: float = 0.25
    trend_weight_acceleration: float = 0.15
    trend_weight_engagement: float = 0.15
    trend_weight_brazil_relevance: float = 0.15
    trend_weight_niche_relevance: float = 0.10
    trend_weight_content_gap: float = 0.10
    trend_weight_freshness: float = 0.10

    def rss_feed_urls(self) -> list[str]:
        return [url.strip() for url in self.trend_rss_feeds.split(",") if url.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
