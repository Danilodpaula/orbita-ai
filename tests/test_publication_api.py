import uuid

from fastapi.testclient import TestClient

from apps.api import main as api_main


def test_retry_publication_queues_with_tiktok_consent(monkeypatch) -> None:
    publication_id = uuid.uuid4()
    calls: list[dict[str, object]] = []

    class FakePublicationRepository:
        def __init__(self, _session_factory: object) -> None:
            pass

        async def requeue(
            self,
            requested_publication_id: uuid.UUID,
            *,
            idempotency_key: str,
            tiktok_consent: dict[str, object] | None,
        ) -> bool:
            calls.append(
                {
                    "publication_id": requested_publication_id,
                    "idempotency_key": idempotency_key,
                    "tiktok_consent": tiktok_consent,
                }
            )
            return False

    monkeypatch.setattr(api_main, "PublicationRepository", FakePublicationRepository)

    response = TestClient(api_main.app).post(
        f"/publications/{publication_id}/retry",
        headers={"Idempotency-Key": "retry-tiktok-consent"},
        json={
            "consent_granted": True,
            "creator_username": "sinalfuturo",
            "privacy_level": "SELF_ONLY",
            "disable_comment": True,
            "disable_duet": False,
            "disable_stitch": True,
        },
    )

    assert response.status_code == 202
    assert response.json() == {
        "status": "queued",
        "publication_id": str(publication_id),
        "duplicate": False,
    }
    assert calls == [
        {
            "publication_id": publication_id,
            "idempotency_key": "retry-tiktok-consent",
            "tiktok_consent": {
                "consent_granted": True,
                "creator_username": "sinalfuturo",
                "privacy_level": "SELF_ONLY",
                "disable_comment": True,
                "disable_duet": False,
                "disable_stitch": True,
            },
        }
    ]


def test_retry_publication_accepts_no_consent_body(monkeypatch) -> None:
    publication_id = uuid.uuid4()
    calls: list[dict[str, object]] = []

    class FakePublicationRepository:
        def __init__(self, _session_factory: object) -> None:
            pass

        async def requeue(
            self,
            requested_publication_id: uuid.UUID,
            *,
            idempotency_key: str,
            tiktok_consent: dict[str, object] | None,
        ) -> bool:
            calls.append(
                {
                    "publication_id": requested_publication_id,
                    "idempotency_key": idempotency_key,
                    "tiktok_consent": tiktok_consent,
                }
            )
            return True

    monkeypatch.setattr(api_main, "PublicationRepository", FakePublicationRepository)

    response = TestClient(api_main.app).post(
        f"/publications/{publication_id}/retry",
        headers={"Idempotency-Key": "retry-without-consent"},
    )

    assert response.status_code == 202
    assert response.json() == {
        "status": "queued",
        "publication_id": str(publication_id),
        "duplicate": True,
    }
    assert calls == [
        {
            "publication_id": publication_id,
            "idempotency_key": "retry-without-consent",
            "tiktok_consent": None,
        }
    ]


def test_retry_publication_rejects_unknown_tiktok_privacy_level(monkeypatch) -> None:
    class FakePublicationRepository:
        def __init__(self, _session_factory: object) -> None:
            pass

        async def requeue(
            self,
            requested_publication_id: uuid.UUID,
            *,
            idempotency_key: str,
            tiktok_consent: dict[str, object] | None,
        ) -> bool:
            raise AssertionError("repository must not be called for an invalid request")

    monkeypatch.setattr(api_main, "PublicationRepository", FakePublicationRepository)

    response = TestClient(api_main.app).post(
        f"/publications/{uuid.uuid4()}/retry",
        headers={"Idempotency-Key": "retry-invalid-privacy"},
        json={
            "consent_granted": True,
            "creator_username": "sinalfuturo",
            "privacy_level": "FRIENDS_ONLY",
        },
    )

    assert response.status_code == 422


def test_retry_publication_requires_explicit_tiktok_consent(monkeypatch) -> None:
    class FakePublicationRepository:
        def __init__(self, _session_factory: object) -> None:
            pass

        async def requeue(
            self,
            requested_publication_id: uuid.UUID,
            *,
            idempotency_key: str,
            tiktok_consent: dict[str, object] | None,
        ) -> bool:
            raise AssertionError("repository must not be called without explicit consent")

    monkeypatch.setattr(api_main, "PublicationRepository", FakePublicationRepository)

    response = TestClient(api_main.app).post(
        f"/publications/{uuid.uuid4()}/retry",
        headers={"Idempotency-Key": "retry-denied-consent"},
        json={
            "consent_granted": False,
            "creator_username": "sinalfuturo",
            "privacy_level": "SELF_ONLY",
        },
    )

    assert response.status_code == 422
