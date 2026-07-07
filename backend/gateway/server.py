"""FastAPI gateway for the YourAgent refactor.

参考来源：
- OpenClaw：Gateway 统一 HTTP/WebSocket/外部渠道入口，再交给 Commander/Dispatcher。
- OpenHuman：Gateway 启动时挂载长期记忆树、向量检索、图谱和同步管理器。
- Hermes：Gateway 挂载 reflector 和 SKILL.md playbook library，形成可追踪执行边界。
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from backend.api.routes import conversations, local_actions, memory, llm_router, profile, sessions, system
from backend.config import get_settings
from backend.core.runtime_factory import build_runtime
from backend.core.turn_result import public_turn_result


def _flag_on(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def create_app(
    include_internal_apis: bool | None = None,
    *,
    project_root: Path | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    """Create the canonical ASGI app, following OpenClaw's gateway boundary."""
    internal_apis_enabled = (
        _flag_on("ENABLE_INTERNAL_APIS")
        if include_internal_apis is None
        else include_internal_apis
    )
    runtime = build_runtime(
        project_root=project_root,
        data_dir=data_dir,
        enable_internal_runtime=internal_apis_enabled,
    )
    settings = get_settings()
    app = FastAPI(
        title="LengXiaobei YourAgent Gateway",
        description="Local-first autonomous agent gateway inspired by OpenClaw, Hermes, and OpenHuman.",
        version="3.1.0",
    )
    app.state.runtime = runtime

    @app.on_event("startup")
    async def _start_scheduler() -> None:
        runtime.scheduler.start()
        # Initialize MCP connections and register discovered tools
        if runtime.mcp_manager:
            try:
                from backend.tools.mcp_client import init_mcp
                from backend.core.runtime_factory import _register_mcp_tools
                await init_mcp()
                _register_mcp_tools(runtime.mcp_manager, runtime.tools)
                runtime.logger.info("MCP tools registered: %d", len(runtime.mcp_manager.get_tools()))
            except Exception as exc:
                runtime.logger.warning("Failed to initialize MCP connections on startup: %s", exc, exc_info=True)
        # User crons are an internal/debug surface until there is a complete
        # foreground UX for scheduling, reviewing, and canceling background work.
        if internal_apis_enabled or _flag_on("ENABLE_USER_CRONS"):
            try:
                from backend.cron.user_cron import load_and_schedule
                from backend.tools.builtin.send_message import send_message as builtin_send
                count = load_and_schedule(runtime.scheduler, runtime.commander, builtin_send, runtime.project_root)
                runtime.logger.info("User crons registered: %d", count)
            except Exception as exc:
                runtime.logger.warning("Failed to register user crons: %s", exc, exc_info=True)
        else:
            runtime.logger.info("User crons disabled (set ENABLE_USER_CRONS=1 to enable)")

    @app.on_event("shutdown")
    async def _stop_scheduler() -> None:
        runtime.scheduler.stop()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.backend_cors_origins or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(system.router, prefix="/api/system", tags=["system"])
    app.include_router(conversations.router, prefix="/api/conversations", tags=["conversations"])
    app.include_router(memory.router, prefix="/api/memory", tags=["memory"])
    app.include_router(sessions.router, prefix="/api/sessions", tags=["sessions"])
    app.include_router(llm_router.router, prefix="/api/llm", tags=["llm-router"])
    app.include_router(local_actions.router, prefix="/api/local-actions", tags=["local-actions"])
    app.include_router(profile.router, prefix="/api/profile", tags=["profile"])

    if internal_apis_enabled:
        from backend.api.routes import (
            autonomy_v2,
            crons,
            skills,
            trace,
        )

        app.include_router(system.internal_router, prefix="/api/system", tags=["system-internal"])
        app.include_router(skills.router, prefix="/api/skills", tags=["skills"])
        app.include_router(autonomy_v2.router, prefix="/api/autonomy/v2", tags=["autonomy-v2"])
        app.include_router(trace.router, prefix="/api/trace", tags=["trace"])
        app.include_router(crons.router, prefix="/api/crons", tags=["crons"])

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "lengxiaobei-youragent-gateway",
            "message": "LengXiaobei backend is running. Open /docs for API docs or start the frontend at http://127.0.0.1:5173.",
            "docs": "/docs",
            "health": "/api/health",
            "system_status": "/api/system/status",
            "frontend_dev": "http://127.0.0.1:5173",
        }

    @app.get("/api")
    async def api_index() -> dict[str, Any]:
        routes = [
            "/api/health",
            "/api/system/status",
            "/api/conversations",
            "/api/memory",
            "/api/sessions",
            "/api/llm",
            "/api/local-actions",
            "/api/profile",
        ]
        if internal_apis_enabled:
            routes.extend([
                "/api/skills",
                "/api/system/events",
                "/api/system/capabilities",
                "/api/system/execution-monitor",
                "/api/system/tools/{name}",
                "/api/system/scheduler",
                "/api/autonomy/v2",
                "/api/trace",
                "/api/crons",
            ])
        return {
            "status": "ok",
            "internal_apis_enabled": internal_apis_enabled,
            "routes": routes,
        }

    @app.get("/api/status")
    async def legacy_status() -> dict[str, Any]:
        return {
            "status": "running",
            "uptime_seconds": round(time.time() - runtime.started_at, 3),
            "service": "lengxiaobei-youragent-gateway",
            "note": "Use /api/system/status for the canonical status endpoint.",
        }

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "healthy",
            "service": "lengxiaobei-youragent-gateway",
            "uptime_seconds": round(time.time() - runtime.started_at, 3),
            "components": {"gateway": "OpenClaw-inspired", "memory": "OpenHuman-inspired", "reflection": "Hermes-inspired"},
        }

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        """WebSocket channel,参考 OpenClaw 多渠道接入。"""
        try:
            await ws.accept()
            await ws.send_json({"type": "system.connected", "payload": {"status": "connected"}})
            # Push initial system status so the frontend doesn't need to poll.
            # Browser reloads can disconnect between accept() and the first send;
            # keep that in the normal WebSocketDisconnect path instead of logging
            # a noisy ASGI exception.
            from backend.api.routes.system import _build_status
            status = await _build_status(runtime)
            await ws.send_json({"type": "system.status", "payload": status})

            while True:
                raw = await ws.receive_text()
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    message = {"type": "chat.message", "payload": {"text": raw}}
                if message.get("type") == "ping":
                    await ws.send_json({"type": "pong", "payload": {"ts": time.time()}})
                    continue
                text = str((message.get("payload") or {}).get("text") or "").strip()
                if not text:
                    await ws.send_json({"type": "error", "payload": {"message": "empty message"}})
                    continue
                runtime.touch_activity(source="websocket")
                runtime.emit("agent.thinking", {"text": "planning", "channel": "websocket"})
                await ws.send_json({"type": "agent.thinking", "payload": {"text": "planning"}})
                # Route through Commander for proper intent detection
                # (was bypassing Commander → agent_loop directly, causing mismatched replies)
                result = await runtime.commander.handle_message(text, channel="websocket")
                reply_text = result.get("text", "")
                tool_calls = result.get("tool_calls") or []
                await ws.send_json(
                    {
                        "type": "chat.response",
                        "payload": public_turn_result(
                            {**result, "text": reply_text, "tool_calls": tool_calls},
                            default_text="",
                        ),
                    }
                )
        except WebSocketDisconnect:
            runtime.logger.info("websocket disconnected")
        except Exception as exc:
            runtime.logger.exception("websocket failed: %s", exc)
            with contextlib.suppress(Exception):
                await ws.close(code=1011)
    return app


if __name__ == "__main__":
    import uvicorn
    settings = get_settings()
    uvicorn.run("backend.main:app", host=settings.backend_host, port=settings.backend_port, reload=True)
