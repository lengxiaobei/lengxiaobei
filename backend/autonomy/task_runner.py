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

import logging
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

                try:
                    diff = self.patch_generator(task, ctx) or ""
                except Exception as exc:  # noqa: BLE001
                    logger.warning("patch generator raised for %s iter=%d: %s",
                                   task.id, iteration, exc)
                    diff = ""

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
