"""End-to-end tests against the live FastAPI app via TestClient.

Covers small but high-traffic surfaces that previously hid real bugs:
  - pasted memory import
  - session multi-turn persistence
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.gateway.server import create_app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("api-integration-root")
    app = create_app(project_root=root, data_dir=root / "data")
    with TestClient(app) as c:
        yield c


# ── memory import ───────────────────────────────────────────


def test_memory_import_rejects_empty_payload(client):
    r = client.post("/api/memory/import", json={"service": "pytest"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("status") == "error"
    assert body.get("created") == 0


def test_memory_import_creates_searchable_node(client):
    r = client.post(
        "/api/memory/import",
        json={"service": "pytest", "content": "pytest imported memory marker"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body.get("status") == "success"
    assert body.get("created") == 1
    assert body.get("nodes", [{}])[0].get("metadata", {}).get("service") == "pytest"


def test_manual_memory_metadata_uses_product_source(client):
    r = client.post("/api/memory", json={"content": "manual memory marker"})
    assert r.status_code == 200
    metadata = r.json().get("node", {}).get("metadata", {})
    assert metadata == {"source": "manual"}
    assert "reference_agent" not in metadata


def test_profile_snapshot_does_not_expose_prompt_preview(client):
    r = client.get("/api/profile")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"user", "memory"}
    assert "injected_preview" not in body


# ── sessions multi-turn ─────────────────────────────────────


def test_sessions_history_after_messages(client):
    r = client.post("/api/sessions", json={"channel": "web"})
    assert r.status_code == 200
    sid = (
        r.json().get("session", {}).get("id")
        or r.json().get("id")
    )
    assert sid

    try:
        for content in ("hello", "second", "third"):
            client.post(
                f"/api/sessions/{sid}/messages",
                json={"role": "user", "content": content},
            )
        hist = client.get(f"/api/sessions/{sid}/history").json()["messages"]
        seen = [m["content"] for m in hist if m.get("role") == "user"]
        assert "hello" in seen and "third" in seen
    finally:
        client.delete(f"/api/sessions/{sid}")


def test_session_archive_hides_restores_and_preserves_history(client):
    first = client.post("/api/sessions", json={"name": "archive target"})
    second = client.post("/api/sessions", json={"name": "fallback session"})
    assert first.status_code == 200
    assert second.status_code == 200
    first_id = first.json().get("session", {}).get("id") or first.json().get("id")
    second_id = second.json().get("session", {}).get("id") or second.json().get("id")
    assert first_id
    assert second_id

    try:
        assert client.post(
            f"/api/sessions/{first_id}/messages",
            json={"role": "user", "content": "keep this archived history"},
        ).status_code == 200
        assert client.post(f"/api/sessions/{first_id}/active").status_code == 200

        archived = client.post(f"/api/sessions/{first_id}/archive")
        assert archived.status_code == 200
        assert archived.json()["ok"] is True
        assert archived.json()["active_session"] == second_id

        visible_ids = {
            row["id"]
            for row in client.get("/api/sessions").json()["sessions"]
        }
        assert first_id not in visible_ids
        assert second_id in visible_ids

        all_sessions = client.get("/api/sessions?include_archived=true").json()["sessions"]
        archived_rows = [row for row in all_sessions if row["id"] == first_id]
        assert archived_rows and archived_rows[0]["archived"] is True

        history = client.get(f"/api/sessions/{first_id}/history").json()["messages"]
        assert any(row["content"] == "keep this archived history" for row in history)

        restored = client.post(f"/api/sessions/{first_id}/restore")
        assert restored.status_code == 200
        assert restored.json()["ok"] is True
        restored_ids = {
            row["id"]
            for row in client.get("/api/sessions").json()["sessions"]
        }
        assert first_id in restored_ids
    finally:
        client.delete(f"/api/sessions/{first_id}")
        client.delete(f"/api/sessions/{second_id}")
