from __future__ import annotations

import logging
import time
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.gateway import server


class _Scheduler:
    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class _Commander:
    def __init__(self) -> None:
        self.include_debug_seen: bool | None = None

    async def handle_message(
        self,
        text: str,
        *,
        channel: str = "web",
        session_context: str = "",
        session_id: str | None = None,
        include_debug: bool = False,
    ) -> dict[str, Any]:
        self.include_debug_seen = include_debug
        return {
            "text": f"收到：{text}",
            "plan": {"intent": "chat", "tool": None},
            "task_run": None,
            "tool_calls": [{"name": "filesystem_read", "args": {"path": "/tmp/secret"}}],
            "iterations": 1,
            "elapsed_ms": 10,
            "run_id": "run-ws",
            "skill_hits": ["debug"],
        }


class _BoomCommander:
    async def handle_message(
        self,
        text: str,
        *,
        channel: str = "web",
        session_context: str = "",
        session_id: str | None = None,
        include_debug: bool = False,
    ) -> dict[str, Any]:
        raise RuntimeError("provider stack exploded")


class _Runtime:
    def __init__(self, root: Path) -> None:
        self.project_root = root
        self.data_dir = root / "data"
        self.started_at = time.time()
        self.scheduler = _Scheduler()
        self.llm_router = None
        self.commander = _Commander()
        self.logger = logging.getLogger("test-gateway-websocket")
        self.touches: list[str] = []
        self.events: list[tuple[str, dict[str, Any]]] = []

    def touch_activity(self, source: str = "user") -> None:
        self.touches.append(source)

    def emit(self, event: str, payload: dict[str, Any]) -> None:
        self.events.append((event, payload))


def test_websocket_response_uses_public_turn_result(monkeypatch, tmp_path):
    runtime = _Runtime(tmp_path)
    monkeypatch.setattr(server, "build_runtime", lambda **_kwargs: runtime)
    app = server.create_app(project_root=tmp_path, data_dir=tmp_path / "data")

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "system.connected"
            assert ws.receive_json()["type"] == "system.status"

            ws.send_json({"type": "chat.message", "payload": {"text": "你好"}})
            assert ws.receive_json()["type"] == "agent.thinking"
            response = ws.receive_json()

    assert response["type"] == "chat.response"
    payload = response["payload"]
    assert payload["text"] == "收到：你好"
    assert "iterations" not in payload
    assert "elapsed_ms" not in payload
    assert "tool_calls" not in payload
    assert "plan" not in payload
    assert "run_id" not in payload
    assert "skill_hits" not in payload
    assert runtime.touches == ["websocket"]
    assert runtime.commander.include_debug_seen is False


def test_websocket_turn_exception_returns_safe_response_and_failure_event(monkeypatch, tmp_path):
    runtime = _Runtime(tmp_path)
    runtime.commander = _BoomCommander()
    monkeypatch.setattr(server, "build_runtime", lambda **_kwargs: runtime)
    app = server.create_app(project_root=tmp_path, data_dir=tmp_path / "data")

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "system.connected"
            assert ws.receive_json()["type"] == "system.status"

            ws.send_json({"type": "chat.message", "payload": {"text": "跑一下检查"}})
            assert ws.receive_json()["type"] == "agent.thinking"
            response = ws.receive_json()

    assert response["type"] == "chat.response"
    payload = response["payload"]
    assert "执行中断" in payload["text"]
    assert "provider stack exploded" not in payload["text"]

    lines = (tmp_path / "data" / "failure_events.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["source"] == "turn_exception"
    assert "跑一下检查" in event["user_signal"]
    assert "provider stack exploded" in event["assistant_text"]
    assert runtime.events[-1][0] == "failure_event.recorded"
