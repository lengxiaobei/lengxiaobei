"""Autonomy API.

This exposes the project-scoped autonomous learning, execution, verification,
and evolution loop.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends

from backend.api.routes import runtime

router = APIRouter()


@router.get("/status")
async def status(rt=Depends(runtime)) -> dict:
    return rt.autonomy.status()


@router.post("/tick")
async def tick(payload: dict | None = None, rt=Depends(runtime)) -> dict:
    payload = payload or {}
    return await rt.autonomy.tick(
        str(payload.get("reason") or "manual"),
        force=bool(payload.get("force", True)),
        expensive_checks=bool(payload.get("expensive_checks", False)),
    )


@router.get("/audit")
async def audit(limit: int = 100, rt=Depends(runtime)) -> dict:
    return {"items": rt.autonomy.audit.recent(limit=limit)}


@router.post("/pause")
async def pause(rt=Depends(runtime)) -> dict:
    """Pause the autonomous learning/execution loop.

    The scheduler will skip autonomy ticks until resumed. Pending and
    in-progress goals are preserved.
    """
    rt.autonomy.state["paused"] = True
    rt.autonomy.state["paused_at"] = time.time()
    rt.autonomy._save_state()
    return {"status": "paused", "paused_at": rt.autonomy.state["paused_at"]}


@router.post("/resume")
async def resume(rt=Depends(runtime)) -> dict:
    """Resume the autonomous learning/execution loop after a pause."""
    rt.autonomy.state["paused"] = False
    rt.autonomy.state["paused_at"] = None
    rt.autonomy._save_state()
    return {"status": "resumed"}


@router.post("/goals/{goal_id}/complete")
async def complete_goal(goal_id: str, rt=Depends(runtime)) -> dict:
    """Mark a goal as completed (manual override)."""
    goals = rt.autonomy.state.get("goals", [])
    target = next((g for g in goals if g.get("id") == goal_id), None)
    if not target:
        return {"error": f"goal not found: {goal_id}"}
    target["status"] = "completed"
    target["completed_at"] = time.time()
    target.setdefault("evidence", []).append({
        "ts": time.time(),
        "source": "manual",
        "signal": "complete",
        "reason": "Manually marked complete via API",
    })
    rt.autonomy._save_state()
    return {"status": "completed", "goal": goal_id}


@router.post("/goals/{goal_id}/pause")
async def pause_goal(goal_id: str, rt=Depends(runtime)) -> dict:
    """Pause a single goal without affecting others."""
    goals = rt.autonomy.state.get("goals", [])
    target = next((g for g in goals if g.get("id") == goal_id), None)
    if not target:
        return {"error": f"goal not found: {goal_id}"}
    target["status"] = "paused"
    rt.autonomy._save_state()
    return {"status": "paused", "goal": goal_id}


@router.post("/goals/{goal_id}/resume")
async def resume_goal(goal_id: str, rt=Depends(runtime)) -> dict:
    """Resume a paused goal."""
    goals = rt.autonomy.state.get("goals", [])
    target = next((g for g in goals if g.get("id") == goal_id), None)
    if not target:
        return {"error": f"goal not found: {goal_id}"}
    target["status"] = "in_progress"
    rt.autonomy._save_state()
    return {"status": "in_progress", "goal": goal_id}


@router.post("/reset-budget")
async def reset_budget(rt=Depends(runtime)) -> dict:
    """Reset the daily budget counter (used when over budget and user wants to continue)."""
    rt.autonomy.state["daily_budget_used"] = 0
    rt.autonomy.state["daily_reset_at"] = time.time()
    rt.autonomy._save_state()
    return {"status": "reset", "daily_budget_used": 0}
