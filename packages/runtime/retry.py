from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from redis.asyncio import Redis

DEAD_LETTER_AND_ACK_SCRIPT = """
local dead_letter_id = redis.call(
    'XADD', KEYS[1], '*',
    'message', ARGV[3],
    'consumer', ARGV[4],
    'source_stream', KEYS[2],
    'source_stream_id', ARGV[2],
    'error_type', ARGV[5],
    'dead_letter_key', ARGV[6]
)
redis.call('XACK', KEYS[2], ARGV[1], ARGV[2])
return dead_letter_id
""".strip()


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    maximum_attempts: int = 3
    initial_delay_seconds: float = 30.0
    multiplier: float = 2.0
    maximum_delay_seconds: float = 120.0

    def __post_init__(self) -> None:
        if self.maximum_attempts < 1:
            raise ValueError("maximum attempts must be positive")
        if self.initial_delay_seconds <= 0 or self.maximum_delay_seconds <= 0:
            raise ValueError("retry delays must be positive")
        if self.multiplier < 1:
            raise ValueError("retry multiplier cannot reduce the delay")

    def delay_seconds(self, delivery_count: int) -> float:
        if delivery_count < 1:
            raise ValueError("delivery count must be positive")
        delay = self.initial_delay_seconds * self.multiplier ** (delivery_count - 1)
        return min(delay, self.maximum_delay_seconds)

    def exhausted(self, delivery_count: int) -> bool:
        return delivery_count >= self.maximum_attempts


async def stream_delivery_count(
    client: Redis,
    stream: str,
    consumer_group: str,
    stream_id: str,
) -> int:
    entries = cast(
        list[Mapping[str, object]],
        await client.xpending_range(  # pyright: ignore[reportUnknownMemberType]
            stream,
            consumer_group,
            min=stream_id,
            max=stream_id,
            count=1,
        ),
    )
    if not entries:
        return 1
    raw_count = entries[0].get("times_delivered", 1)
    if isinstance(raw_count, bytes):
        raw_count = raw_count.decode()
    if not isinstance(raw_count, (int, str)):
        raise TypeError("Redis returned an invalid delivery count")
    delivery_count = int(raw_count)
    if delivery_count < 1:
        raise ValueError("Redis returned a non-positive delivery count")
    return delivery_count


def dead_letter_idempotency_key(
    source_stream: str,
    consumer_group: str,
    source_stream_id: str,
) -> str:
    identity = f"{source_stream}\0{consumer_group}\0{source_stream_id}".encode()
    return f"sha256:{hashlib.sha256(identity).hexdigest()}"


async def dead_letter_and_ack(
    client: Redis,
    *,
    dead_letter_stream: str,
    source_stream: str,
    consumer_group: str,
    source_stream_id: str,
    original_message: str,
    error_type: str,
) -> None:
    """Append a dead letter and acknowledge its source in one Redis operation.

    The Lua script deliberately executes ``XADD`` first. Redis aborts the script if that
    command fails, so the source entry cannot be acknowledged without a durable dead letter.
    """
    await client.eval(  # pyright: ignore[reportUnknownMemberType]
        DEAD_LETTER_AND_ACK_SCRIPT,
        2,
        dead_letter_stream,
        source_stream,
        consumer_group,
        source_stream_id,
        original_message,
        consumer_group,
        error_type,
        dead_letter_idempotency_key(source_stream, consumer_group, source_stream_id),
    )


DEFAULT_RETRY_POLICY = RetryPolicy()
