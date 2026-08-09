import pytest

from packages.runtime.retry import (
    DEAD_LETTER_AND_ACK_SCRIPT,
    DEFAULT_RETRY_POLICY,
    RetryPolicy,
    dead_letter_and_ack,
    dead_letter_idempotency_key,
    stream_delivery_count,
)


class FakeRedis:
    def __init__(self, pending: list[dict[str, object]] | None = None) -> None:
        self.pending = pending if pending is not None else []
        self.eval_calls: list[tuple[object, ...]] = []

    async def xpending_range(self, *_: object, **__: object) -> list[dict[str, object]]:
        return self.pending

    async def eval(self, *args: object) -> str:
        self.eval_calls.append(args)
        return "99-0"


def test_retry_policy_uses_bounded_exponential_backoff() -> None:
    policy = RetryPolicy(
        maximum_attempts=4,
        initial_delay_seconds=5,
        multiplier=3,
        maximum_delay_seconds=40,
    )

    assert [policy.delay_seconds(attempt) for attempt in range(1, 5)] == [5, 15, 40, 40]
    assert policy.exhausted(3) is False
    assert policy.exhausted(4) is True


def test_retry_policy_rejects_invalid_configuration() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(maximum_attempts=0)


def test_default_policy_counts_the_initial_delivery_as_attempt_one() -> None:
    assert DEFAULT_RETRY_POLICY.delay_seconds(1) == 30
    assert DEFAULT_RETRY_POLICY.delay_seconds(2) == 60
    assert DEFAULT_RETRY_POLICY.exhausted(2) is False
    assert DEFAULT_RETRY_POLICY.exhausted(3) is True


@pytest.mark.asyncio
async def test_delivery_count_reads_redis_pending_metadata() -> None:
    redis = FakeRedis([{"times_delivered": b"3"}])

    count = await stream_delivery_count(redis, "commands", "worker", "42-0")  # type: ignore[arg-type]

    assert count == 3


@pytest.mark.asyncio
async def test_delivery_count_defaults_to_first_delivery_when_pending_entry_is_missing() -> None:
    redis = FakeRedis()

    count = await stream_delivery_count(redis, "commands", "worker", "42-0")  # type: ignore[arg-type]

    assert count == 1


@pytest.mark.asyncio
async def test_dead_letter_append_and_ack_are_one_ordered_redis_operation() -> None:
    redis = FakeRedis()

    await dead_letter_and_ack(
        redis,  # pyright: ignore[reportArgumentType]
        dead_letter_stream="orbita.dead-letter",
        source_stream="orbita.commands",
        consumer_group="worker",
        source_stream_id="42-0",
        original_message='{"message_id":"test"}',
        error_type="RuntimeError",
    )

    assert DEAD_LETTER_AND_ACK_SCRIPT.index("'XADD'") < DEAD_LETTER_AND_ACK_SCRIPT.index("'XACK'")
    call = redis.eval_calls[0]
    assert call[1:5] == (2, "orbita.dead-letter", "orbita.commands", "worker")
    assert call[5:9] == (
        "42-0",
        '{"message_id":"test"}',
        "worker",
        "RuntimeError",
    )
    assert call[9] == dead_letter_idempotency_key("orbita.commands", "worker", "42-0")


def test_dead_letter_key_is_stable_for_the_source_delivery() -> None:
    first = dead_letter_idempotency_key("commands", "worker", "42-0")

    assert first == dead_letter_idempotency_key("commands", "worker", "42-0")
    assert first != dead_letter_idempotency_key("commands", "other-worker", "42-0")
