"""Model provider management API for the web UI."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.routes import runtime

router = APIRouter()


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
        return {"error": "LLM router not available"}
    return public_router_status(rt.llm_router.get_status())


@router.get("/providers")
async def list_providers(rt=Depends(runtime)) -> dict:
    """List all registered providers."""
    if not rt.llm_router:
        return {"providers": []}
    status = rt.llm_router.get_status()
    return {"providers": public_router_status(status).get("providers", {})}


@router.post("/health-check")
async def health_check(provider: str | None = None, rt=Depends(runtime)) -> dict:
    """Run health check on a specific or all providers."""
    if not rt.llm_router:
        return {"error": "LLM router not available"}
    results = await rt.llm_router.health_check(provider)
    return {"results": public_health_check_results(results)}


class LLMTestRequest(BaseModel):
    """JSON body for ``/api/llm/test``.

    Previously the route declared ``prompt`` as a primitive default, which
    FastAPI binds to the query string — so a curl ``-d '{"prompt": ...}'``
    silently fell back to the default ``"say hi"``.  Using a pydantic
    body model both fixes the binding bug and documents the contract.
    """
    prompt: str = "say hi"
    model: str | None = None
    max_tokens: int = 200


class LLMSelectRequest(BaseModel):
    provider: str
    model: str | None = None


@router.post("/test")
async def test_chat(
    payload: LLMTestRequest | None = None,
    prompt: str | None = None,
    model: str | None = None,
    rt=Depends(runtime),
) -> dict:
    """Test the LLM router with a real chat call.

    Accepts either a JSON body (preferred) or query params for backwards
    compatibility with the old call sites.  Query params win when both
    are supplied, since they're the more explicit signal.
    """
    if not rt.llm_router:
        return {"error": "LLM router not available"}
    body = payload or LLMTestRequest()
    effective_prompt = (prompt if prompt is not None else body.prompt) or "say hi"
    effective_model = model if model is not None else body.model
    result = await rt.llm_router.chat(
        messages=[{"role": "user", "content": effective_prompt}],
        model=effective_model,
        max_tokens=body.max_tokens,
    )
    return result


@router.post("/select")
async def select_provider(payload: LLMSelectRequest, rt=Depends(runtime)) -> dict:
    """Switch the active provider/model, but only after it is verified usable."""
    if not rt.llm_router:
        return {"error": "LLM router not available"}
    try:
        return rt.llm_router.select_primary(payload.provider, payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
