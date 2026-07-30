from __future__ import annotations

import argparse
import asyncio
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence

DEFAULT_TIMEOUT_SECONDS = 5.0


async def check_redis(timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> bool:
    from redis.asyncio import Redis
    from redis.exceptions import RedisError

    from packages.settings.config import get_settings

    settings = get_settings()
    client = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        settings.redis_url,
        socket_connect_timeout=timeout_seconds,
        socket_timeout=timeout_seconds,
    )

    try:
        return bool(await client.ping())  # pyright: ignore[reportUnknownMemberType]
    except RedisError:
        return False
    finally:
        await client.aclose()


def check_http(url: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> bool:
    request = urllib.request.Request(url, method="GET")

    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            return 200 <= response.status < 400
    except (OSError, urllib.error.HTTPError):
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Container health checks for ORBITA AI services.",
    )
    parser.add_argument(
        "--timeout",
        default=DEFAULT_TIMEOUT_SECONDS,
        type=float,
        help="Connection timeout in seconds.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    http_parser = subparsers.add_parser("http", help="Check an HTTP health endpoint.")
    http_parser.add_argument("url")

    subparsers.add_parser("redis", help="Check Redis connectivity.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    timeout_seconds = float(args.timeout)
    command = str(args.command)

    if command == "http":
        url = str(args.url)
        return 0 if check_http(url, timeout_seconds) else 1

    if command == "redis":
        return 0 if asyncio.run(check_redis(timeout_seconds)) else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
