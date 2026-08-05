from fastapi.testclient import TestClient

from apps.api.main import app


def test_live_health_check() -> None:
    client = TestClient(app)

    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "api"}


def test_media_render_endpoint_rejects_missing_paid_approval() -> None:
    client = TestClient(app)
    response = client.post(
        "/commands/media-render",
        headers={"Idempotency-Key": "media-unapproved-test"},
        json={
            "topic_id": "04af8b3e-4612-462b-9e22-65d4e8943f9f",
            "script_id": "2c7f53fc-38c4-4d9c-b28f-ff1d8295a0e2",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Paid media rendering requires explicit approval."


def test_media_render_endpoint_rejects_unapproved_storyboard() -> None:
    client = TestClient(app)
    response = client.post(
        "/commands/media-render",
        headers={"Idempotency-Key": "storyboard-unapproved-test"},
        json={
            "topic_id": "04af8b3e-4612-462b-9e22-65d4e8943f9f",
            "script_id": "2c7f53fc-38c4-4d9c-b28f-ff1d8295a0e2",
            "paid_media_approved": True,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Media rendering requires an approved semantic storyboard."
    )
