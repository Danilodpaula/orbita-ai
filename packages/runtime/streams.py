from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from redis.asyncio import Redis

from packages.contracts.messages import MessageEnvelope
from packages.settings.config import get_settings

MEDIA_COMMAND_STREAM = "orbita.commands.media"
EVENTS_STREAM = "orbita.events"
DEAD_LETTER_STREAM = "orbita.dead-letter"
MESSAGE_FIELD = "message"
SMOKE_IDEMPOTENCY_PREFIX = "smoke:media-render:"


def redis_client() -> Redis:
    settings = get_settings()
    return Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        settings.redis_url,
        decode_responses=True,
    )


async def close_redis_client(client: Redis) -> None:
    await client.aclose()


async def publish_envelope(
    client: Redis,
    stream: str,
    envelope: MessageEnvelope[Any],
) -> str:
    stream_id = await client.xadd(  # pyright: ignore[reportUnknownMemberType]
        stream,
        {MESSAGE_FIELD: envelope.model_dump_json()},
    )
    if isinstance(stream_id, bytes):
        return stream_id.decode()
    return str(stream_id)


def message_json_from_stream_fields(fields: Mapping[str, object]) -> str:
    value = fields.get(MESSAGE_FIELD)

    if isinstance(value, str):
        return value

    if isinstance(value, bytes):
        return value.decode()

    raise ValueError(f"stream field {MESSAGE_FIELD!r} is missing or invalid")
