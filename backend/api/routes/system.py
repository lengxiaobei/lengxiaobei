"""System status API for LengXiaobei native runtime capabilities."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends

from backend.config import get_settings
from backend.api.routes import runtime
from backend.api.routes.llm_router import public_router_status

router = APIRouter()

async def _build_status(rt) -> dict:
    """Build system status dict from runtime. Reusable by WebSocket and HTTP handlers."""
    settings = get_settings()
    router_status = public_router_status(rt.llm_router.get_status()) if rt.llm_router else {}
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
            "healthy": provider_status.get("healthy", False),
            "usable": provider_status.get("usable", False),
        },
    }


@router.get("/status")
async def status(rt=Depends(runtime)) -> dict:
    return await _build_status(rt)
