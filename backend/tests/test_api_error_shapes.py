"""HTTP error shape tests — every consumer-facing API should return
either 2xx with structured body, 4xx with detail, or 404; never 5xx."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.api.routes import runtime
from backend.gateway.server import create_app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("api-error-root")
    app = create_app(project_root=root, data_dir=root / "data")
    with TestClient(app) as c:
        yield c


def test_internal_routes_are_hidden_by_default(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "user_crons.json").write_text(
        json.dumps([
            {
                "id": "hidden-cron",
                "name": "hidden cron",
                "prompt": "noop",
                "interval_seconds": 86400,
                "enabled": True,
            }
        ]),
        encoding="utf-8",
    )
    app = create_app(project_root=tmp_path, data_dir=tmp_path / "data")
    with TestClient(app) as c:
        assert not hasattr(app.state.runtime, "autonomy")
        assert not hasattr(app.state.runtime, "task_runner")
        assert app.state.runtime.scheduler.has_job("autonomy-v2-tick") is False
        assert app.state.runtime.scheduler.has_job("user-cron-hidden-cron") is False
        assert c.get("/api/skills/does-not-exist-12345").status_code == 404
        assert c.get("/api/crons").status_code == 404
        assert c.post("/api/system/tools/system_status", json={"args": {}}).status_code == 404
        assert c.post("/api/system/reflect", json={"topic": "system"}).status_code == 404
        assert c.get("/api/system/burn").status_code == 404
        api_index = c.get("/api").json()
        assert "internal_apis_enabled" not in api_index
        assert "/api/skills" not in api_index["routes"]
        assert "/api/system/tools/{name}" not in api_index["routes"]
        assert "/api/conversations" in api_index["routes"]


def test_internal_routes_have_no_runtime_flag_to_expand_product_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_INTERNAL_APIS", "1")
    app = create_app(project_root=tmp_path, data_dir=tmp_path / "data")
    with TestClient(app) as c:
        assert not hasattr(app.state.runtime, "autonomy")
        assert not hasattr(app.state.runtime, "task_runner")
        api_index = c.get("/api").json()
        assert "internal_apis_enabled" not in api_index
        assert "/api/autonomy" not in api_index["routes"]
        assert "/api/autonomy/v2" not in api_index["routes"]
        assert c.get("/api/autonomy/status").status_code == 404
        assert c.get("/api/autonomy/v2/stats").status_code == 404


def test_legacy_status_alias_removed(client):
    assert client.get("/api/status").status_code == 404


def test_health_response_uses_product_terms(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "lengxiaobei-local-agent"
    raw = response.text.lower()
    assert "openclaw" not in raw
    assert "hermes" not in raw
    assert "openhuman" not in raw


def test_system_status_hides_model_debug_fields(client):
    response = client.get("/api/system/status")
    assert response.status_code == 200
    body = response.json()
    model = body.get("model") or {}

    assert "provider" in model
    assert "model" in model
    assert "models" in model
    assert "usable" in model
    assert "project_root" not in body
    assert "data_dir" not in body
    assert "base_url" not in model
    assert "api_key_configured" not in model
    assert "fail_count" not in model
    assert "last_error" not in model
    assert "last_error_reason" not in model
    assert "fallback" not in model


def test_llm_status_hides_provider_debug_fields(client):
    response = client.get("/api/llm/status")
    assert response.status_code == 200
    providers = response.json().get("providers") or {}
    assert providers
    for provider in providers.values():
        assert "models" in provider
        assert "usable" in provider
        assert "healthy" in provider
        assert "base_url" not in provider
        assert "credential_configured" not in provider
        assert "fail_count" not in provider
        assert "last_error" not in provider
        assert "last_error_reason" not in provider
        assert "priority" not in provider


def test_llm_health_check_hides_provider_debug_fields(client):
    class FakeRouter:
        async def health_check(self, provider=None):
            return {
                "minimax": {
                    "healthy": False,
                    "usable": False,
                    "status": "failed",
                    "reason": "auth",
                    "error": "401 Invalid API Key",
                }
            }

    client.app.dependency_overrides[runtime] = lambda: SimpleNamespace(llm_router=FakeRouter())
    try:
        response = client.post("/api/llm/health-check")
    finally:
        client.app.dependency_overrides.pop(runtime, None)

    assert response.status_code == 200
    body = response.json()
    provider = body["results"]["minimax"]
    assert provider == {"healthy": False, "usable": False, "status": "unavailable"}
    raw = response.text
    assert "Invalid API Key" not in raw
    assert "401" not in raw
    assert "auth" not in raw
    assert "reason" not in provider
    assert "error" not in provider


def test_llm_unavailable_responses_hide_internal_component_name(client):
    client.app.dependency_overrides[runtime] = lambda: SimpleNamespace(llm_router=None)
    try:
        status = client.get("/api/llm/status")
        health = client.post("/api/llm/health-check")
        select = client.post("/api/llm/select", json={"provider": "minimax", "model": "x"})
    finally:
        client.app.dependency_overrides.pop(runtime, None)

    for response in (status, health, select):
        assert response.status_code == 200
        assert response.json() == {"error": "模型服务暂不可用"}
        raw = response.text.lower()
        assert "llm router" not in raw
        assert "provider" not in raw
        assert "not available" not in raw


def test_llm_select_errors_hide_router_details(client):
    class FakeRouter:
        def select_primary(self, provider, model=None):
            if provider == "missing":
                raise ValueError("unknown provider: missing")
            raise RuntimeError("provider is not usable: minimax")

    client.app.dependency_overrides[runtime] = lambda: SimpleNamespace(llm_router=FakeRouter())
    try:
        unknown = client.post("/api/llm/select", json={"provider": "missing", "model": "x"})
        unusable = client.post("/api/llm/select", json={"provider": "minimax", "model": "x"})
    finally:
        client.app.dependency_overrides.pop(runtime, None)

    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "没有找到这个模型"
    assert unusable.status_code == 409
    assert unusable.json()["detail"] == "这个模型当前不可用，请先完成模型检查"
    raw = f"{unknown.text}\n{unusable.text}".lower()
    assert "unknown provider" not in raw
    assert "provider is not usable" not in raw
    assert "llm router" not in raw


def test_llm_raw_test_endpoint_is_not_product_api(client):
    response = client.post("/api/llm/test", json={"prompt": "say hi"})
    assert response.status_code == 404


def test_llm_providers_alias_is_not_product_api(client):
    response = client.get("/api/llm/providers")
    assert response.status_code == 404


def test_profile_line_edit_endpoints_are_not_product_api(client):
    assert client.get("/api/profile/user").status_code == 405
    assert client.post("/api/profile/user", json={"content": "one line"}).status_code == 405
    assert client.patch("/api/profile/user", json={"old": "a", "new": "b"}).status_code == 405
    assert client.delete("/api/profile/user/line?substring=a").status_code == 404


def test_memory_curator_step_endpoints_are_not_product_api(client):
    assert client.post("/api/memory/curator/consolidate").status_code == 404
    assert client.post("/api/memory/curator/decay").status_code == 404
    assert client.post("/api/memory/curator/prune").status_code == 404
    assert client.get("/api/memory/curator/archived").status_code == 404


def test_session_direct_message_append_is_not_product_api(client):
    response = client.post(
        "/api/sessions/example-session/messages",
        json={"role": "user", "content": "bypass"},
    )
    assert response.status_code == 404


def test_session_detail_endpoint_is_not_product_api(client):
    response = client.get("/api/sessions/example-session")
    assert response.status_code == 405


def test_sessions_unavailable_response_hides_internal_component_name(client):
    client.app.dependency_overrides[runtime] = lambda: SimpleNamespace(session_manager=None)
    try:
        create = client.post("/api/sessions", json={"name": "x"})
        stats = client.get("/api/sessions/stats/overview")
        rename = client.patch("/api/sessions/missing", json={"name": "new"})
    finally:
        client.app.dependency_overrides.pop(runtime, None)

    assert create.status_code == 200
    assert create.json() == {"ok": False, "error": "会话服务暂不可用"}
    assert "session manager" not in create.text.lower()
    assert stats.status_code == 200
    assert stats.json()["active_session"] is None
    assert "session manager" not in stats.text.lower()
    assert rename.status_code == 503
    assert "会话服务暂不可用" in rename.text
    assert "session manager" not in rename.text.lower()


def test_profile_unavailable_response_hides_internal_component_name(client):
    client.app.dependency_overrides[runtime] = lambda: SimpleNamespace()
    try:
        response = client.get("/api/profile")
    finally:
        client.app.dependency_overrides.pop(runtime, None)

    assert response.status_code == 503
    assert "个人档案服务暂不可用" in response.text
    raw = response.text.lower()
    assert "user profile manager" not in raw
    assert "not available" not in raw


def test_memory_search_post_alias_is_not_product_api(client):
    response = client.post("/api/memory/search", json={"query": "hello"})
    assert response.status_code == 405


def test_memory_reindex_is_not_product_api(client):
    response = client.post("/api/memory/reindex")
    assert response.status_code == 405


def test_memory_root_get_recent_alias_is_not_product_api(client):
    response = client.get("/api/memory")
    assert response.status_code == 405


def test_chat_empty_message_returns_422(client):
    """Empty message is rejected by pydantic with a 422, not a 500."""
    r = client.post("/api/conversations", json={"message": ""})
    assert r.status_code == 422


def test_unknown_memory_node_returns_404_not_405(client):
    """Regression: GET /api/memory/{id} on a missing id used to 405
    because no GET handler was registered.  Now 404 with detail."""
    r = client.get("/api/memory/does-not-exist-12345")
    assert r.status_code == 404
    assert "not found" in r.json().get("detail", "").lower()


def test_skill_view_missing_returns_404(client):
    r = client.get("/api/skills/does-not-exist-12345")
    assert r.status_code == 404


def test_legacy_skill_export_route_removed(client):
    r = client.get("/api/skills/legacy/does-not-exist/export")
    assert r.status_code == 404
    assert "legacy skill" not in r.text.lower()


def test_session_history_unknown_returns_empty(client):
    """Unknown session returns empty message list, not 500."""
    r = client.get("/api/sessions/unknown_session_id/history")
    assert r.status_code == 200
    assert r.json().get("messages") == []
