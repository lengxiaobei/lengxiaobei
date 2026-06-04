"""Autonomy API.

This exposes the project-scoped autonomous learning, execution, verification,
and evolution loop.

Goal lifecycle statuses surfaced through this API:
    pending      — newly created, has not been picked for execution
    in_progress  — actively executing
    paused       — manually paused by user
    auto_paused  — paused by engine (typically stalled detection)
    completed    — successfully finished (gated on real productive impact)
    abandoned    — user gave up on the goal (kept for audit, NOT counted
                   as productive; distinct from "completed" which claims
                   success)

The distinction between `completed` and `abandoned` is critical for the
impact dashboard: a stalled goal forcefully marked complete pollutes the
productive_ticks metric.  Abandoning is the honest exit when a goal can't
be completed; the user can still create a refined goal in its place.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from backend.api.routes import runtime
from backend.autonomy.impact import goal_status_summary

router = APIRouter()


_ALLOWED_GOAL_FIELDS = {"title", "objective", "reference", "priority", "next_actions"}
_TERMINAL_STATUSES = ("completed", "abandoned")
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


def _find_goal(rt, goal_id: str) -> dict | None:
    goals = rt.autonomy.state.get("goals", [])
    return next((g for g in goals if g.get("id") == goal_id), None)


def _slugify(title: str) -> str:
    """Produce a stable id from a title — falls back to a uuid suffix."""
    base = _SLUG_RE.sub("-", (title or "").lower()).strip("-")[:60]
    if not base:
        base = "goal"
    return f"{base}-{uuid.uuid4().hex[:6]}"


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


# ── Goal CRUD (user-authored) ───────────────────────────────────


@router.post("/goals")
async def create_goal(payload: dict, rt=Depends(runtime)) -> dict:
    """Create a user-authored goal.

    Required: title, objective.  Optional: id (auto-slugged from title if
    missing), reference (defaults to "user"), priority (defaults to 100),
    next_actions (list).  Returns the created goal dict.
    """
    title = str(payload.get("title") or "").strip()
    objective = str(payload.get("objective") or "").strip()
    if not title:
        raise HTTPException(status_code=422, detail="title is required")
    if not objective:
        raise HTTPException(status_code=422, detail="objective is required")

    goals = rt.autonomy.state.setdefault("goals", [])
    raw_id = str(payload.get("id") or "").strip() or _slugify(title)
    if any(g.get("id") == raw_id for g in goals):
        raise HTTPException(status_code=409, detail=f"goal id already exists: {raw_id}")

    next_actions = payload.get("next_actions") or []
    if not isinstance(next_actions, list):
        raise HTTPException(status_code=422, detail="next_actions must be a list")

    goal = {
        "id": raw_id,
        "title": title,
        "reference": str(payload.get("reference") or "user"),
        "objective": objective,
        "priority": int(payload.get("priority") or 100),
        "status": "pending",
        "attempts": 0,
        "evidence": [],
        "next_actions": [str(s) for s in next_actions if str(s).strip()],
        "created_at": time.time(),
        "created_by": "user",
    }
    goals.append(goal)
    rt.autonomy._save_state()
    return {"status": "created", "goal": goal}


@router.patch("/goals/{goal_id}")
async def update_goal(goal_id: str, payload: dict, rt=Depends(runtime)) -> dict:
    """Edit goal fields (title / objective / reference / priority / next_actions).

    Status is not editable here — use the dedicated complete/abandon/pause/
    resume endpoints, each of which has its own semantics & evidence trail.
    """
    target = _find_goal(rt, goal_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"goal not found: {goal_id}")

    unknown = set(payload.keys()) - _ALLOWED_GOAL_FIELDS
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"cannot edit fields {sorted(unknown)} via PATCH "
                   f"(use complete/abandon/pause/resume for status)",
        )

    if "title" in payload:
        new_title = str(payload["title"]).strip()
        if not new_title:
            raise HTTPException(status_code=422, detail="title cannot be empty")
        target["title"] = new_title
    if "objective" in payload:
        new_obj = str(payload["objective"]).strip()
        if not new_obj:
            raise HTTPException(status_code=422, detail="objective cannot be empty")
        target["objective"] = new_obj
    if "reference" in payload:
        target["reference"] = str(payload["reference"])
    if "priority" in payload:
        target["priority"] = int(payload["priority"])
    if "next_actions" in payload:
        actions = payload["next_actions"]
        if not isinstance(actions, list):
            raise HTTPException(status_code=422, detail="next_actions must be a list")
        target["next_actions"] = [str(s) for s in actions if str(s).strip()]

    target["updated_at"] = time.time()
    rt.autonomy._save_state()
    return {"status": "updated", "goal": target}


@router.delete("/goals/{goal_id}")
async def delete_goal(goal_id: str, rt=Depends(runtime)) -> dict:
    """Hard-delete a goal.

    Most of the time you want `abandon` instead — that preserves the
    evidence trail for audit. Delete is for goals created in error.
    """
    goals = rt.autonomy.state.get("goals", [])
    before = len(goals)
    rt.autonomy.state["goals"] = [g for g in goals if g.get("id") != goal_id]
    if len(rt.autonomy.state["goals"]) == before:
        raise HTTPException(status_code=404, detail=f"goal not found: {goal_id}")
    rt.autonomy._save_state()
    return {"status": "deleted", "goal": goal_id}


# ── Goal lifecycle transitions ─────────────────────────────────


def _impact_for(goal: dict) -> dict[str, Any]:
    """Roll up impact for a goal — accepts a state dict, not a dataclass."""
    return goal_status_summary(goal)


@router.post("/goals/{goal_id}/complete")
async def complete_goal(goal_id: str, payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Mark a goal as completed.

    Requires evidence of productive work: at least one tick with real
    code changes / tests / features.  Without that, refuses with a 422
    pointing the user at `/abandon` instead.

    Pass `{"force": true}` to bypass the gate (audit trail records the
    override so honesty about completion-without-impact stays visible).
    """
    payload = payload or {}
    target = _find_goal(rt, goal_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"goal not found: {goal_id}")

    summary = _impact_for(target)
    productive = summary.get("productive_ticks", 0)
    real_changes = summary.get("real_code_changes", 0)
    forced = bool(payload.get("force"))

    if not forced and productive == 0 and real_changes == 0:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "no productive evidence",
                "message": "This goal has 0 productive ticks and 0 real code changes. "
                           "Mark it `abandoned` if you're giving up, or "
                           "POST {\"force\": true} to override (recorded in audit).",
                "impact_summary": summary,
                "abandon_path": f"/api/autonomy/goals/{goal_id}/abandon",
            },
        )

    target["status"] = "completed"
    target["completed_at"] = time.time()
    target.setdefault("evidence", []).append({
        "ts": time.time(),
        "source": "manual",
        "signal": "complete",
        "reason": str(payload.get("reason") or "Manually marked complete via API"),
        "forced": forced,
        "impact_at_completion": summary,
    })
    rt.autonomy._save_state()
    return {"status": "completed", "goal": goal_id, "forced": forced, "impact_summary": summary}


@router.post("/goals/{goal_id}/abandon")
async def abandon_goal(goal_id: str, payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Mark a goal as abandoned — the honest exit for goals that can't
    be completed.  Abandoned goals are preserved (evidence + reason) but
    skipped by the tick loop and excluded from impact / stalled counts.

    Pass `{"reason": "..."}` to record why.  Strongly recommended for
    audit clarity.
    """
    payload = payload or {}
    target = _find_goal(rt, goal_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"goal not found: {goal_id}")

    reason = str(payload.get("reason") or "").strip() or "abandoned via API (no reason given)"
    summary = _impact_for(target)
    target["status"] = "abandoned"
    target["abandoned_at"] = time.time()
    target.setdefault("evidence", []).append({
        "ts": time.time(),
        "source": "manual",
        "signal": "abandon",
        "reason": reason,
        "impact_at_abandon": summary,
    })
    rt.autonomy._save_state()
    return {"status": "abandoned", "goal": goal_id, "reason": reason, "impact_summary": summary}


@router.post("/goals/{goal_id}/pause")
async def pause_goal(goal_id: str, rt=Depends(runtime)) -> dict:
    """Pause a single goal without affecting others."""
    target = _find_goal(rt, goal_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"goal not found: {goal_id}")
    if target.get("status") in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"cannot pause a {target.get('status')} goal",
        )
    target["status"] = "paused"
    rt.autonomy._save_state()
    return {"status": "paused", "goal": goal_id}


@router.post("/goals/{goal_id}/resume")
async def resume_goal(goal_id: str, rt=Depends(runtime)) -> dict:
    """Resume a paused or auto_paused goal."""
    target = _find_goal(rt, goal_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"goal not found: {goal_id}")
    if target.get("status") in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"cannot resume a {target.get('status')} goal — create a new one",
        )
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
