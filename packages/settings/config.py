from decimal import Decimal
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_BRAZILIAN_TECH_FEEDS = (
    "https://tecnoblog.net/feed/",
    "https://canaltech.com.br/rss/",
    "https://olhardigital.com.br/feed/",
    "https://agenciabrasil.ebc.com.br/rss/ultimasnoticias/feed.xml",
)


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

    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = "gpt-5.6-luna"
    openai_input_cost_usd_per_million: Decimal = Decimal("1.00")
    openai_output_cost_usd_per_million: Decimal = Decimal("6.00")
    openai_web_search_cost_usd: Decimal = Decimal("0.01")
    openai_usd_to_brl: Decimal = Decimal("5.10")
    research_max_output_tokens: int = 6_000
    research_max_web_search_calls: int = 4
    research_hook_selector_model: str = ""
    research_hook_selector_max_output_tokens: int = 6_000
    research_hook_selector_input_cost_usd_per_million: Decimal = Decimal("1.00")
    research_hook_selector_output_cost_usd_per_million: Decimal = Decimal("6.00")
    research_min_quality_score: float = 85.0
    research_min_confidence_score: float = 85.0

    media_tts_model: str = "gpt-4o-mini-tts-2025-12-15"
    media_tts_voice: str = "cedar"
    media_tts_speed: float = 1.0
    media_tts_instructions: str = ""
    media_tts_cost_usd_per_million_characters: Decimal = Decimal("15.00")
    media_tts_text_input_cost_usd_per_million: Decimal = Decimal("2.50")
    media_tts_audio_output_cost_usd_per_million: Decimal = Decimal("64.00")
    media_image_model: str = "gpt-image-2"
    media_image_quality: str = "high"
    media_image_text_input_cost_usd_per_million: Decimal = Decimal("5.00")
    media_image_input_cost_usd_per_million: Decimal = Decimal("8.00")
    media_image_output_cost_usd_per_million: Decimal = Decimal("30.00")
    media_vision_model: str = "gpt-5.6-luna"
    media_vision_input_cost_usd_per_million: Decimal = Decimal("1.00")
    media_vision_output_cost_usd_per_million: Decimal = Decimal("6.00")
    media_image_concurrency: int = 2
    media_cache_retention_days: int = 30
    media_similarity_distance: int = 3
    media_usd_to_brl: Decimal = Decimal("5.10")
    media_automatic_render_enabled: bool = False
    media_daily_budget_usd: Decimal = Decimal("3.50")
    media_per_video_budget_usd: Decimal = Decimal("3.50")
    media_voice_reservation_usd: Decimal = Decimal("0.20")
    media_image_reservation_usd: Decimal = Decimal("0.25")
    media_inspection_reservation_usd: Decimal = Decimal("0.05")
    media_max_generated_images: int = 12
    media_ffmpeg_path: str = "ffmpeg"
    media_ffprobe_path: str = "ffprobe"
    s3_auto_create_bucket: bool = True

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

    youtube_oauth_client_id: SecretStr = SecretStr("")
    youtube_oauth_client_secret: SecretStr = SecretStr("")
    youtube_oauth_refresh_token: SecretStr = SecretStr("")
    youtube_category_id: str = "28"
    youtube_upload_chunk_bytes: int = 8 * 1024 * 1024
    tiktok_access_token: SecretStr = SecretStr("")
    tiktok_app_audited: bool = False
    tiktok_upload_chunk_bytes: int = 10 * 1024 * 1024

    def rss_feed_urls(self) -> list[str]:
        configured = [url.strip() for url in self.trend_rss_feeds.split(",") if url.strip()]
        return configured or list(DEFAULT_BRAZILIAN_TECH_FEEDS)


@lru_cache
def get_settings() -> Settings:
    return Settings()
