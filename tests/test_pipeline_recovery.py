from __future__ import annotations

import logging
from typing import Any

import pytest

from packages.runtime.pipeline_coordinator import (
    CONSUMER_GROUP,
    EVENTS_STREAM,
    PipelineCoordinator,
)
from packages.runtime.streams import DEAD_LETTER_STREAM


class FakeRedis:
    def __init__(self) -> None:
        self.operations: list[tuple[object, ...]] = []
        self.group_creations: list[tuple[object, ...]] = []

    async def xpending_range(self, *_: object, **__: object) -> list[dict[str, int]]:
        return [{"times_delivered": 3}]

    async def xgroup_create(self, *args: object, **kwargs: object) -> None:
        self.group_creations.append((*args, kwargs))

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
        self.operations.append(("add", dead_letter_stream, fields))
        self.operations.append(("ack", source_stream, group, stream_id))
        return "2-0"


@pytest.mark.asyncio
async def test_pipeline_group_starts_at_beginning_to_recover_existing_backlog() -> None:
    redis = FakeRedis()
    coordinator = PipelineCoordinator(
        None,  # type: ignore[arg-type]
        redis,  # type: ignore[arg-type]
        logging.getLogger("test-pipeline-recovery"),
    )

    await coordinator.ensure_group()

    assert redis.group_creations == [(EVENTS_STREAM, CONSUMER_GROUP, {"id": "0", "mkstream": True})]


@pytest.mark.asyncio
async def test_pipeline_dead_letters_original_envelope_before_acknowledging() -> None:
    redis = FakeRedis()
    coordinator = PipelineCoordinator(
        None,  # type: ignore[arg-type]
        redis,  # type: ignore[arg-type]
        logging.getLogger("test-pipeline-recovery"),
    )
    fields: dict[str, Any] = {"message": '{"message_type":"script.ready"}'}

    assert await coordinator.delivery_count("1-0") == 3
    await coordinator.move_to_dead_letter("1-0", fields, RuntimeError("database unavailable"))

    assert redis.operations[0][0:2] == ("add", DEAD_LETTER_STREAM)
    assert redis.operations[0][2]["error_type"] == "RuntimeError"  # type: ignore[index]
    assert str(redis.operations[0][2]["dead_letter_key"]).startswith("sha256:")  # type: ignore[index]
    assert redis.operations[1] == ("ack", EVENTS_STREAM, CONSUMER_GROUP, "1-0")
