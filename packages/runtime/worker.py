import asyncio
import signal
from contextlib import suppress

from packages.observability.logging import configure_logging
from packages.settings.config import get_settings


async def serve(service_name: str) -> None:
    settings = get_settings()
    logger = configure_logging(service_name, settings.log_level)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, stop_event.set)

    logger.info("service_started")
    await stop_event.wait()
    logger.info("service_stopped")


def run(service_name: str) -> None:
    asyncio.run(serve(service_name))
