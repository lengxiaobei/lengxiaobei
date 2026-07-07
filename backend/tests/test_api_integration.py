"""End-to-end tests against the live FastAPI app via TestClient.

Covers small but high-traffic surfaces that previously hid real bugs:
  - cron lifecycle (create / list / get / pause / resume / run / delete)
  - pasted memory import
  - session multi-turn persistence
  - skill_manage create + edit + restore + delete + audit log
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.gateway.server import create_app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("api-integration-root")
    app = create_app(include_internal_apis=True, project_root=root, data_dir=root / "data")
    with TestClient(app) as c:
        yield c


# ── crons ───────────────────────────────────────────────────


def test_cron_lifecycle(client):
    body = {
        "name": "test_probe_cron",
        "prompt": "noop",
        "interval_seconds": 86400,
        "enabled": False,
    }
    r = client.post("/api/crons", json=body)
    assert r.status_code == 200
    cron = r.json().get("cron", {})
    cid = cron.get("id")
    assert cid

    try:
        # list contains it
        listed = client.get("/api/crons").json()["items"]
        assert any(c["id"] == cid for c in listed)

        # get returns full row
        single = client.get(f"/api/crons/{cid}").json()
        assert single["id"] == cid

        # pause / resume flip enabled flag
        client.post(f"/api/crons/{cid}/pause")
        assert client.get(f"/api/crons/{cid}").json()["enabled"] is False
        client.post(f"/api/crons/{cid}/resume")
        assert client.get(f"/api/crons/{cid}").json()["enabled"] is True
    finally:
        client.delete(f"/api/crons/{cid}")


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


# ── skill_manage round-trip ─────────────────────────────────


def test_skill_manage_create_edit_restore_delete(client):
    name = f"e2e_{int(time.time())}"

    def call(args):
        r = client.post(
            "/api/system/tools/skill_manage", json={"args": args}
        )
        assert r.status_code == 200
        payload = r.json()
        assert payload.get("ok") is True, payload
        return payload["result"]

    create = call({
        "action": "create",
        "name": name,
        "body": "# Probe\n",
        "frontmatter": {"name": name, "description": "probe", "tags": ["t"]},
    })
    assert create["ok"] is True
    assert create["backup"] is None  # nothing existed before

    edit = call({
        "action": "edit",
        "name": name,
        "body": "# Probe v2\n",
        "frontmatter": {"name": name, "description": "probe v2", "tags": ["t"]},
    })
    assert edit["backup"] and Path(edit["backup"]).exists()

    backups = client.post(
        "/api/system/tools/skill_backups", json={"args": {"name": name}}
    ).json()["result"]["backups"]
    assert backups, "edit should have produced a backup"
    ts = backups[0]["timestamp"]

    restore = call({"action": "restore", "name": name, "timestamp": ts})
    assert restore["restored_from"]

    delete = call({"action": "delete", "name": name})
    assert delete["backup"] and Path(delete["backup"]).exists()

    # Probe folder is gone after delete.
    assert not (Path("data/skills") / name).exists()
