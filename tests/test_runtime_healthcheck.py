from typing import Any

from packages.runtime import healthcheck


class _Response:
    status = 204

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_: object) -> None:
        return None


def test_http_healthcheck_accepts_success_status(monkeypatch: Any) -> None:
    def fake_urlopen(_: object, timeout: float) -> _Response:
        assert timeout == 1.5
        return _Response()

    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", fake_urlopen)

    assert healthcheck.check_http("https://api.example.test/health/live", 1.5)


def test_healthcheck_cli_returns_zero_for_successful_http(monkeypatch: Any) -> None:
    monkeypatch.setattr(healthcheck, "check_http", lambda _url, _timeout: True)

    assert healthcheck.main(["--timeout", "1.5", "http", "https://api.example.test"]) == 0
