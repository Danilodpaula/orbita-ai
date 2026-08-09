from packages.settings.config import DEFAULT_BRAZILIAN_TECH_FEEDS, Settings


def test_openai_credentials_are_loaded_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-project-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    settings = Settings(_env_file=None)

    assert settings.openai_api_key.get_secret_value() == "test-project-key"
    assert settings.openai_model == "test-model"


def test_brazilian_feeds_are_enabled_when_no_override_is_configured() -> None:
    settings = Settings(_env_file=None, trend_rss_feeds="")

    assert settings.rss_feed_urls() == list(DEFAULT_BRAZILIAN_TECH_FEEDS)
    assert {"tecnoblog.net", "canaltech.com.br", "olhardigital.com.br"} <= {
        url.split("/", 3)[2] for url in settings.rss_feed_urls()
    }


def test_media_spending_is_manual_and_bounded_by_default() -> None:
    settings = Settings(_env_file=None)

    assert settings.media_automatic_render_enabled is False
    assert str(settings.media_per_video_budget_usd) == "3.50"
    assert str(settings.media_daily_budget_usd) == "3.50"
    assert settings.media_max_generated_images == 12
    assert settings.media_tts_speed == 1.0
