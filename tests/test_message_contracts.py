import uuid

import pytest
from pydantic import ValidationError

from packages.contracts.messages import (
    MessageEnvelope,
    MessageType,
    ResearchTopicRequested,
)


def test_message_envelope_round_trip() -> None:
    topic_id = uuid.uuid4()
    message = MessageEnvelope[ResearchTopicRequested](
        message_type=MessageType.RESEARCH_TOPIC_REQUESTED,
        producer="scheduler",
        idempotency_key=f"research:{topic_id}:1",
        payload=ResearchTopicRequested(topic_id=topic_id),
    )

    restored = MessageEnvelope[ResearchTopicRequested].model_validate_json(
        message.model_dump_json()
    )

    assert restored == message
    assert restored.schema_version == 1
    assert restored.payload.minimum_sources == 2


def test_research_requires_two_sources() -> None:
    with pytest.raises(ValidationError):
        ResearchTopicRequested(topic_id=uuid.uuid4(), minimum_sources=1)
