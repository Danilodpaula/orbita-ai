from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from packages.observability.logging import configure_logging
from packages.settings.config import get_settings

settings = get_settings()
logger = configure_logging("api", settings.log_level)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("service_started")
    yield
    logger.info("service_stopped")


app = FastAPI(
    title="ORBITA AI API",
    version="0.1.0",
    description="Control plane for the autonomous content pipeline.",
    lifespan=lifespan,
)


@app.get("/health/live", tags=["health"])
async def live() -> dict[str, str]:
    return {"status": "ok", "service": "api"}


@app.get("/health/ready", tags=["health"])
async def ready() -> dict[str, str]:
    # Database, Redis and object-storage checks will be added with the adapters.
    return {"status": "ready", "service": "api"}
