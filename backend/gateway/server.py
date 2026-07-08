"""FastAPI gateway for the LengXiaobei local execution runtime."""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from backend.api.routes import conversations, local_actions, memory, llm_router, profile, sessions, system
from backend.config import get_settings
from backend.core.runtime_factory import build_runtime
from backend.core.turn_result import public_turn_result


def create_app(
    project_root: Path | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    """Create the canonical ASGI app for product HTTP and WebSocket traffic."""
    runtime = build_runtime(
        project_root=project_root,
        data_dir=data_dir,
    )
    settings = get_settings()
    app = FastAPI(
        title="LengXiaobei Local Agent Gateway",
        description="Local-first execution gateway for chat, memory, model status, and local actions.",
        version="3.1.0",
    )
    app.state.runtime = runtime

    @app.on_event("startup")
    async def _start_scheduler() -> None:
        runtime.scheduler.start()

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

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "lengxiaobei-local-agent",
            "message": "LengXiaobei backend is running. Start the frontend at http://127.0.0.1:5173.",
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
        return {
            "status": "ok",
            "routes": routes,
        }

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "healthy",
            "service": "lengxiaobei-local-agent",
            "uptime_seconds": round(time.time() - runtime.started_at, 3),
            "components": {"gateway": "ready", "memory": "ready", "failure_feedback": "ready"},
        }

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        """WebSocket channel for product chat traffic."""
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
                try:
                    result = await runtime.commander.handle_message(
                        text,
                        channel="websocket",
                        include_debug=False,
                    )
                except Exception as exc:  # noqa: BLE001
                    runtime.logger.exception("websocket turn failed: %s", exc)
                    conversations._record_turn_exception_event(
                        runtime,
                        exc=exc,
                        user_text=text,
                        session_id="",
                    )
                    result = {
                        "text": conversations._turn_exception_reply(),
                        "inline_answer": True,
                    }
                await ws.send_json(
                    {
                        "type": "chat.response",
                        "payload": public_turn_result(result, default_text=""),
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
