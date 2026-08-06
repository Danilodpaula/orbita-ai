import asyncio
import signal
from contextlib import suppress

from packages.database.session import database_session_factory
from packages.observability.logging import configure_logging
from packages.runtime.outbox import OutboxRelay
from packages.runtime.pipeline_coordinator import PipelineCoordinator
from packages.runtime.streams import close_redis_client, redis_client
from packages.settings.config import get_settings

POLL_INTERVAL_SECONDS = 1.0


async def serve() -> None:
    settings = get_settings()
    logger = configure_logging("scheduler", settings.log_level)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, stop_event.set)

    client = redis_client()
    session_factory = database_session_factory()
    relay = OutboxRelay(session_factory, client)
    coordinator = PipelineCoordinator(
        session_factory,
        client,
        logger,
        automatic_media_enabled=settings.media_automatic_render_enabled,
    )
    coordinator_task = asyncio.create_task(coordinator.serve(stop_event))
    logger.info("service_started")
    try:
        while not stop_event.is_set():
            try:
                dispatched = await relay.dispatch_batch()
                if dispatched:
                    logger.info("outbox_batch_dispatched", extra={"count": dispatched})
            except Exception as exc:
                logger.exception(
                    "outbox_dispatch_failed",
                    extra={"error_type": type(exc).__name__},
                )
            with suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=POLL_INTERVAL_SECONDS)
    finally:
        stop_event.set()
        coordinator_task.cancel()
        with suppress(asyncio.CancelledError):
            await coordinator_task
        await close_redis_client(client)
        logger.info("service_stopped")


def run() -> None:
    asyncio.run(serve())
