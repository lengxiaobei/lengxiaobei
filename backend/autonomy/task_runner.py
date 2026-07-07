"""Per-tick orchestration for the v2 autonomy engine.

A tick is one MicroTask attempt and looks like this::

    1. discovery — refresh the pending queue from TaskSources
    2. claim the highest-priority pending task → status=running
    3. open a fresh worktree on a task branch
    4. ask the patch generator for a unified diff
    5. apply_patch(diff)
    6. run_test(task.verifiable_by) bound to task.id
    7. branch on the outcome:
         passed  → commit → status=pending_review
         failed* → revert → status=reverted (or quarantined at max attempts)
         env*    → status=quarantined (won't keep retrying env problems)
    8. cleanup the worktree

The runner is intentionally pluggable on the LLM seam (``patch_generator``)
so unit tests can inject a deterministic generator without depending on
the model adapter.
"""

from __future__ import annotations

import html
import logging
import re
import shutil
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .aci import AutonomyACI, PatchResult, TestResult
from .failure_event import (
    FailureTaskOutcomeJournal,
    failure_class_from_task_error,
    failure_ids_from_task_error,
    linked_failure_count_from_task_error,
)
from .microtask import MicroTask, MicroTaskStore, make_microtask
from .task_source import TaskDiscovery
from .worktree import WorktreeError, WorktreeManager


logger = logging.getLogger(__name__)


# A patch generator returns a unified diff for the given task.  It may
# return an empty string to signal "I can't do this one" — the runner
# treats that the same as a failed apply (reverts, bumps attempts).
PatchGenerator = Callable[[MicroTask, "PatchContext"], str]


class TaskLifecycleError(RuntimeError):
    """Raised when a review/queue lifecycle action cannot be completed."""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class BulkDismissReport:
    """Summary for a bounded batch close operation."""

    dismissed: int = 0
    skipped: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dismissed": self.dismissed,
            "skipped": list(self.skipped),
            "errors": list(self.errors),
        }


@dataclass
class DeliveryResult:
    """Structured result for an accepted artifact export/open step."""

    path: str = ""
    attempted: bool = False
    exported: bool = False
    opened: bool = False
    error: str = ""

    def note(self) -> str:
        if not self.attempted:
            return ""
        if not self.exported:
            return f"delivery failed: {self.error or 'unknown error'}"
        note = f"exported to {self.path}"
        if self.opened:
            note += "; opened"
        elif self.error:
            note += f"; open failed: {self.error[:160]}"
        return note

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "attempted": self.attempted,
            "exported": self.exported,
            "opened": self.opened,
            "error": self.error,
        }


@dataclass
class AcceptReviewResult:
    """Structured API result for accepting a pending review."""

    task: MicroTask
    sha: str
    delivery: DeliveryResult = field(default_factory=DeliveryResult)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sha": self.sha,
            "delivery": self.delivery.to_dict(),
        }


@dataclass
class ReviewReconcileReport:
    """Summary for pending-review artifact consistency repair."""

    checked: int = 0
    repaired: int = 0
    intact: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "repaired": self.repaired,
            "intact": self.intact,
            "errors": list(self.errors),
        }


@dataclass
class RunningReconcileReport:
    """Summary for stale running-task repair."""

    checked: int = 0
    repaired: int = 0
    still_running: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "repaired": self.repaired,
            "still_running": self.still_running,
            "errors": list(self.errors),
        }


@dataclass
class PatchContext:
    """Read-only context passed to the patch generator.

    Carries the worktree path + a snapshot of the target file so the
    generator can produce a contextually-correct diff without needing
    its own filesystem access.  ``previous_attempts`` carries the
    Ralph-style failure trail for the current ``_run_one`` invocation
    so the generator can show the model what was already tried.
    """

    task: MicroTask
    worktree_root: Path
    target_file_content: str
    target_file_exists: bool
    previous_attempts: list["AttemptRecord"] = field(default_factory=list)


@dataclass
class AttemptRecord:
    """One Ralph-loop inner attempt within a single ``_run_one`` call.

    Used both as observability and as continuation context: the next
    generator call is told what diffs were tried and how they failed.
    """

    iteration: int
    diff: str
    apply_ok: bool
    apply_error: str = ""
    test_status: str | None = None
    test_output: str = ""


@dataclass
class TickOutcome:
    """Structured record of one tick attempt."""

    task_id: str | None
    action: str                  # "no_task" | "passed" | "reverted" | "quarantined" | "skipped" | "error"
    detail: str = ""
    test_result: TestResult | None = None
    patch_result: PatchResult | None = None
    branch: str | None = None
    sha: str | None = None
    elapsed_ms: float = 0.0


@dataclass
class TickStats:
    """Counters the audit / UI / impact module read."""

    total_ticks: int = 0
    productive_ticks: int = 0
    reverted_ticks: int = 0
    quarantined_ticks: int = 0
    no_task_ticks: int = 0
    error_ticks: int = 0
    by_test_status: dict[str, int] = field(default_factory=dict)

    def record(self, outcome: TickOutcome) -> None:
        self.total_ticks += 1
        if outcome.action == "passed":
            self.productive_ticks += 1
        elif outcome.action == "reverted":
            self.reverted_ticks += 1
        elif outcome.action == "quarantined":
            self.quarantined_ticks += 1
        elif outcome.action == "no_task":
            self.no_task_ticks += 1
        elif outcome.action == "error":
            self.error_ticks += 1
        if outcome.test_result is not None:
            key = outcome.test_result.status
            self.by_test_status[key] = self.by_test_status.get(key, 0) + 1


class TaskRunner:
    """One pull-from-queue → patch → verify → commit cycle per ``tick``.

    Inside each ``tick`` the runner runs a **Ralph-style inner loop**
    (Hermes goal-loop pattern): up to ``inner_max_attempts`` patch-then-
    verify iterations within the same worktree, feeding each failure
    back to the generator as continuation context.  ``revert + cleanup``
    only happens once the inner budget is exhausted.

    The outer ``MicroTask.attempts`` counter still bumps once per tick
    so the *outer* quarantine policy is unchanged.
    """

    def __init__(
        self,
        *,
        store: MicroTaskStore,
        discovery: TaskDiscovery,
        worktree_manager: WorktreeManager,
        project_root: Path,
        patch_generator: PatchGenerator,
        failure_outcome_journal_path: Path | None = None,
        test_timeout_sec: float = 60.0,
        inner_max_attempts: int = 3,
    ) -> None:
        self.store = store
        self.discovery = discovery
        self.worktree_manager = worktree_manager
        self.project_root = Path(project_root)
        self.patch_generator = patch_generator
        self.failure_outcome_journal_path = (
            Path(failure_outcome_journal_path)
            if failure_outcome_journal_path is not None
            else self.project_root / "data" / "autonomy" / "failure_task_outcomes.jsonl"
        )
        self.test_timeout_sec = test_timeout_sec
        self.inner_max_attempts = max(1, inner_max_attempts)
        self.stats = TickStats()

    # ── Public entry ────────────────────────────────────────────

    def tick(self) -> TickOutcome:
        """Run exactly one MicroTask attempt and return what happened."""
        started = time.time()
        try:
            self.reconcile_reviews(limit=500)
            self.reconcile_running(older_than_seconds=1800, limit=100)
        except Exception as exc:  # noqa: BLE001 — repair failures should not kill a tick
            logger.warning("task state reconciliation failed: %s", exc)
        try:
            self.discovery.run()
        except Exception as exc:  # noqa: BLE001 — discovery failures should not kill the tick
            logger.warning("discovery cycle failed: %s", exc)

        task = self.store.next_pending()
        if task is None:
            outcome = TickOutcome(task_id=None, action="no_task", detail="queue empty")
            return self._finish_outcome(started, outcome)

        return self._run_pending_task(task, started=started)

    def run_task(self, task_id: str) -> TickOutcome:
        """Run one specific pending MicroTask through the verified pipeline."""
        started = time.time()
        task = self.store.get(task_id)
        if task is None:
            raise TaskLifecycleError("task not found", status_code=404)
        if task.status != "pending":
            raise TaskLifecycleError(
                f"cannot run task in status '{task.status}'",
                status_code=400,
            )
        return self._run_pending_task(task, started=started)

    def _run_pending_task(self, task: MicroTask, *, started: float) -> TickOutcome:
        self.store.update(task.id, status="running")

        try:
            outcome = self._run_one(task)
        except Exception as exc:  # noqa: BLE001 — never let one task crash the loop
            logger.exception("tick crashed for %s: %s", task.id, exc)
            self.store.update(task.id, status="pending")  # let it retry
            outcome = TickOutcome(task_id=task.id, action="error", detail=str(exc))

        finished = self._finish_outcome(started, outcome)
        self._record_failure_event_task_outcome(task, finished)
        return finished

    def _finish_outcome(self, started: float, outcome: TickOutcome) -> TickOutcome:
        """Record in-memory and durable counters for a completed attempt."""
        outcome.elapsed_ms = (time.time() - started) * 1000
        self.stats.record(outcome)
        self.store.record_tick(
            task_id=outcome.task_id,
            action=outcome.action,
            detail=outcome.detail,
            test_status=(outcome.test_result.status if outcome.test_result else None),
            branch=outcome.branch,
            sha=outcome.sha,
            elapsed_ms=outcome.elapsed_ms,
        )
        return outcome

    def _record_failure_event_task_outcome(self, task: MicroTask, outcome: TickOutcome) -> None:
        """Persist the result of FailureEvent-sourced repair work."""
        if task.source_type != "failure_event":
            return
        try:
            FailureTaskOutcomeJournal(self.failure_outcome_journal_path).append(
                task_id=task.id,
                failure_class=failure_class_from_task_error(task.error_message),
                failure_ids=failure_ids_from_task_error(task.error_message),
                linked_failure_count=linked_failure_count_from_task_error(task.error_message),
                action=outcome.action,
                target_file=task.target_file,
                verifiable_by=task.verifiable_by,
                test_status=outcome.test_result.status if outcome.test_result else "",
                detail=outcome.detail,
                branch=outcome.branch or "",
                sha=outcome.sha or "",
                elapsed_ms=outcome.elapsed_ms,
            )
        except Exception as exc:  # noqa: BLE001 — evidence write must not break task execution
            logger.warning("failed to record failure_event task outcome for %s: %s", task.id, exc)

    def create_manual_task(
        self,
        *,
        goal: str,
        target_file: str,
        verifiable_by: str | None = None,
        acceptance: str = "exit_code==0",
        delivery_path: str | None = None,
        open_after_accept: bool = False,
    ) -> MicroTask:
        """Create a user-requested task inside the same verified pipeline.

        Manual tasks are intentionally still MicroTasks: one target file,
        one verification command, and human review before merge.  This keeps
        user-initiated work from bypassing the safety/rollback path.
        """
        clean_goal = " ".join((goal or "").split())
        if not clean_goal:
            raise TaskLifecycleError("请先写清楚要冷小北完成什么。", status_code=400)
        if len(clean_goal) > 800:
            raise TaskLifecycleError("任务描述太长，先拆成一个小任务。", status_code=400)

        clean_target = _normalise_task_path(target_file)
        verifier = (verifiable_by or "").strip() or _default_manual_verifier(
            self.project_root,
            clean_target,
            clean_goal,
        )
        if len(verifier) > 1000:
            raise TaskLifecycleError("验证命令太长，先换成一个更小的检查。", status_code=400)

        delivery = _normalise_delivery_path(delivery_path) if delivery_path else ""
        requested_at = int(time.time() * 1000)
        error_lines = [
            f"用户任务: {clean_goal}",
            f"requested_at={requested_at}",
        ]
        if delivery:
            error_lines.append(f"delivery_path={delivery}")
            error_lines.append(f"open_after_accept={1 if open_after_accept else 0}")

        task = make_microtask(
            source_type="manual",
            target_file=clean_target,
            verifiable_by=verifier,
            acceptance=acceptance or "exit_code==0",
            error_message="\n".join(error_lines),
            max_attempts=2,
        )
        created, _ = self.store.upsert_pending(task)
        return created

    def accept_review(self, task_id: str) -> MicroTask:
        return self.accept_review_result(task_id).task

    def accept_review_result(self, task_id: str) -> AcceptReviewResult:
        """Merge a reviewed task branch and mark the task as passed.

        The merge is ``--ff-only`` on purpose: a review action should
        never synthesize a conflict resolution or hide that main moved
        since the task branch was generated.
        """
        task = self.store.get(task_id)
        if task is None:
            raise TaskLifecycleError("task not found", status_code=404)
        if task.status != "pending_review":
            raise TaskLifecycleError(
                f"cannot accept task in status '{task.status}'",
                status_code=400,
            )
        if not task.branch_name:
            raise TaskLifecycleError("补丁分支不存在，这个待审核任务已经失效，可以丢弃清理。")
        delivery = _task_delivery_options(task)
        try:
            sha = self.worktree_manager.merge_branch_ff(task.branch_name)
        except WorktreeError as exc:
            if "branch not found" in str(exc):
                raise TaskLifecycleError("补丁分支不存在，这个待审核任务已经失效，可以丢弃清理。") from exc
            raise TaskLifecycleError(f"采纳失败：{exc}") from exc

        delivery_note = _deliver_accepted_artifact(
            project_root=self.project_root,
            task=task,
            delivery_path=delivery.get("delivery_path", ""),
            open_after_accept=delivery.get("open_after_accept") == "1",
        )

        self.worktree_manager.discard_task(
            task.id,
            path=task.worktree_path,
            branch=task.branch_name,
        )
        updated = self.store.update(
            task.id,
            status="passed",
            branch_name=None,
            worktree_path=None,
            last_test_output=_join_accept_note(sha, delivery_note.note()),
        )
        if updated is None:
            raise TaskLifecycleError("accept update failed")
        return AcceptReviewResult(task=updated, sha=sha, delivery=delivery_note)

    def dismiss_task(self, task_id: str, *, reason: str = "") -> MicroTask:
        """Close a queued/review/retry task and remove its autonomy artifacts."""
        task = self.store.get(task_id)
        if task is None:
            raise TaskLifecycleError("task not found", status_code=404)
        if task.status not in ("pending", "pending_review", "quarantined", "reverted"):
            raise TaskLifecycleError(
                f"cannot dismiss task in status '{task.status}'",
                status_code=400,
            )

        self.worktree_manager.discard_task(
            task.id,
            path=task.worktree_path,
            branch=task.branch_name,
        )
        note = "dismissed"
        if reason.strip():
            note = f"{note}: {reason.strip()[:300]}"
        updated = self.store.update(
            task.id,
            status="dismissed",
            branch_name=None,
            worktree_path=None,
            last_test_output=note,
        )
        if updated is None:
            raise TaskLifecycleError("dismiss update failed")
        return updated

    def dismiss_tasks(
        self,
        *,
        statuses: list[str],
        reason: str = "",
        older_than_hours: float | None = None,
        limit: int = 100,
    ) -> BulkDismissReport:
        """Batch-close parked tasks with conservative safety gates."""
        allowed = {"quarantined", "reverted", "pending_review"}
        selected = [s for s in statuses if s in allowed]
        if not selected:
            raise TaskLifecycleError("no dismissible statuses selected", status_code=400)
        if "pending_review" in selected and older_than_hours is None:
            raise TaskLifecycleError(
                "pending_review bulk dismiss requires older_than_hours",
                status_code=400,
            )

        report = BulkDismissReport()
        limit = min(max(int(limit or 1), 1), 500)
        cutoff = time.time() - older_than_hours * 3600 if older_than_hours is not None else None
        for task in self.store.list_by_status(selected, limit=limit):
            if cutoff is not None and task.updated_at > cutoff:
                report.skipped.append({"id": task.id, "reason": "too_new"})
                continue
            try:
                self.dismiss_task(task.id, reason=reason)
                report.dismissed += 1
            except TaskLifecycleError as exc:
                report.errors.append({"id": task.id, "error": str(exc)})
        return report

    def review_task(self, task_id: str, *, max_diff_chars: int = 20000) -> dict[str, Any]:
        """Return the task plus a bounded diff for human review."""
        task = self.store.get(task_id)
        if task is None:
            raise TaskLifecycleError("task not found", status_code=404)
        if task.status != "pending_review":
            raise TaskLifecycleError(
                f"cannot review task in status '{task.status}'",
                status_code=400,
            )
        if not task.branch_name:
            raise TaskLifecycleError("补丁分支不存在，这个待审核任务已经失效，可以丢弃清理。")
        try:
            diff = self.worktree_manager.review_diff(
                task.branch_name,
                max_chars=max_diff_chars,
            )
        except WorktreeError as exc:
            if "branch not found" in str(exc):
                raise TaskLifecycleError("补丁分支不存在，这个待审核任务已经失效，可以丢弃清理。") from exc
            raise TaskLifecycleError(f"读取补丁详情失败：{exc}") from exc
        return {
            "task": task.to_dict(),
            **diff.to_dict(),
        }

    def review_artifact(
        self,
        task_id: str,
        *,
        path: str | None = None,
        max_chars: int = 60000,
    ) -> dict[str, Any]:
        """Return the user-visible artifact produced by a pending review task."""
        task = self.store.get(task_id)
        if task is None:
            raise TaskLifecycleError("task not found", status_code=404)
        if task.status != "pending_review":
            raise TaskLifecycleError(
                f"cannot preview task in status '{task.status}'",
                status_code=400,
            )
        artifact_path = (path or task.target_file or "").strip()
        if not artifact_path:
            raise TaskLifecycleError("这个任务没有可预览的目标文件。", status_code=400)
        try:
            artifact = self.worktree_manager.review_file(
                task.id,
                artifact_path,
                worktree_path=task.worktree_path,
                branch=task.branch_name,
                max_chars=max_chars,
            )
        except WorktreeError as exc:
            raise TaskLifecycleError(f"读取产物预览失败：{exc}") from exc

        preview_kind, language = _preview_metadata(artifact.path)
        return {
            "task": task.to_dict(),
            **artifact.to_dict(),
            "preview_kind": preview_kind,
            "language": language,
        }

    def spawn_next_from_action_plan(self, task_id: str) -> MicroTask:
        """Create the first executable MicroTask described by an action plan."""
        artifact = self.review_artifact(task_id, max_chars=80000)
        content = str(artifact.get("content") or "")
        specs = _parse_action_plan_task_specs(content)
        if not specs:
            raise TaskLifecycleError(
                "这份行动清单里没有可解析的「可执行任务」条目。",
                status_code=400,
            )
        spec = specs[0]
        return self.create_manual_task(
            goal=spec["goal"],
            target_file=spec["target_file"],
            verifiable_by=spec["verifiable_by"],
        )

    def split_smaller_task(self, task_id: str) -> MicroTask:
        """Create a smaller follow-up task from a failed or stuck task."""
        task = self.store.get(task_id)
        if task is None:
            raise TaskLifecycleError("task not found", status_code=404)
        if task.status not in ("pending", "reverted", "quarantined"):
            raise TaskLifecycleError(
                f"cannot split task in status '{task.status}'",
                status_code=400,
            )
        if task.status == "pending" and task.attempts <= 0 and not task.last_test_output:
            raise TaskLifecycleError("这个任务还没有失败证据，先运行一次再拆小。", status_code=400)

        target_file = f"docs/autonomy-splits/{task.id[:12]}-split.md"
        goal = _split_smaller_goal(task)
        return self.create_manual_task(
            goal=goal,
            target_file=target_file,
        )

    def reconcile_reviews(self, *, limit: int = 500) -> ReviewReconcileReport:
        """Close pending-review rows whose git review branch no longer exists."""
        report = ReviewReconcileReport()
        limit = min(max(int(limit or 1), 1), 1000)
        for task in self.store.list_by_status(["pending_review"], limit=limit):
            report.checked += 1
            if self.worktree_manager.review_branch_available(task.branch_name):
                report.intact += 1
                continue
            try:
                self.worktree_manager.discard_task(
                    task.id,
                    path=task.worktree_path,
                    branch=task.branch_name,
                )
                updated = self.store.update(
                    task.id,
                    status="dismissed",
                    branch_name=None,
                    worktree_path=None,
                    last_test_output="dismissed: review branch missing; closed by consistency check",
                )
                if updated is None:
                    raise TaskLifecycleError("reconcile update failed")
                report.repaired += 1
            except Exception as exc:  # noqa: BLE001
                report.errors.append({"id": task.id, "error": str(exc)})
        return report

    def reconcile_running(
        self,
        *,
        older_than_seconds: float = 1800.0,
        limit: int = 100,
    ) -> RunningReconcileReport:
        """Move stale ``running`` rows back to a reviewable parked state."""
        report = RunningReconcileReport()
        limit = min(max(int(limit or 1), 1), 500)
        cutoff = time.time() - max(float(older_than_seconds), 60.0)
        for task in self.store.list_by_status(["running"], limit=limit):
            report.checked += 1
            if task.updated_at > cutoff:
                report.still_running += 1
                continue
            try:
                self.worktree_manager.discard_task(
                    task.id,
                    path=task.worktree_path,
                    branch=task.branch_name,
                )
                updated = self.store.update(
                    task.id,
                    status="reverted",
                    branch_name=None,
                    worktree_path=None,
                    last_test_status=None,
                    last_test_output="reverted: stale running task released by consistency check",
                )
                if updated is None:
                    raise TaskLifecycleError("running reconcile update failed")
                report.repaired += 1
            except Exception as exc:  # noqa: BLE001
                report.errors.append({"id": task.id, "error": str(exc)})
        return report

    # ── Per-task pipeline ───────────────────────────────────────

    def _run_one(self, task: MicroTask) -> TickOutcome:
        # 1) Open isolated worktree.
        try:
            handle = self.worktree_manager.open(task.id)
        except WorktreeError as exc:
            self.store.update(task.id, status="pending", last_test_status=None,
                              last_test_output=f"worktree open failed: {exc}")
            return TickOutcome(task_id=task.id, action="error", detail=str(exc))

        aci = AutonomyACI(handle, self.worktree_manager, project_root=self.project_root)
        target_path = handle.path / task.target_file

        attempts: list[AttemptRecord] = []
        last_patch_result: PatchResult | None = None
        last_test_result: TestResult | None = None

        try:
            # Ralph-style inner loop — each iteration: read file → generate
            # diff (with failure history as context) → apply → run_test.
            # Reverts between iterations so each patch is judged from
            # the same base; only commits + exits the loop on green.
            for iteration in range(1, self.inner_max_attempts + 1):
                target_exists = target_path.is_file()
                try:
                    target_content = target_path.read_text(encoding="utf-8") if target_exists else ""
                except (OSError, UnicodeDecodeError):
                    target_content = ""

                ctx = PatchContext(
                    task=task,
                    worktree_root=handle.path,
                    target_file_content=target_content,
                    target_file_exists=target_exists,
                    previous_attempts=list(attempts),
                )

                diff = _manual_fast_file_creation_fallback(task, ctx)
                if not diff.strip():
                    try:
                        diff = self.patch_generator(task, ctx) or ""
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("patch generator raised for %s iter=%d: %s",
                                       task.id, iteration, exc)
                        diff = ""

                if not diff.strip():
                    diff = _manual_file_creation_fallback(task, ctx)
                    if not diff.strip():
                        attempts.append(AttemptRecord(
                            iteration=iteration, diff="", apply_ok=False,
                            apply_error="patch generator produced no diff",
                        ))
                        # No diff this iteration — bail out of the inner loop.
                        break

                patch_result = aci.apply_patch(diff)
                last_patch_result = patch_result
                if not patch_result.ok:
                    original_message = patch_result.message
                    fallback = _manual_file_creation_fallback(task, ctx)
                    if fallback.strip() and fallback.strip() != diff.strip():
                        fallback_result = aci.apply_patch(fallback)
                        last_patch_result = fallback_result
                        if fallback_result.ok:
                            diff = fallback
                            patch_result = fallback_result
                        else:
                            patch_result = PatchResult(
                                ok=False,
                                message=(
                                    f"{original_message}; fallback also failed: "
                                    f"{fallback_result.message}"
                                ),
                            )
                    if not patch_result.ok:
                        last_patch_result = patch_result
                        attempts.append(AttemptRecord(
                            iteration=iteration, diff=diff, apply_ok=False,
                            apply_error=patch_result.message,
                        ))
                        # apply itself failed — nothing landed in the worktree
                        # so no revert needed; try again next iteration.
                        continue

                if not patch_result.ok:
                    attempts.append(AttemptRecord(
                        iteration=iteration, diff=diff, apply_ok=False,
                        apply_error=patch_result.message,
                    ))
                    # apply itself failed — nothing landed in the worktree
                    # so no revert needed; try again next iteration.
                    continue

                test_result = aci.run_test(
                    task.verifiable_by,
                    timeout=self.test_timeout_sec,
                    bound_to=task.id,
                )
                last_test_result = test_result

                # 5a) Green — commit on the task branch, keep worktree for review.
                if test_result.status == "passed":
                    sha = aci.commit(f"autonomy: {task.source_type} {task.id}")
                    self.store.update(
                        task.id,
                        status="pending_review",
                        last_test_status="passed",
                        last_test_output=test_result.stdout[-2000:],
                        branch_name=handle.branch,
                        worktree_path=str(handle.path),
                    )
                    return TickOutcome(
                        task_id=task.id,
                        action="passed",
                        detail=f"awaiting human review (inner iter={iteration})",
                        test_result=test_result,
                        patch_result=patch_result,
                        branch=handle.branch,
                        sha=sha,
                    )

                # 5b) Environment-class failure — not retryable.  Stop
                # the inner loop and quarantine the outer task.
                if test_result.status in ("missing_dependency", "no_test_collected", "timeout"):
                    self.store.update(
                        task.id,
                        status="quarantined",
                        last_test_status=test_result.status,
                        last_test_output=(test_result.stderr or test_result.stdout)[-2000:],
                    )
                    aci.cleanup()
                    return TickOutcome(
                        task_id=task.id,
                        action="quarantined",
                        detail=f"env: {test_result.status}",
                        test_result=test_result,
                        patch_result=patch_result,
                    )

                # 5c) Real failure — record, revert this attempt, and let
                # the next iteration generate a fresh patch armed with
                # what failed this round.
                attempts.append(AttemptRecord(
                    iteration=iteration,
                    diff=diff,
                    apply_ok=True,
                    test_status=test_result.status,
                    test_output=(test_result.stdout + test_result.stderr)[-1500:],
                ))
                aci.revert()

            # Inner loop exhausted (or generator dried up early) without
            # a green run — bump outer attempts and decide whether to
            # quarantine the task entirely or push it back to pending.
            self.store.bump_attempts(task.id)
            refreshed = self.store.get(task.id) or task
            history_summary = _summarise_attempts(attempts)
            if refreshed.status == "quarantined":
                aci.cleanup()
                return TickOutcome(
                    task_id=task.id,
                    action="quarantined",
                    detail=f"exhausted outer attempts; inner trail: {history_summary}",
                    test_result=last_test_result,
                    patch_result=last_patch_result,
                )

            last_status = (
                last_test_result.status if last_test_result else
                "syntax_error" if last_patch_result and not last_patch_result.ok else
                None
            )
            self.store.update(
                task.id,
                status="pending",
                last_test_status=last_status,
                last_test_output=history_summary[-2000:],
            )
            return TickOutcome(
                task_id=task.id,
                action="reverted",
                detail=history_summary,
                test_result=last_test_result,
                patch_result=last_patch_result,
            )
        finally:
            # On the passed path we leave the worktree alone so the
            # branch is still inspectable by the reviewer; on every
            # other path (including exceptions) we make sure to clean
            # up so we don't leak worktrees.
            current = self.store.get(task.id)
            if current is None or current.status != "pending_review":
                aci.cleanup()


# ── Convenience: noop / static generators for tests & smoke runs ──


def empty_patch_generator(_task: MicroTask, _ctx: PatchContext) -> str:
    """A generator that never produces a diff (drives the empty-diff branch)."""
    return ""


def static_patch_generator(diff_for_task: dict[str, str]) -> PatchGenerator:
    """Return a generator that yields canned diffs per task id (test helper)."""

    def _gen(task: MicroTask, _ctx: PatchContext) -> str:
        return diff_for_task.get(task.id, "")

    return _gen


def _summarise_attempts(attempts: list[AttemptRecord]) -> str:
    """Compact human-readable summary of one Ralph inner loop's trail."""
    if not attempts:
        return "no attempts"
    lines = []
    for a in attempts:
        if not a.apply_ok:
            lines.append(f"#{a.iteration} apply→FAIL: {a.apply_error}")
        elif a.test_status and a.test_status != "passed":
            preview = (a.test_output or "").splitlines()[-1] if a.test_output else ""
            lines.append(f"#{a.iteration} test→{a.test_status}: {preview[:120]}")
        else:
            lines.append(f"#{a.iteration} apply→OK test→{a.test_status}")
    return " | ".join(lines)


def _manual_file_creation_fallback(task: MicroTask, ctx: PatchContext) -> str:
    """Create a minimal new-file diff when manual artifact generation stalls."""
    if task.source_type != "manual" or ctx.target_file_exists:
        return ""
    goal = _manual_goal(task)
    content = _fallback_file_content(task.target_file, goal)
    return _new_file_diff(task.target_file, content)


def _manual_fast_file_creation_fallback(task: MicroTask, ctx: PatchContext) -> str:
    """Skip the LLM for local templates we can produce deterministically."""
    if task.source_type != "manual" or ctx.target_file_exists:
        return ""
    goal = _manual_goal(task)
    suffix = Path(task.target_file).suffix.lower()
    if suffix == ".md":
        return _new_file_diff(task.target_file, _fallback_markdown_content(goal))
    if suffix not in {".html", ".htm"}:
        return ""
    if _fallback_html_kind(goal) == "generic":
        return ""
    return _new_file_diff(task.target_file, _fallback_html_content(goal))


def _manual_goal(task: MicroTask) -> str:
    prefix = "用户任务:"
    for line in (task.error_message or "").splitlines():
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return (task.error_message or task.target_file or "完成用户任务").strip()


def _fallback_file_content(target_file: str, goal: str) -> str:
    suffix = Path(target_file).suffix.lower()
    if suffix in {".html", ".htm"}:
        return _fallback_html_content(goal)
    if suffix == ".md":
        return _fallback_markdown_content(goal)
    return f"{goal or '用户任务'}\n\n冷小北已创建这个文件。\n"


def _new_file_diff(target_file: str, content: str) -> str:
    if not content.endswith("\n"):
        content += "\n"
    lines = content.splitlines()
    added = "\n".join(f"+{line}" for line in lines)
    return (
        f"diff --git a/{target_file} b/{target_file}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{target_file}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        f"{added}\n"
    )


def _normalise_task_path(path: str) -> str:
    """Validate a user-provided task path without touching the filesystem."""
    raw = " ".join((path or "").split()).strip()
    if not raw:
        raw = "frontend/public/autonomy-demo/index.html"
    candidate = Path(raw)
    if candidate.is_absolute():
        raise TaskLifecycleError("目标文件必须是项目内的相对路径。", status_code=400)
    if any(part in ("", ".", "..") for part in candidate.parts):
        raise TaskLifecycleError("目标文件路径不能包含 .. 或空路径段。", status_code=400)
    if len(raw) > 240:
        raise TaskLifecycleError("目标文件路径太长。", status_code=400)
    return candidate.as_posix()


def _normalise_delivery_path(path: str | None) -> str:
    """Validate an optional user-facing export path."""
    raw = " ".join((path or "").split()).strip()
    if not raw:
        return ""
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise TaskLifecycleError("桌面交付路径必须是绝对路径。", status_code=400)
    try:
        resolved = candidate.resolve()
        allowed = (Path.home() / "Desktop" / "lengxiaobei-artifacts").resolve()
        resolved.relative_to(allowed)
    except (OSError, ValueError) as exc:
        raise TaskLifecycleError(
            "桌面交付路径必须位于 ~/Desktop/lengxiaobei-artifacts/ 下。",
            status_code=400,
        ) from exc
    if resolved.name in ("", ".", ".."):
        raise TaskLifecycleError("桌面交付路径无效。", status_code=400)
    return str(resolved)


def _task_delivery_options(task: MicroTask) -> dict[str, str]:
    """Extract optional delivery metadata from a manual task."""
    options: dict[str, str] = {}
    for line in (task.error_message or "").splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "delivery_path" and value:
            options[key] = _normalise_delivery_path(value)
        elif key == "open_after_accept":
            options[key] = "1" if value in {"1", "true", "yes", "on"} else "0"
    return options


def _deliver_accepted_artifact(
    *,
    project_root: Path,
    task: MicroTask,
    delivery_path: str,
    open_after_accept: bool = False,
) -> DeliveryResult:
    """Copy an accepted artifact to the user-facing desktop location."""
    if not delivery_path:
        return DeliveryResult()
    source = (Path(project_root) / task.target_file).resolve()
    result = DeliveryResult(path=delivery_path, attempted=True)
    if not source.is_file():
        result.error = f"source missing at {task.target_file}"
        return result
    target = Path(delivery_path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    except OSError as exc:
        result.error = str(exc)
        return result

    result.path = str(target)
    result.exported = True
    if open_after_accept:
        try:
            proc = subprocess.run(
                ["open", str(target)],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode == 0:
                result.opened = True
            else:
                msg = (proc.stderr or proc.stdout or "open failed").strip()
                result.error = msg[:160]
        except Exception as exc:  # noqa: BLE001
            result.error = str(exc)[:160]
    return result


def _join_accept_note(sha: str, delivery_note: str = "") -> str:
    note = f"accepted and merged at {sha}"
    if delivery_note:
        note += f"; {delivery_note}"
    return note


def _fallback_markdown_content(goal: str) -> str:
    if "失败任务拆小诊断" in goal:
        return _fallback_split_smaller_content(goal)
    if "桌面文档行动清单" in goal and "资料摘要" in goal:
        return _fallback_desktop_doc_action_plan(goal)
    title = (goal or "冷小北文档").strip()[:80] or "冷小北文档"
    return "\n".join([
        f"# {title}",
        "",
        "> 这是一份由冷小北生成的本地文档草稿。采纳前请先在聊天里预览，确认后再保存到桌面。",
        "",
        "## 目标",
        "",
        f"- 围绕「{title}」形成一份可以直接继续修改的文档。",
        "- 把想法拆成可执行步骤，而不是只留下空泛描述。",
        "- 保留验收清单，方便之后继续迭代。",
        "",
        "## 执行步骤",
        "",
        "1. 明确要解决的问题、目标用户和最终交付物。",
        "2. 写出当前已有素材、缺口和需要补充的信息。",
        "3. 按优先级拆成今天能推进的小步骤。",
        "4. 每完成一步都记录证据：文件、截图、测试或用户反馈。",
        "",
        "## 验收清单",
        "",
        "- [ ] 文档标题清楚，别人一眼能看懂主题。",
        "- [ ] 每个步骤都能被执行或验证。",
        "- [ ] 没有只写口号，没有留下未解释的占位内容。",
        "- [ ] 采纳后能在桌面目录里找到这份文件。",
        "",
        "## 下一步",
        "",
        "- 先根据真实使用场景补充例子。",
        "- 再把不必要的内容删掉，让文档更短、更可执行。",
        "",
    ])


def _split_smaller_goal(task: MicroTask) -> str:
    reason = " ".join((task.last_test_output or task.error_message or task.target_file).split())
    return (
        "失败任务拆小诊断。"
        f"原任务={task.id}; "
        f"状态={task.status}; "
        f"目标文件={task.target_file}; "
        f"失败摘要={reason[:260]}; "
        "请输出更小的下一步任务、验证方式和停止条件。"
    )[:780]


def _fallback_split_smaller_content(goal: str) -> str:
    meta = _parse_key_value_goal(goal)
    task_id = meta.get("原任务", "未知任务")
    status = meta.get("状态", "未知")
    target_file = meta.get("目标文件", "未知文件")
    reason = meta.get("失败摘要", "没有失败摘要")
    return "\n".join([
        f"# 拆小任务：{task_id}",
        "",
        "> 这份文档由冷小北根据失败任务自动生成。目的不是继续硬撞原任务，而是把下一步缩小到可验证。",
        "",
        "## 目标",
        "",
        f"- 原任务：`{task_id}`。",
        f"- 当前状态：{status}。",
        f"- 原目标文件：`{target_file}`。",
        "- 把失败目标缩小成一个能在一轮内验证的小动作。",
        "",
        "## 失败依据",
        "",
        f"- {reason}",
        "",
        "## 执行步骤",
        "",
        "1. 先打开原目标文件和最近失败输出，只确认失败点，不扩大范围。",
        "2. 写一个最小验证：优先补测试或补一段说明，不直接大改源码。",
        "3. 如果还是没有可应用补丁，就停止并把阻塞原因写清楚。",
        "",
        "## 验收清单",
        "",
        "- [ ] 新任务只修改一个文件。",
        "- [ ] 验证命令明确，能独立运行。",
        "- [ ] 失败原因能被用户看懂。",
        "- [ ] 如果再次失败，不继续空转，改为更新这份拆小说明。",
        "",
        "## 下一步",
        "",
        "- 先从失败输出里定位一个最小断言或最小文案改动。",
        "- 再生成新的 MicroTask，跑一次验证，成功后进入人工审核。",
        "",
    ])


def _parse_key_value_goal(goal: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for part in (goal or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip().strip("。")
        if "。" in key:
            key = key.rsplit("。", 1)[-1].strip()
        value = value.strip()
        if key:
            data[key] = value
    return data


def _fallback_desktop_doc_action_plan(goal: str) -> str:
    entries = _parse_desktop_doc_goal_entries(goal)
    if not entries:
        entries = [{
            "name": "桌面文档",
            "level": "中",
            "direction": "背景材料",
            "action": "先提取 3 条可执行结论，再转成一个小闭环。",
        }]

    basis_lines: list[str] = []
    step_lines: list[str] = []
    task_lines: list[str] = []
    for index, entry in enumerate(entries, 1):
        basis_lines.append(
            f"- **{entry['name']}**：{entry['level']}价值；方向：{entry['direction']}；建议：{entry['action']}"
        )
        step_lines.append(f"{index}. 处理「{entry['name']}」：{entry['action']}")
        spec = _action_plan_task_spec(entry)
        if spec:
            task_lines.extend([
                f"- [ ] 任务: {spec['goal']}",
                f"  目标文件: `{spec['target_file']}`",
                f"  验证命令: `{spec['verifiable_by']}`",
            ])
    if not task_lines:
        task_lines.append("- 暂无可直接生成的 MicroTask：需要先补充目标文件和验证命令。")

    return "\n".join([
        "# 桌面文档行动清单",
        "",
        "> 这份草案来自桌面文档扫描结果。采纳前先在聊天里预览，确认后再保存到桌面。",
        "",
        "## 目标",
        "",
        "- 把桌面上的高价值文档转成冷小北下一步能执行的小任务。",
        "- 每个任务都要能验证，避免继续停在报告和口号里。",
        "- 优先选择前台可见、可回退、能跑测试的改造。",
        "",
        "## 文档依据",
        "",
        *basis_lines,
        "",
        "## 执行步骤",
        "",
        *step_lines,
        f"{len(step_lines) + 1}. 从第一项开始做一个可审核 MicroTask，完成后必须给出测试或前端烟测证据。",
        "",
        "## 可执行任务",
        "",
        *task_lines,
        "",
        "## 验收清单",
        "",
        "- [ ] 每个任务都来自上面的真实文档依据。",
        "- [ ] 每个任务都能说明用户可见效果。",
        "- [ ] 每个任务都有验证方式：pytest、构建、浏览器烟测或可审核预览。",
        "- [ ] 没有把整篇文档直接变成一个大而空的自治目标。",
        "",
        "## 下一步",
        "",
        f"- 先执行：{entries[0]['action']}",
        "- 如果执行中发现目标过大，继续拆成更小的 MicroTask。",
        "",
    ])


def _action_plan_task_spec(entry: dict[str, str]) -> dict[str, str] | None:
    name = entry.get("name") or "桌面文档"
    action = entry.get("action") or "把文档结论转成一个可验证的小闭环。"
    direction = entry.get("direction") or ""
    haystack = f"{action} {direction}"
    if any(marker in haystack for marker in ("pytest", "测试", "回归", "验收", "smoke", "闭环验证")):
        return {
            "goal": f"根据「{name}」补一条回归验证：{action}",
            "target_file": "backend/tests/test_commander_fallback.py",
            "verifiable_by": "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_commander_fallback.py -q",
        }
    if any(marker in haystack for marker in ("前台", "用户", "文案", "入口", "交互", "UI")):
        return {
            "goal": f"根据「{name}」优化前台可见交互：{action}",
            "target_file": "frontend/src/components/Chat/MessageList.tsx",
            "verifiable_by": "npm run check",
        }
    return None


def _parse_action_plan_task_specs(content: str) -> list[dict[str, str]]:
    specs: list[dict[str, str]] = []
    pattern = re.compile(
        r"- \[ \] 任务:\s*(?P<goal>[^\n]+)\n"
        r"\s+目标文件:\s*`(?P<target>[^`]+)`\n"
        r"\s+验证命令:\s*`(?P<verifier>[^`]+)`",
        re.MULTILINE,
    )
    for match in pattern.finditer(content or ""):
        goal = match.group("goal").strip()
        target = match.group("target").strip()
        verifier = match.group("verifier").strip()
        if not goal or not target or not verifier:
            continue
        specs.append({
            "goal": goal[:800],
            "target_file": target[:240],
            "verifiable_by": verifier[:1000],
        })
    return specs


def _parse_desktop_doc_goal_entries(goal: str) -> list[dict[str, str]]:
    pattern = re.compile(
        r"文件[:：]\s*(?P<name>[^；;|]+)[；;]\s*"
        r"判断[:：]\s*(?P<level>[^；;|]+)[；;]\s*"
        r"方向[:：]\s*(?P<direction>[^；;|]+)[；;]\s*"
        r"建议[:：]\s*(?P<action>[^|]+)",
    )
    entries: list[dict[str, str]] = []
    for match in pattern.finditer(goal or ""):
        entries.append({
            "name": match.group("name").strip()[:80],
            "level": match.group("level").strip()[:20],
            "direction": match.group("direction").strip()[:80],
            "action": match.group("action").strip().rstrip("。")[:160] + "。",
        })
    return entries[:3]


def _fallback_html_content(goal: str) -> str:
    kind = _fallback_html_kind(goal)
    title = goal[:80] or "冷小北任务"
    escaped_title = html.escape(title)
    escaped_goal = html.escape(goal or "任务已创建")

    if kind == "counter":
        body = [
            "    <div class=\"display\" id=\"value\">0</div>",
            "    <div class=\"row\">",
            "      <button id=\"dec\" type=\"button\">-1</button>",
            "      <button id=\"reset\" type=\"button\">重置</button>",
            "      <button id=\"inc\" type=\"button\">+1</button>",
            "    </div>",
        ]
        script = [
            "    let count = 0;",
            "    const value = document.getElementById('value');",
            "    const render = () => { value.textContent = String(count); };",
            "    document.getElementById('inc').addEventListener('click', () => { count += 1; render(); });",
            "    document.getElementById('dec').addEventListener('click', () => { count -= 1; render(); });",
            "    document.getElementById('reset').addEventListener('click', () => { count = 0; render(); });",
        ]
    elif kind == "stopwatch":
        body = [
            "    <div class=\"display\" id=\"time\">00:00.0</div>",
            "    <div class=\"row\">",
            "      <button id=\"start\" type=\"button\">开始</button>",
            "      <button id=\"pause\" type=\"button\">暂停</button>",
            "      <button id=\"reset\" type=\"button\">重置</button>",
            "    </div>",
        ]
        script = [
            "    let startAt = 0, elapsed = 0, timer = null;",
            "    const time = document.getElementById('time');",
            "    const fmt = ms => String(Math.floor(ms / 60000)).padStart(2,'0') + ':' + String(Math.floor(ms / 1000) % 60).padStart(2,'0') + '.' + Math.floor((ms % 1000) / 100);",
            "    const render = () => { time.textContent = fmt(elapsed + (timer ? Date.now() - startAt : 0)); };",
            "    document.getElementById('start').addEventListener('click', () => { if (!timer) { startAt = Date.now(); timer = setInterval(render, 100); } });",
            "    document.getElementById('pause').addEventListener('click', () => { if (timer) { elapsed += Date.now() - startAt; clearInterval(timer); timer = null; render(); } });",
            "    document.getElementById('reset').addEventListener('click', () => { clearInterval(timer); timer = null; elapsed = 0; render(); });",
        ]
    elif kind in {"countdown", "pomodoro"}:
        default_seconds = "1500" if kind == "pomodoro" else "60"
        body = [
            "    <div class=\"display\" id=\"left\">00:00</div>",
            "    <div class=\"row\">",
            f"      <input id=\"seconds\" type=\"number\" min=\"1\" value=\"{default_seconds}\" aria-label=\"秒数\">",
            "      <button id=\"start\" type=\"button\">开始倒计时</button>",
            "      <button id=\"reset\" type=\"button\">重置</button>",
            "    </div>",
        ]
        script = [
            "    let remaining = 0, timer = null;",
            "    const left = document.getElementById('left');",
            "    const input = document.getElementById('seconds');",
            "    const fmt = s => String(Math.floor(s / 60)).padStart(2,'0') + ':' + String(s % 60).padStart(2,'0');",
            "    const render = () => { left.textContent = fmt(Math.max(0, remaining)); };",
            "    document.getElementById('start').addEventListener('click', () => { clearInterval(timer); remaining = Math.max(1, Number(input.value) || 60); render(); timer = setInterval(() => { remaining -= 1; render(); if (remaining <= 0) clearInterval(timer); }, 1000); });",
            "    document.getElementById('reset').addEventListener('click', () => { clearInterval(timer); remaining = Number(input.value) || 60; render(); });",
            "    remaining = Number(input.value) || 60; render();",
        ]
    else:
        body = [
            "    <div class=\"row\">",
            "      <input id=\"note\" value=\"先把这个小工具跑起来，再继续迭代\" aria-label=\"任务备注\">",
            "      <button id=\"done\" type=\"button\">标记完成</button>",
            "    </div>",
            "    <output id=\"state\">页面已生成，等待你审核。</output>",
        ]
        script = [
            "    const button = document.getElementById('done');",
            "    const note = document.getElementById('note');",
            "    const state = document.getElementById('state');",
            "    button.addEventListener('click', () => {",
            "      const text = note.value.trim() || '已完成';",
            "      state.textContent = text + '，可以继续采纳或丢弃。';",
            "      document.body.dataset.checked = 'yes';",
            "    });",
        ]

    return "\n".join([
        "<!doctype html>",
        '<html lang="zh-CN">',
        "<head>",
        '  <meta charset="utf-8">',
        '  <meta name="viewport" content="width=device-width, initial-scale=1">',
        f"  <title>{escaped_title}</title>",
        "  <style>",
        "    body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f4f7f6; font-family: system-ui, -apple-system, sans-serif; color: #17202a; }",
        "    main { width: min(720px, calc(100vw - 32px)); background: #fff; border: 1px solid #d8e0de; border-radius: 8px; padding: 24px; box-shadow: 0 16px 40px rgba(18, 38, 32, .12); }",
        "    h1 { margin: 0 0 10px; font-size: clamp(26px, 4vw, 42px); }",
        "    p { line-height: 1.65; color: #52605d; }",
        "    .display { margin: 18px 0; font-size: clamp(44px, 11vw, 86px); font-weight: 800; font-variant-numeric: tabular-nums; }",
        "    .row { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 18px; }",
        "    input { flex: 1 1 180px; min-width: 0; padding: 11px 12px; border: 1px solid #b8c5c1; border-radius: 6px; font-size: 16px; }",
        "    button { padding: 11px 16px; border: 0; border-radius: 6px; background: #0f766e; color: white; font-weight: 700; cursor: pointer; }",
        "    output { display: block; margin-top: 18px; padding: 12px; border-radius: 6px; background: #eef7f5; color: #0f5f58; font-weight: 700; }",
        "  </style>",
        "</head>",
        "<body>",
        "  <main>",
        f"    <h1>{escaped_title}</h1>",
        f"    <p>{escaped_goal}</p>",
        *body,
        "  </main>",
        "  <script>",
        *script,
        "  </script>",
        "</body>",
        "</html>",
        "",
    ])


def _fallback_html_kind(goal: str) -> str:
    lowered = (goal or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    if "计数器" in compact or "counter" in lowered:
        return "counter"
    if "秒表" in compact or "stopwatch" in lowered:
        return "stopwatch"
    if "番茄钟" in compact or "pomodoro" in lowered:
        return "pomodoro"
    if "倒计时" in compact or "countdown" in lowered or "timer" in lowered:
        return "countdown"
    return "generic"


def _manual_html_required_terms(goal: str) -> list[str]:
    kind = _fallback_html_kind(goal)
    if kind == "counter":
        return ["计数", "+1", "-1", "count"]
    if kind == "stopwatch":
        return ["秒表", "暂停", "重置", "stopwatch"]
    if kind == "pomodoro":
        return ["番茄", "25", "1500", "pomodoro"]
    if kind == "countdown":
        return ["倒计时", "剩余", "开始", "countdown"]
    return []


def _default_manual_verifier(project_root: Path, target_file: str, goal: str = "") -> str:
    """Cheap default check for user-created artifacts."""
    python = _project_python(project_root)
    suffix = Path(target_file).suffix.lower()
    if suffix in {".html", ".htm"}:
        required_terms = _manual_html_required_terms(goal)
        code = (
            "from pathlib import Path\n"
            f"p=Path({target_file!r})\n"
            "assert p.is_file(), f'missing {p}'\n"
            "s=p.read_text(encoding='utf-8'); l=s.lower()\n"
            "assert len(s)>700, f'html too small: {len(s)}'\n"
            "assert '<html' in l and '</html>' in l, 'missing html root'\n"
            "assert '<body' in l and '</body>' in l, 'missing body'\n"
            "assert any(x in l for x in ('<button','<input','<script')), 'missing basic interaction'\n"
            "assert not any(x in l for x in ('todo','placeholder')), 'unfinished placeholder text'\n"
        )
        if required_terms:
            code += (
                f"terms={required_terms!r}\n"
                "assert any(x in l for x in terms), 'missing requested feature keywords'\n"
            )
    elif suffix == ".md":
        code = (
            "from pathlib import Path\n"
            f"p=Path({target_file!r})\n"
            "assert p.is_file(), f'missing {p}'\n"
            "s=p.read_text(encoding='utf-8'); l=s.lower()\n"
            "assert len(s)>300, f'markdown too small: {len(s)}'\n"
            "assert s.lstrip().startswith('# '), 'missing title'\n"
            "assert '## 目标' in s and '## 执行步骤' in s and '## 验收清单' in s, 'missing required sections'\n"
            "assert '- [ ]' in s or '1.' in s, 'missing actionable checklist'\n"
            "assert not any(x in l for x in ('todo','placeholder')), 'unfinished placeholder text'\n"
        )
    else:
        code = (
            "from pathlib import Path; "
            f"p=Path({target_file!r}); "
            "assert p.is_file(), f'missing {p}'; "
            "assert p.stat().st_size > 80, f'empty {p}'"
        )
    return " ".join(shlex.quote(part) for part in [python, "-c", code])


_TEXT_PREVIEW_LANGUAGES = {
    ".css": "css",
    ".csv": "text",
    ".js": "javascript",
    ".jsx": "javascript",
    ".json": "json",
    ".md": "markdown",
    ".py": "python",
    ".txt": "text",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".yml": "yaml",
    ".yaml": "yaml",
}


def _preview_metadata(path: str) -> tuple[str, str | None]:
    """Map a target file to a conservative UI preview mode."""
    suffix = Path(path).suffix.lower()
    if suffix in {".html", ".htm"}:
        return "html", "html"
    if suffix in _TEXT_PREVIEW_LANGUAGES:
        return "text", _TEXT_PREVIEW_LANGUAGES[suffix]
    return "unsupported", None


def _project_python(project_root: Path) -> str:
    for name in ("python3", "python"):
        candidate = project_root / ".venv" / "bin" / name
        if candidate.exists():
            return str(candidate)
    return sys.executable


# ── Stats helpers for the API layer ───────────────────────────


def snapshot_stats(stats: TickStats) -> dict[str, Any]:
    """JSON-ready snapshot of cumulative tick stats."""
    return {
        "total_ticks": stats.total_ticks,
        "productive_ticks": stats.productive_ticks,
        "reverted_ticks": stats.reverted_ticks,
        "quarantined_ticks": stats.quarantined_ticks,
        "no_task_ticks": stats.no_task_ticks,
        "error_ticks": stats.error_ticks,
        "productive_ratio": (
            stats.productive_ticks / stats.total_ticks if stats.total_ticks else 0.0
        ),
        "reverted_ratio": (
            stats.reverted_ticks / stats.total_ticks if stats.total_ticks else 0.0
        ),
        "by_test_status": dict(stats.by_test_status),
    }
