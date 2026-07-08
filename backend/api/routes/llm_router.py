"""Model provider management API for the web UI."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.routes import runtime

router = APIRouter()

_MODEL_SERVICE_UNAVAILABLE = "模型服务暂不可用"


def public_router_status(status: dict) -> dict:
    """Project provider status down to fields the product UI needs."""

    providers = status.get("providers") if isinstance(status, dict) else {}
    public_providers = {}
    if isinstance(providers, dict):
        for name, provider in providers.items():
            if not isinstance(provider, dict):
                continue
            public_providers[name] = {
                "healthy": bool(provider.get("healthy")),
                "usable": bool(provider.get("usable")),
                "models": list(provider.get("models") or []),
            }
    return {
        "primary": status.get("primary") if isinstance(status, dict) else None,
        "providers": public_providers,
    }


def public_health_check_results(results: dict) -> dict:
    """Project model probe results to product-safe availability fields."""

    public_results = {}
    if not isinstance(results, dict):
        return public_results
    for name, result in results.items():
        if not isinstance(result, dict):
            continue
        public_results[name] = {
            "healthy": bool(result.get("healthy")),
            "usable": bool(result.get("usable")),
            "status": "ok" if result.get("status") == "ok" else "unavailable",
        }
    return public_results


@router.get("/status")
async def router_status(rt=Depends(runtime)) -> dict:
    """Get LLM router status including all providers and their health."""
    if not rt.llm_router:
        return {"error": _MODEL_SERVICE_UNAVAILABLE}
    return public_router_status(rt.llm_router.get_status())


@router.post("/health-check")
async def health_check(provider: str | None = None, rt=Depends(runtime)) -> dict:
    """Run health check on a specific or all providers."""
    if not rt.llm_router:
        return {"error": _MODEL_SERVICE_UNAVAILABLE}
    results = await rt.llm_router.health_check(provider)
    return {"results": public_health_check_results(results)}


class LLMSelectRequest(BaseModel):
    provider: str
    model: str | None = None


@router.post("/select")
async def select_provider(payload: LLMSelectRequest, rt=Depends(runtime)) -> dict:
    """Switch the active provider/model, but only after it is verified usable."""
    if not rt.llm_router:
        return {"error": _MODEL_SERVICE_UNAVAILABLE}
    try:
        return rt.llm_router.select_primary(payload.provider, payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="没有找到这个模型") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail="这个模型当前不可用，请先完成模型检查") from exc
