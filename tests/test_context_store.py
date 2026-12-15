"""Unit tests for the core FastAPI endpoints and idempotent context store."""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test_state.db"))
    with TestClient(app) as c:
        yield c


def test_healthz_and_metadata(client: TestClient) -> None:
    r_health = client.get("/v1/healthz")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["status"] == "ok"
    assert "uptime_seconds" in h
    assert h["contexts_loaded"] == {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}

    r_meta = client.get("/v1/metadata")
    assert r_meta.status_code == 200
    m = r_meta.json()
    for key in ("team_name", "team_members", "model", "approach", "contact_email", "version", "submitted_at"):
        assert key in m


def test_context_push_versioning_and_validation(client: TestClient) -> None:
    payload = {
        "scope": "merchant",
        "context_id": "m_001_drmeera",
        "version": 1,
        "payload": {"identity": {"name": "Dr. Meera Dental"}, "offers": []},
        "delivered_at": "2026-04-29T10:00:00Z",
    }
    r1 = client.post("/v1/context", json=payload)
    assert r1.status_code == 200
    data1 = r1.json()
    assert data1["accepted"] is True
    assert data1["ack_id"].startswith("ack_")

    # Same version re-pushed -> 409 stale_version
    r2 = client.post("/v1/context", json=payload)
    assert r2.status_code == 409
    assert r2.json() == {"accepted": False, "reason": "stale_version", "current_version": 1}

    # Higher version -> 200 accepted
    payload_v2 = {**payload, "version": 2}
    r3 = client.post("/v1/context", json=payload_v2)
    assert r3.status_code == 200
    assert r3.json()["accepted"] is True

    # Invalid scope -> 400
    bad_scope = {**payload, "scope": "invalid"}
    r4 = client.post("/v1/context", json=bad_scope)
    assert r4.status_code == 400
    assert r4.json()["reason"] == "invalid_scope"

    # Healthz reflects 1 merchant loaded
    assert client.get("/v1/healthz").json()["contexts_loaded"]["merchant"] == 1

    # Teardown wipes state
    assert client.post("/v1/teardown").status_code == 200
    assert client.get("/v1/healthz").json()["contexts_loaded"]["merchant"] == 0


def test_context_payload_500kb_limit(client: TestClient) -> None:
    oversized = {
        "scope": "merchant",
        "context_id": "m_big",
        "version": 1,
        "payload": {"blob": "x" * (501 * 1024)},
    }
    r = client.post("/v1/context", json=oversized)
    assert r.status_code == 413
