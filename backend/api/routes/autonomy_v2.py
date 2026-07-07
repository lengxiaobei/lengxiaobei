"""V2 Autonomy API — surface for the MicroTask runner.

Endpoints:

  GET  /api/autonomy/v2/tasks?status=...   list tasks (optionally filtered)
  POST /api/autonomy/v2/tasks              create a user-requested task
  GET  /api/autonomy/v2/tasks/{id}         single task detail
  GET  /api/autonomy/v2/tasks/{id}/review  review branch diff
  GET  /api/autonomy/v2/tasks/{id}/artifact review target file preview
  POST /api/autonomy/v2/discover           refresh the queue
  POST /api/autonomy/v2/tick               run one MicroTask attempt
  POST /api/autonomy/v2/tasks/{id}/retry   re-queue a quarantined task
  POST /api/autonomy/v2/tasks/{id}/spawn-next create first task from an action plan
  POST /api/autonomy/v2/tasks/{id}/split-small create a smaller follow-up task
  POST /api/autonomy/v2/tasks/{id}/accept  merge a reviewed task branch
  POST /api/autonomy/v2/tasks/{id}/dismiss close a review/retry task
  POST /api/autonomy/v2/tasks/bulk-dismiss close many parked tasks safely
  POST /api/autonomy/v2/tasks/reconcile-reviews repair stale review rows
  POST /api/autonomy/v2/tasks/reconcile-running repair stale running rows
  GET  /api/autonomy/v2/stats              cumulative runner stats
  GET  /api/autonomy/v2/failure-learning   failure class learning summary

The runner is a long-lived component (built once at startup) so the API
just calls into it.  If startup cannot wire the runner, these endpoints
return a graceful 503 instead of pretending the loop is available.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from backend.api.routes import runtime
from backend.autonomy.failure_event import (
    FailureEventJournal,
    FailureTaskOutcomeJournal,
    summarize_failure_learning,
)
from backend.autonomy.task_runner import TaskLifecycleError, snapshot_stats


router = APIRouter()


def _require_runner(rt) -> Any:
    runner = getattr(rt, "task_runner", None)
    if runner is None:
        raise HTTPException(
            status_code=503,
            detail="MicroTask runner is not configured on this runtime",
        )
    return runner


def _serialise_task(task, runner: Any | None = None) -> dict:
    d = task.to_dict()
    # Truncate test output for list views; full payload lives on detail.
    if d.get("last_test_output") and len(d["last_test_output"]) > 800:
        d["last_test_output"] = d["last_test_output"][:800] + "…"
    if runner is not None and d.get("status") == "pending_review":
        d["review_available"] = runner.worktree_manager.review_branch_available(
            d.get("branch_name")
        )
    return d


def _serialise_outcome(outcome, task: Any | None = None) -> dict:
    return {
        "task_id": outcome.task_id,
        "action": outcome.action,
        "detail": outcome.detail,
        "branch": outcome.branch,
        "sha": outcome.sha,
        "elapsed_ms": outcome.elapsed_ms,
        "test_status": (outcome.test_result.status if outcome.test_result else None),
        "diagnosis": _outcome_diagnosis(outcome, task),
    }


def _outcome_diagnosis(outcome, task: Any | None = None) -> dict:
    action = str(outcome.action or "")
    test_status = outcome.test_result.status if outcome.test_result else None
    output = str(getattr(task, "last_test_output", "") or "")
    detail = str(outcome.detail or "")
    evidence = _compact_failure_text(output or detail)

    if action == "passed":
        return {
            "summary": "验证通过，已进入待审核。",
            "next_action": "打开详情预览，满意后再采纳；这一步不会自动合并。",
            "can_retry": False,
            "can_split": False,
        }
    if action == "reverted":
        return {
            "summary": f"这轮没通过，已回退。{_human_failure_reason(evidence, test_status)}",
            "next_action": "可以重跑一次；如果连续失败，就把任务拆得更小或换一个更明确的目标文件。",
            "can_retry": True,
            "can_split": True,
        }
    if action == "quarantined":
        return {
            "summary": f"任务被隔离。{_human_failure_reason(evidence, test_status)}",
            "next_action": "先处理环境/依赖问题，或者把任务拆小后重新生成。",
            "can_retry": False,
            "can_split": True,
        }
    if action == "error":
        return {
            "summary": f"运行异常。{_human_failure_reason(evidence or detail, test_status)}",
            "next_action": "打开微任务详情看完整错误，再决定重跑或拆小。",
            "can_retry": True,
            "can_split": True,
        }
    return {
        "summary": evidence or detail or "任务状态已更新。",
        "next_action": "打开微任务详情查看下一步。",
        "can_retry": action in {"skipped"},
        "can_split": False,
    }


def _human_failure_reason(text: str, test_status: str | None = None) -> str:
    lower = (text or "").lower()
    if "patch generator produced no diff" in lower:
        return "原因：没有生成可应用的补丁。"
    if "apply→fail" in lower or "apply->fail" in lower:
        return f"原因：补丁应用失败，{_compact_failure_text(text, 140)}"
    if test_status == "failed" or "test→failed" in lower or "test->failed" in lower:
        return f"原因：验证命令失败，{_compact_failure_text(text, 140)}"
    if "timeout" in lower:
        return "原因：验证超时。"
    if "missing_dependency" in lower or "no module named" in lower:
        return "原因：缺少运行依赖。"
    if "no_test_collected" in lower:
        return "原因：没有收集到测试。"
    if text:
        return f"原因：{_compact_failure_text(text, 160)}"
    return "原因：runner 没有返回更多细节。"


def _compact_failure_text(text: str, limit: int = 220) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip() + "…"


@router.get("/tasks")
async def list_tasks(
    status: str | None = None,
    limit: int = 200,
    rt=Depends(runtime),
) -> dict:
    runner = _require_runner(rt)
    statuses = (
        [s.strip() for s in status.split(",") if s.strip()]
        if status
        else ["pending", "running", "pending_review", "quarantined", "reverted"]
    )
    tasks = runner.store.list_by_status(statuses, limit=limit)
    return {
        "items": [_serialise_task(t, runner) for t in tasks],
        "counts": runner.store.counts(),
    }


@router.get("/failure-learning")
async def failure_learning(limit: int = 500, rt=Depends(runtime)) -> dict:
    """Summarize FailureEvent learning state by failure class."""
    runner = _require_runner(rt)
    data_dir = Path(getattr(rt, "data_dir", runner.project_root / "data"))
    limit = min(max(int(limit or 1), 1), 5000)
    events = FailureEventJournal(data_dir / "failure_events.jsonl").recent(limit=limit)
    outcomes = FailureTaskOutcomeJournal(
        data_dir / "autonomy" / "failure_task_outcomes.jsonl"
    ).recent(limit=limit)
    return summarize_failure_learning(events, outcomes)


@router.post("/tasks")
async def create_task(payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Create a user-requested MicroTask that still goes through verification."""
    runner = _require_runner(rt)
    body = payload or {}
    goal = str(body.get("goal") or "")
    target_file = str(body.get("target_file") or "")
    verifiable_by = body.get("verifiable_by")
    if verifiable_by is not None:
        verifiable_by = str(verifiable_by)
    import anyio
    try:
        task = await anyio.to_thread.run_sync(
            lambda: runner.create_manual_task(
                goal=goal,
                target_file=target_file,
                verifiable_by=verifiable_by,
            )
        )
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "task": task.to_dict(), "counts": runner.store.counts()}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, rt=Depends(runtime)) -> dict:
    runner = _require_runner(rt)
    task = runner.store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task.to_dict()


@router.get("/tasks/{task_id}/review")
async def review_task(task_id: str, max_diff_chars: int = 20000, rt=Depends(runtime)) -> dict:
    """Return a bounded diff for a pending-review task."""
    runner = _require_runner(rt)
    import anyio
    try:
        return await anyio.to_thread.run_sync(
            lambda: runner.review_task(task_id, max_diff_chars=max_diff_chars)
        )
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/tasks/{task_id}/artifact")
async def review_artifact(
    task_id: str,
    path: str | None = None,
    max_chars: int = 60000,
    rt=Depends(runtime),
) -> dict:
    """Return a bounded preview of a pending-review task's target artifact."""
    runner = _require_runner(rt)
    import anyio
    try:
        return await anyio.to_thread.run_sync(
            lambda: runner.review_artifact(
                task_id,
                path=path,
                max_chars=max_chars,
            )
        )
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/discover")
async def discover(rt=Depends(runtime)) -> dict:
    runner = _require_runner(rt)
    report = runner.discovery.run()
    return {
        "discovered": report.discovered,
        "inserted": report.inserted,
        "by_source": report.by_source,
        "skipped": report.skipped,
        "counts": runner.store.counts(),
    }


@router.post("/tick")
async def tick(rt=Depends(runtime)) -> dict:
    runner = _require_runner(rt)
    # The runner is sync — push to a thread so we don't block the event
    # loop on the patch generation + test execution path.
    import anyio
    outcome = await anyio.to_thread.run_sync(runner.tick)
    return {
        **_serialise_outcome(outcome, runner.store.get(outcome.task_id) if outcome.task_id else None),
        "stats": snapshot_stats(runner.stats),
    }


@router.post("/tasks/{task_id}/retry")
async def retry_task(task_id: str, rt=Depends(runtime)) -> dict:
    """Push a quarantined / reverted task back to pending with attempts reset."""
    runner = _require_runner(rt)
    task = runner.store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if task.status not in ("quarantined", "reverted", "pending"):
        raise HTTPException(
            status_code=400,
            detail=f"cannot retry task in status '{task.status}'",
        )
    updated = runner.store.update(
        task_id,
        status="pending",
        attempts=0,
        last_test_status=None,
        last_test_output=None,
    )
    if updated is None:
        raise HTTPException(status_code=500, detail="retry update failed")
    return {"ok": True, "task": updated.to_dict()}


@router.post("/tasks/{task_id}/run")
async def run_task(task_id: str, rt=Depends(runtime)) -> dict:
    """Run one specific pending MicroTask through patch→verify→review."""
    runner = _require_runner(rt)
    import anyio
    try:
        outcome = await anyio.to_thread.run_sync(lambda: runner.run_task(task_id))
        task = runner.store.get(task_id)
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "ok": True,
        "task": task.to_dict() if task is not None else None,
        "outcome": _serialise_outcome(outcome, task),
        "counts": runner.store.counts(),
    }


@router.post("/tasks/{task_id}/split-small")
async def split_small_task(task_id: str, run: bool = False, rt=Depends(runtime)) -> dict:
    """Create a smaller follow-up task from a failed/stuck MicroTask."""
    runner = _require_runner(rt)
    import anyio
    try:
        task = await anyio.to_thread.run_sync(lambda: runner.split_smaller_task(task_id))
        outcome = None
        if run:
            outcome = await anyio.to_thread.run_sync(lambda: runner.run_task(task.id))
            refreshed = runner.store.get(task.id)
            if refreshed is not None:
                task = refreshed
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "ok": True,
        "task": task.to_dict(),
        "outcome": _serialise_outcome(outcome, task) if outcome is not None else None,
        "counts": runner.store.counts(),
    }


@router.post("/tasks/{task_id}/spawn-next")
async def spawn_next_task(task_id: str, run: bool = False, rt=Depends(runtime)) -> dict:
    """Create the first executable MicroTask from a reviewable action plan.

    When ``run`` is true, immediately run the spawned task through the
    same patch→verify→review pipeline and return the outcome.  A passing
    task still stops at ``pending_review``; nothing is merged here.
    """
    runner = _require_runner(rt)
    import anyio
    try:
        task = await anyio.to_thread.run_sync(
            lambda: runner.spawn_next_from_action_plan(task_id)
        )
        outcome = None
        if run:
            outcome = await anyio.to_thread.run_sync(lambda: runner.run_task(task.id))
            refreshed = runner.store.get(task.id)
            if refreshed is not None:
                task = refreshed
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "ok": True,
        "task": task.to_dict(),
        "outcome": _serialise_outcome(outcome, task) if outcome is not None else None,
        "counts": runner.store.counts(),
    }


@router.post("/tasks/{task_id}/accept")
async def accept_task(task_id: str, rt=Depends(runtime)) -> dict:
    """Accept a pending-review task by fast-forward merging its branch."""
    runner = _require_runner(rt)
    import anyio
    try:
        if hasattr(runner, "accept_review_result"):
            result = await anyio.to_thread.run_sync(runner.accept_review_result, task_id)
            return {
                "ok": True,
                "task": result.task.to_dict(),
                "acceptance": result.to_dict(),
            }
        updated = await anyio.to_thread.run_sync(runner.accept_review, task_id)
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "task": updated.to_dict()}


@router.post("/tasks/{task_id}/dismiss")
async def dismiss_task(task_id: str, payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Close a pending-review / quarantined / reverted task without merging."""
    runner = _require_runner(rt)
    reason = str((payload or {}).get("reason") or "")
    import anyio
    try:
        updated = await anyio.to_thread.run_sync(
            lambda: runner.dismiss_task(task_id, reason=reason)
        )
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "task": updated.to_dict()}


@router.post("/tasks/bulk-dismiss")
async def bulk_dismiss_tasks(payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Close a bounded set of parked tasks.

    ``pending_review`` requires ``older_than_hours`` so fresh successful
    patches cannot be removed by an accidental bulk action.
    """
    runner = _require_runner(rt)
    body = payload or {}
    statuses = body.get("statuses") or []
    if isinstance(statuses, str):
        statuses = [statuses]
    reason = str(body.get("reason") or "")
    older_than_raw = body.get("older_than_hours")
    older_than_hours = float(older_than_raw) if older_than_raw is not None else None
    limit = int(body.get("limit") or 100)
    import anyio
    try:
        report = await anyio.to_thread.run_sync(
            lambda: runner.dismiss_tasks(
                statuses=list(statuses),
                reason=reason,
                older_than_hours=older_than_hours,
                limit=limit,
            )
        )
    except TaskLifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "ok": True,
        **report.to_dict(),
        "counts": runner.store.counts(),
    }


@router.post("/tasks/reconcile-reviews")
async def reconcile_reviews(payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Close pending-review rows whose review branch/worktree is gone."""
    runner = _require_runner(rt)
    limit = int((payload or {}).get("limit") or 500)
    import anyio
    report = await anyio.to_thread.run_sync(
        lambda: runner.reconcile_reviews(limit=limit)
    )
    return {
        "ok": True,
        **report.to_dict(),
        "counts": runner.store.counts(),
    }


@router.post("/tasks/reconcile-running")
async def reconcile_running(payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Release running tasks that have been stale past a time threshold."""
    runner = _require_runner(rt)
    body = payload or {}
    limit = int(body.get("limit") or 100)
    older_than_seconds = float(body.get("older_than_seconds") or 1800)
    import anyio
    report = await anyio.to_thread.run_sync(
        lambda: runner.reconcile_running(
            older_than_seconds=older_than_seconds,
            limit=limit,
        )
    )
    return {
        "ok": True,
        **report.to_dict(),
        "counts": runner.store.counts(),
    }


@router.get("/stats")
async def stats(rt=Depends(runtime)) -> dict:
    runner = _require_runner(rt)
    durable_stats = runner.store.tick_stats()
    return {
        "stats": durable_stats,
        "live_stats": snapshot_stats(runner.stats),
        "counts": runner.store.counts(),
        "recent_ticks": runner.store.recent_ticks(limit=8),
    }
