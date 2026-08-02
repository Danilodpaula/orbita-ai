import asyncio

from packages.database import models
from packages.database.base import Base
from packages.database.session import database_engine


async def create_schema() -> None:
    assert models.TrendCandidate.__tablename__ == "trend_candidates"
    engine = database_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(create_schema())
