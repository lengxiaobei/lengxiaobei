"""User profile + memory notes API — Hermes-parity dual-layer memory.

The agent already auto-injects the `user` and `memory` tiers into every
system prompt via `UserProfileManager.inject_into_prompt()`.  This API
exposes them so the user can read & edit those tiers directly from the
UI instead of relying on the agent to do it correctly mid-chat.

Two tiers, each with a character cap (matching Hermes):
  - user   : 1375 chars — who the user is, preferences, identity context
  - memory : 2200 chars — agent's notes about the environment & lessons

Operations:
  GET    /api/profile           → both tiers + injected text
  GET    /api/profile/{target}  → single tier raw text
  POST   /api/profile/{target}  → add a new line (auto-trims oldest on overflow)
  PUT    /api/profile/{target}  → replace the whole tier
  PATCH  /api/profile/{target}  → search-and-replace within the tier
  DELETE /api/profile/{target}  → clear the tier
  DELETE /api/profile/{target}/line — remove the line containing a substring
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.api.routes import runtime

router = APIRouter()

_TARGETS = ("user", "memory")


def _check_target(target: str) -> None:
    if target not in _TARGETS:
        raise HTTPException(status_code=422, detail=f"target must be one of {_TARGETS}")


def _profile(rt):
    """Locate UserProfileManager on the runtime, regardless of which
    attribute name the factory ends up using."""
    for attr in ("user_profile", "profile", "user_profile_manager"):
        m = getattr(rt, attr, None)
        if m is not None:
            return m
    raise HTTPException(status_code=503, detail="user profile manager not available")


@router.get("")
async def get_all(rt=Depends(runtime)) -> dict:
    p = _profile(rt)
    user = p.get_profile()
    mem = p.get_memory()
    return {
        "user": {"text": user, "chars": len(user), "limit": 1375},
        "memory": {"text": mem, "chars": len(mem), "limit": 2200},
        "injected_preview": p.inject_into_prompt(),
    }


@router.get("/{target}")
async def get_one(target: str, rt=Depends(runtime)) -> dict:
    _check_target(target)
    p = _profile(rt)
    text = p.get_profile() if target == "user" else p.get_memory()
    limit = 1375 if target == "user" else 2200
    return {"target": target, "text": text, "chars": len(text), "limit": limit}


@router.post("/{target}")
async def add_entry(target: str, payload: dict, rt=Depends(runtime)) -> dict:
    _check_target(target)
    content = str(payload.get("content") or "").strip()
    if not content:
        raise HTTPException(status_code=422, detail="content is required")
    return _profile(rt).add(target, content)


@router.put("/{target}")
async def replace_all(target: str, payload: dict, rt=Depends(runtime)) -> dict:
    """Replace the entire tier text — used by the UI's textarea save."""
    _check_target(target)
    text = str(payload.get("text") or "").strip()
    limit = 1375 if target == "user" else 2200
    if len(text) > limit:
        raise HTTPException(status_code=422, detail=f"text exceeds {limit}-char limit ({len(text)} > {limit})")
    p = _profile(rt)
    # The manager has no direct setter — but `clear` then `add` works,
    # and clear is idempotent.  We bypass the line-append behavior by
    # writing through the sqlite store directly.
    p.sqlite.set_user_profile(target, text)
    return {"target": target, "text": text, "chars": len(text)}


@router.patch("/{target}")
async def replace_substring(target: str, payload: dict, rt=Depends(runtime)) -> dict:
    _check_target(target)
    old = str(payload.get("old") or payload.get("old_text") or "")
    new = str(payload.get("new") or payload.get("new_text") or "")
    if not old:
        raise HTTPException(status_code=422, detail="old (substring to replace) is required")
    result = _profile(rt).replace(target, old, new)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.delete("/{target}")
async def clear(target: str, rt=Depends(runtime)) -> dict:
    _check_target(target)
    return _profile(rt).clear(target)


@router.delete("/{target}/line")
async def remove_line(target: str, substring: str, rt=Depends(runtime)) -> dict:
    """Remove the line(s) containing `substring` — query-param driven."""
    _check_target(target)
    if not substring.strip():
        raise HTTPException(status_code=422, detail="substring is required (query param)")
    result = _profile(rt).remove(target, substring)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result
