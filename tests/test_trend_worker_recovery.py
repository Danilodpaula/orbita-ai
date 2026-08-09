from __future__ import annotations

from typing import Any

import pytest

from packages.runtime import trend_worker


class FakeRedis:
    def __init__(self) -> None:
        self.acknowledged: list[tuple[str, str, str]] = []
        self.dead_letters: list[tuple[str, dict[str, object]]] = []
        self.operations: list[str] = []

    async def xpending_range(self, *_: object, **__: object) -> list[dict[str, int]]:
        return [{"times_delivered": 3}]

    async def xautoclaim(self, *_: object, **kwargs: object) -> tuple[str, list[object], list[str]]:
        assert kwargs["min_idle_time"] == trend_worker.STALE_MESSAGE_IDLE_MILLISECONDS
        return "0-0", [("42-0", {"message": "{}"})], []

    async def eval(self, _: str, number_of_keys: int, *args: object) -> str:
        assert number_of_keys == 2
        dead_letter_stream, source_stream, group, stream_id = args[:4]
        original_message, consumer, error_type, dead_letter_key = args[4:]
        fields = {
            "message": original_message,
            "consumer": consumer,
            "source_stream": source_stream,
            "source_stream_id": stream_id,
            "error_type": error_type,
            "dead_letter_key": dead_letter_key,
        }
        self.operations.append("add")
        self.dead_letters.append((str(dead_letter_stream), fields))
        self.operations.append("ack")
        self.acknowledged.append((str(source_stream), str(group), str(stream_id)))
        return "99-0"


@pytest.mark.asyncio
async def test_claim_stale_recovers_work_after_worker_restart() -> None:
    redis = FakeRedis()

    recovered = await trend_worker.claim_stale(redis, "replacement-worker")  # type: ignore[arg-type]

    assert recovered == [("42-0", {"message": "{}"})]


@pytest.mark.asyncio
async def test_exhausted_trend_command_moves_to_dead_letter_before_ack() -> None:
    redis = FakeRedis()
    fields: dict[str, Any] = {"message": '{"message_type":"trend.scan.requested"}'}

    assert await trend_worker.delivery_count(redis, "42-0") == 3  # type: ignore[arg-type]
    await trend_worker.move_to_dead_letter(
        redis,  # pyright: ignore[reportArgumentType]
        "42-0",
        fields,
        RuntimeError("temporary provider failure"),
    )

    assert redis.dead_letters[0][0] == trend_worker.DEAD_LETTER_STREAM
    assert redis.dead_letters[0][1]["error_type"] == "RuntimeError"
    assert str(redis.dead_letters[0][1]["dead_letter_key"]).startswith("sha256:")
    assert redis.operations == ["add", "ack"]
    assert redis.acknowledged == [
        (trend_worker.TREND_COMMAND_STREAM, trend_worker.CONSUMER_GROUP, "42-0")
    ]


def test_invalid_trend_command_is_permanent() -> None:
    assert trend_worker.is_permanent_failure(ValueError("invalid contract")) is True
    assert trend_worker.is_permanent_failure(ConnectionError("transient")) is False
