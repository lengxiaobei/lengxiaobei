"""Skill review API.

参考来源：Hermes 的技能生成、存储、审核、执行和成功率评估流程。
Phase 4: 增加成功率统计、自动降权、失败模式库。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.api.routes import runtime
from backend.api.schemas import SkillDraftInput, SkillReviewInput
from backend.evolution.skill_gen import draft_skill

router = APIRouter()


@router.get("")
async def list_skills(
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
    rt=Depends(runtime),
) -> dict:
    """List skills with success rate stats.

    Returns ``{items, total, limit, offset}`` to match the rest of the
    memory / autonomy API shape.  ``total`` lets the frontend show
    "showing N of M" and decide whether to paginate.
    """
    all_items = rt.skill_store.list_with_stats(status=status)
    total = len(all_items)
    page = all_items[offset:offset + limit]
    return {"items": page, "total": total, "limit": limit, "offset": offset}


@router.get("/{name}/stats")
async def get_skill_stats(name: str, rt=Depends(runtime)) -> dict:
    """Get detailed skill stats including success rate."""
    stats = rt.skill_store.get_stats(name)
    if not stats:
        return {"error": "skill not found"}
    return {"skill": stats}


@router.post("/draft")
async def create_skill_draft(payload: SkillDraftInput, rt=Depends(runtime)) -> dict:
    steps = payload.steps
    if isinstance(steps, str):
        steps = [line.strip() for line in steps.splitlines() if line.strip()]
    skill = draft_skill(name=payload.name, trigger=payload.trigger, steps=list(steps))
    path = rt.skill_store.save(skill)
    return {"status": "pending", "path": str(path), "skill": skill}


@router.post("/{name}/approve")
async def approve_skill(name: str, payload: SkillReviewInput | None = None, rt=Depends(runtime)) -> dict:
    review = payload or SkillReviewInput()
    return {
        "skill": rt.skill_store.review(
            name,
            "approved",
            reviewer=review.reviewer,
            notes=review.notes,
            evidence=review.evidence,
            checks=review.checks,
            rollback_plan=review.rollback_plan,
        )
    }


@router.post("/{name}/reject")
async def reject_skill(name: str, payload: SkillReviewInput | None = None, rt=Depends(runtime)) -> dict:
    review = payload or SkillReviewInput()
    return {
        "skill": rt.skill_store.review(
            name,
            "rejected",
            reviewer=review.reviewer,
            notes=review.notes,
            evidence=review.evidence,
            checks=review.checks,
            rollback_plan=review.rollback_plan,
        )
    }


@router.post("/{name}/upgrade")
async def upgrade_skill_version(name: str, rt=Depends(runtime)) -> dict:
    """Increment skill version after successful use."""
    new_version = rt.skill_store.upgrade_version(name)
    return {"name": name, "version": new_version}


@router.post("/auto-demote")
async def auto_demote_skills(
    min_uses: int = 5,
    min_success_rate: float = 30.0,
    rt=Depends(runtime),
) -> dict:
    """Auto-demote skills with low success rate."""
    demoted = rt.skill_store.auto_demote(min_uses=min_uses, min_success_rate=min_success_rate)
    return {"demoted": demoted, "count": len(demoted)}


@router.get("/failure-patterns")
async def list_failure_patterns(
    tool: str | None = None,
    min_occurrences: int = 2,
    rt=Depends(runtime),
) -> dict:
    """List failure patterns for learning."""
    if not rt.sqlite:
        return {"items": [], "error": "sqlite not available"}
    patterns = rt.sqlite.get_failure_patterns(tool=tool, min_occurrences=min_occurrences)
    return {"items": patterns}


@router.post("/failure-patterns/{pattern_id}/resolve")
async def resolve_failure_pattern(pattern_id: str, resolution: str = "", rt=Depends(runtime)) -> dict:
    """Mark a failure pattern as resolved."""
    if not rt.sqlite:
        return {"error": "sqlite not available"}
    rt.sqlite.resolve_failure_pattern(pattern_id, resolution)
    return {"status": "resolved", "pattern_id": pattern_id}


@router.post("/bulk-approve")
async def bulk_approve(rt=Depends(runtime)) -> dict:
    """Approve all pending skills at once (Hermes-style one-click cleanup).

    Only approves skills that pass the quality gate. Skills that fail the gate
    remain in the review queue.
    """
    pending = rt.skill_store.list(status="pending")
    if not pending:
        return {"approved": [], "skipped": [], "count": 0}

    approved = []
    skipped = []
    for skill in pending:
        name = skill.get("name")
        if not name:
            continue
        # Re-evaluate quality gate
        body = skill.get("body") or skill
        steps = body.get("steps") or []
        if not steps:
            skipped.append({"name": name, "reason": "no steps"})
            continue
        if hasattr(rt.autonomy, "_evaluate_skill_quality"):
            evaluation = rt.autonomy._evaluate_skill_quality({
                "name": name,
                "steps": steps,
                "description": body.get("description", ""),
                "trigger": body.get("trigger", ""),
            })
            if not evaluation.get("passed"):
                skipped.append({"name": name, "reason": evaluation.get("reason", "quality gate failed")})
                continue
        rt.skill_store.review(name=name, status="approved", reviewer="bulk-approve", notes="Bulk approved via Hermes-style cleanup")
        approved.append(name)

    return {"approved": approved, "skipped": skipped, "count": len(approved)}


@router.post("/auto-approve-all")
async def auto_approve_all(rt=Depends(runtime)) -> dict:
    """Force-approve ALL pending skills regardless of quality gate.

    Use only for full cleanup. Logs the action for audit.
    """
    pending = rt.skill_store.list(status="pending")
    approved = []
    for skill in pending:
        name = skill.get("name")
        if not name:
            continue
        rt.skill_store.review(name=name, status="approved", reviewer="auto-approve-all", notes="Force approved via auto-approve-all endpoint")
        approved.append(name)
    return {"approved": approved, "count": len(approved)}


@router.post("/{name}/execute")
async def execute_skill(name: str, payload: dict | None = None, rt=Depends(runtime)) -> dict:
    fn = rt.tools.get("skill_execute")
    if fn is None:
        return {"ok": False, "error": "skill_execute tool not registered"}
    import inspect
    result = fn(name=name, inputs=(payload or {}).get("inputs") or {})
    if inspect.isawaitable(result):
        result = await result
    return result
