from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from packages.settings.config import get_settings


@lru_cache
def database_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(settings.database_url, pool_pre_ping=True)


@lru_cache
def database_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(database_engine(), expire_on_commit=False)
