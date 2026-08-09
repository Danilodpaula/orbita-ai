import uuid
from decimal import Decimal

import pytest
from pydantic import ValidationError

from packages.contracts.messages import (
    MediaRenderRequested,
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


def test_media_contract_defaults_to_unapproved_and_caps_spending() -> None:
    request = MediaRenderRequested(topic_id=uuid.uuid4(), script_id=uuid.uuid4())

    assert request.paid_media_approved is False
    assert request.storyboard_approved is False
    assert request.maximum_provider_cost_usd == Decimal("3.50")
    assert request.maximum_generated_images == 12

    with pytest.raises(ValidationError):
        MediaRenderRequested(
            topic_id=uuid.uuid4(),
            script_id=uuid.uuid4(),
            paid_media_approved=True,
            maximum_provider_cost_usd=Decimal("3.51"),
        )

    with pytest.raises(ValidationError):
        MediaRenderRequested(
            topic_id=uuid.uuid4(),
            script_id=uuid.uuid4(),
            maximum_generated_images=13,
        )
