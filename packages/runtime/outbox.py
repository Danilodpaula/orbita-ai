import json
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.database.models import OutboxMessage
from packages.runtime.streams import MESSAGE_FIELD, stream_for_message_type


class OutboxRelay:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        redis: Redis,
    ) -> None:
        self._session_factory = session_factory
        self._redis = redis

    async def dispatch_batch(self, batch_size: int = 50) -> int:
        async with self._session_factory() as session, session.begin():
            messages = list(
                (
                    await session.scalars(
                        select(OutboxMessage)
                        .where(OutboxMessage.published_at.is_(None))
                        .order_by(OutboxMessage.created_at)
                        .limit(batch_size)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for message in messages:
                await self._redis.xadd(  # pyright: ignore[reportUnknownMemberType]
                    stream_for_message_type(message.message_type),
                    {MESSAGE_FIELD: json.dumps(message.payload, separators=(",", ":"))},
                )
                message.published_at = datetime.now(UTC)
                message.attempt += 1
            return len(messages)
