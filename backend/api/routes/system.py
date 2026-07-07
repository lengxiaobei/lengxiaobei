"""System status API for LengXiaobei native runtime capabilities."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends

from backend.config import get_settings
from backend.api.routes import runtime

router = APIRouter()
internal_router = APIRouter()


def _model_fallback_label(provider: str) -> str:
    normalized = provider.lower().replace("_", "-")
    if normalized == "ollama":
        return "ollama_local_fallback"
    if normalized in {"openai", "openai-compatible", "token-plan", "minimax", "minimax-cn"}:
        return "openai_compatible_fallback"
    return "explicit_adapter_error"


async def _build_status(rt) -> dict:
    """Build system status dict from runtime. Reusable by WebSocket and HTTP handlers."""
    settings = get_settings()
    router_status = rt.llm_router.get_status() if rt.llm_router else {}
    active_provider = router_status.get("primary") or settings.llm_provider
    provider_status = (router_status.get("providers") or {}).get(active_provider, {})
    provider_models = provider_status.get("models") or []
    active_model = provider_models[0] if provider_models else settings.llm_model
    return {
        "status": "running",
        "uptime_seconds": round(time.time() - rt.started_at, 3),
        "project_root": str(rt.project_root),
        "data_dir": str(rt.data_dir),
        "model": {
            "provider": active_provider,
            "model": active_model,
            "models": provider_models,
            "base_url": provider_status.get("base_url") or settings.llm_base_url,
            "api_key_configured": bool(settings.llm_api_key),
            "healthy": provider_status.get("healthy", False),
            "usable": provider_status.get("usable", False),
            "fail_count": provider_status.get("fail_count", 0),
            "last_error_reason": provider_status.get("last_error_reason", ""),
            "last_error": provider_status.get("last_error", ""),
            "fallback": _model_fallback_label(settings.llm_provider),
        },
    }


@router.get("/status")
async def status(rt=Depends(runtime)) -> dict:
    return await _build_status(rt)


@internal_router.get("/events")
async def events(limit: int = 100, rt=Depends(runtime)) -> dict:
    return {"items": [event.__dict__ for event in rt.events[-limit:]]}


@internal_router.get("/capabilities")
async def capabilities(rt=Depends(runtime)) -> dict:
    return {
        "items": [
            {"id": name, "owner": "lengxiaobei", "title": name, "description": "runtime tool", "enabled": True}
            for name in rt.tools.list()
        ]
    }


@internal_router.get("/execution-monitor")
async def execution_monitor(limit: int = 80, rt=Depends(runtime)) -> dict:
    """Aggregated execution monitor for LengXiaobei's own runtime."""
    events = [event.__dict__ for event in rt.events[-limit:]]
    task_counts = {}
    if rt.task_runner is not None:
        task_counts = rt.task_runner.store.counts()

    return {
        "status": "ok",
        "generated_at": time.time(),
        "tools": rt.tools.list(),
        "events": events,
        "task_runner": {"enabled": rt.task_runner is not None, "counts": task_counts},
        "alerts": [],
        "trend": [],
    }


@internal_router.post("/tools/{name}")
async def run_tool(name: str, payload: dict | None = None, rt=Depends(runtime)) -> dict:
    return await rt.dispatcher.dispatch(name, (payload or {}).get("args") or {})


@internal_router.get("/scheduler")
async def scheduler_status(rt=Depends(runtime)) -> dict:
    return rt.scheduler.describe()


@internal_router.post("/scheduler/{job_id}/run")
async def scheduler_run(job_id: str, rt=Depends(runtime)) -> dict:
    return await rt.scheduler.run_now(job_id)
