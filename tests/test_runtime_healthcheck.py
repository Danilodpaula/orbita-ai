import importlib
import sys
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec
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
    def fake_check_http(_url: str, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(healthcheck, "check_http", fake_check_http)

    assert healthcheck.main(["--timeout", "1.5", "http", "https://api.example.test"]) == 0


def test_http_healthcheck_module_import_does_not_require_redis(
    monkeypatch: Any,
) -> None:
    class BlockRedisFinder(MetaPathFinder):
        def find_spec(
            self,
            fullname: str,
            path: object | None = None,
            target: object | None = None,
        ) -> ModuleSpec | None:
            if fullname == "redis" or fullname.startswith("redis."):
                raise ModuleNotFoundError(fullname)
            return None

    monkeypatch.setattr(sys, "meta_path", [BlockRedisFinder(), *sys.meta_path])
    monkeypatch.delitem(sys.modules, "redis", raising=False)

    module = importlib.reload(healthcheck)

    def fake_check_http(_url: str, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(module, "check_http", fake_check_http)

    assert module.main(["http", "https://api.example.test/health/live"]) == 0
