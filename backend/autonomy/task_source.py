"""Generate MicroTasks from concrete project signals.

Three sources are wired in for the v2 autonomy engine:

  - ``FailureEventSource`` turns user-visible failure events into concrete
    MicroTasks through a rule-based classifier.

  - ``PytestLastFailedSource`` reads pytest's lastfailed cache under
    ``data/pytest_cache`` first, with a legacy ``.pytest_cache`` fallback.
    It confirms each cached nodeid still points to an existing, currently
    failing test before turning it into a MicroTask.

  - ``RuffSource`` runs ``ruff check --output-format json`` against
    ``backend/`` and produces one MicroTask per (file, rule) pair.

A discovery cycle calls every wired source, dedups via
``MicroTaskStore.upsert_pending`` (deterministic id), and returns the
count of newly inserted tasks.  Discovery never overwrites in-flight
tasks; it only adds work.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .failure_event import (
    FailureEventJournal,
    FailureTaskOutcomeJournal,
    classify_failure_event,
    summarize_failure_learning,
    verification_for_failure_class,
)
from .microtask import MicroTask, MicroTaskStore, make_microtask


logger = logging.getLogger(__name__)


# ── Base ─────────────────────────────────────────────────────────


class TaskSource:
    """A source of MicroTask candidates.  Subclasses implement ``discover``."""

    source_type: str = "generic"

    def discover(self, project_root: Path) -> list[MicroTask]:
        raise NotImplementedError


# ── pytest --lf ──────────────────────────────────────────────────


class PytestLastFailedSource(TaskSource):
    """Surface the most recent set of failed tests as MicroTasks.

    ``lastfailed`` is a hint, not truth: pytest keeps stale nodeids when
    tests were renamed, deleted, or no longer collect.  Discovery therefore
    validates file existence and runs the specific nodeid before queuing it.
    Only a currently red test becomes work.
    """

    source_type = "failing_test"
    cache_path = Path("data/pytest_cache/v/cache/lastfailed")
    legacy_cache_path = Path(".pytest_cache/v/cache/lastfailed")

    def __init__(
        self,
        *,
        confirm_current_failure: bool = True,
        pytest_command: list[str] | None = None,
        verify_timeout_sec: float = 20.0,
    ) -> None:
        self.confirm_current_failure = confirm_current_failure
        self.pytest_command = pytest_command
        self.verify_timeout_sec = verify_timeout_sec

    def discover(self, project_root: Path) -> list[MicroTask]:
        project_root = Path(project_root)
        pytest_command = self.pytest_command or self._pytest_command(project_root)
        cache = self._cache_file(project_root)
        if not cache.exists():
            return []
        try:
            raw = json.loads(cache.read_text(encoding="utf-8") or "{}")
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("pytest lastfailed cache unreadable: %s", exc)
            return []

        tasks: list[MicroTask] = []
        for nodeid, _was_failed in raw.items():
            if not _was_failed:
                continue
            target_file = nodeid.split("::", 1)[0]
            if not self._target_file_exists(project_root, target_file):
                logger.info("skipping stale pytest cache entry with missing file: %s", nodeid)
                continue
            if self.confirm_current_failure and not self._nodeid_still_fails(
                project_root, nodeid, pytest_command
            ):
                logger.info("skipping stale pytest cache entry that is not currently failing: %s", nodeid)
                continue
            tasks.append(
                make_microtask(
                    source_type=self.source_type,
                    target_file=target_file,
                    verifiable_by=self._verification_spec(pytest_command, nodeid),
                    acceptance="exit_code==0",
                    error_message=f"pytest lastfailed: {nodeid}",
                )
            )
        return tasks

    @staticmethod
    def _target_file_exists(project_root: Path, target_file: str) -> bool:
        if not target_file:
            return False
        try:
            candidate = (project_root / target_file).resolve()
            candidate.relative_to(project_root.resolve())
        except (OSError, ValueError):
            return False
        return candidate.is_file()

    @staticmethod
    def _pytest_command(project_root: Path) -> list[str]:
        for name in ("python3", "python"):
            candidate = project_root / ".venv" / "bin" / name
            if candidate.exists():
                return [str(candidate), "-m", "pytest"]
        pytest_binary = shutil.which("pytest")
        if pytest_binary:
            return [pytest_binary]
        return [sys.executable, "-m", "pytest"]

    @staticmethod
    def _verification_spec(pytest_command: list[str], nodeid: str) -> str:
        return " ".join(shlex.quote(part) for part in [*pytest_command, nodeid, "-q"])

    def _nodeid_still_fails(
        self,
        project_root: Path,
        nodeid: str,
        pytest_command: list[str],
    ) -> bool:
        try:
            proc = subprocess.run(
                [*pytest_command, nodeid, "-q"],
                capture_output=True,
                text=True,
                cwd=str(project_root),
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=self.verify_timeout_sec,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            logger.warning("pytest failure confirmation skipped for %s: %s", nodeid, exc)
            return False
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        if "No module named pytest" in combined:
            logger.warning("pytest failure confirmation skipped for %s: pytest unavailable", nodeid)
            return False
        return proc.returncode == 1

    def _cache_file(self, project_root: Path) -> Path:
        preferred = project_root / self.cache_path
        if preferred.exists():
            return preferred
        return project_root / self.legacy_cache_path


# ── ruff lint ────────────────────────────────────────────────────


class RuffSource(TaskSource):
    """Surface ruff lint findings under ``backend/`` as MicroTasks.

    One task per (file, rule) pair — collapsing multiple violations of
    the same rule in the same file keeps the queue tractable.  The
    verification command runs ruff only against the affected file so
    fixing one violation can flip the task green without forcing a
    repo-wide lint pass.
    """

    source_type = "lint"
    scope = "backend"

    def __init__(self, *, ruff_binary: str | None = None) -> None:
        self.ruff_binary = ruff_binary or shutil.which("ruff") or "ruff"

    def discover(self, project_root: Path) -> list[MicroTask]:
        scope_dir = project_root / self.scope
        if not scope_dir.exists():
            return []
        try:
            proc = subprocess.run(
                [self.ruff_binary, "check", "--output-format", "json", str(scope_dir)],
                capture_output=True,
                text=True,
                cwd=str(project_root),
                timeout=60,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            logger.warning("ruff discovery skipped: %s", exc)
            return []

        # ruff exits non-zero when violations exist; we only care about
        # parseable JSON output.
        try:
            findings = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            logger.warning("ruff JSON parse failed; stdout head: %s", (proc.stdout or "")[:120])
            return []

        # Collapse to one task per (file, rule).  We keep the first
        # message we saw for that pair as the error_message so the
        # operator UI shows something meaningful.
        seen: dict[tuple[str, str], dict[str, Any]] = {}
        for f in findings:
            file_path = f.get("filename") or ""
            rel = self._relative(project_root, file_path)
            code = (f.get("code") or "ruff").strip()
            key = (rel, code)
            if key in seen:
                continue
            msg = (f.get("message") or "").strip()
            seen[key] = {"file": rel, "code": code, "message": msg}

        tasks: list[MicroTask] = []
        for entry in seen.values():
            tasks.append(
                make_microtask(
                    source_type=self.source_type,
                    target_file=entry["file"],
                    verifiable_by=(
                        f"{self.ruff_binary} check --no-fix --output-format concise {entry['file']}"
                    ),
                    acceptance="exit_code==0",
                    error_message=f"{entry['code']}: {entry['message']}",
                )
            )
        return tasks

    @staticmethod
    def _relative(project_root: Path, file_path: str) -> str:
        if not file_path:
            return ""
        try:
            return str(Path(file_path).resolve().relative_to(project_root.resolve()))
        except ValueError:
            return file_path


# ── FailureEvent → MicroTask ────────────────────────────────────


class FailureEventSource(TaskSource):
    """Turn user-visible failure events into concrete improvement tasks."""

    source_type = "failure_event"

    def __init__(
        self,
        journal_path: str | Path = Path("data/failure_events.jsonl"),
        *,
        outcome_journal_path: str | Path = Path("data/autonomy/failure_task_outcomes.jsonl"),
        limit: int = 100,
    ) -> None:
        self.journal_path = Path(journal_path)
        self.outcome_journal_path = Path(outcome_journal_path)
        self.limit = limit
        self.last_skipped: list[dict[str, Any]] = []

    def discover(self, project_root: Path) -> list[MicroTask]:
        self.last_skipped = []
        journal_path = self.journal_path
        if not journal_path.is_absolute():
            journal_path = Path(project_root) / journal_path
        outcome_path = self.outcome_journal_path
        if not outcome_path.is_absolute():
            outcome_path = Path(project_root) / outcome_path
        events = FailureEventJournal(journal_path).recent(limit=self.limit)
        outcomes = FailureTaskOutcomeJournal(outcome_path).recent(limit=self.limit)
        learning = summarize_failure_learning(events, outcomes)
        learning_by_class = {
            item["failure_class"]: item
            for item in learning.get("classes", [])
            if isinstance(item, dict)
        }
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for event in events:
            classification = classify_failure_event(event)
            if not classification.actionable:
                continue
            target_file = classification.suspected_owner
            if not target_file or not self._target_exists(project_root, target_file):
                logger.info("skipping failure event with missing owner: %s", target_file)
                continue
            verification = verification_for_failure_class(classification.failure_class)
            key = (classification.failure_class, target_file, verification)
            bucket = grouped.setdefault(
                key,
                {
                    "classification": classification,
                    "events": [],
                },
            )
            bucket["events"].append(event)

        tasks: list[MicroTask] = []
        for (failure_class, target_file, verification), bucket in grouped.items():
            classification = bucket["classification"]
            bucket_events = bucket["events"]
            learning_item = learning_by_class.get(failure_class, {})
            covered_ids = set(learning_item.get("covered_failure_ids") or [])
            learning_status = str(learning_item.get("status") or "open")
            if learning_status == "partially_covered":
                bucket_events = [
                    event for event in bucket_events
                    if event.id not in covered_ids
                ]
                if not bucket_events:
                    learning_status = "covered"
            failure_ids = [event.id for event in bucket_events if event.id]
            if learning_status in {"covered", "stalled", "regressed"}:
                self.last_skipped.append({
                    "source_type": self.source_type,
                    "failure_class": failure_class,
                    "target_file": target_file,
                    "status": learning_status,
                    "reason": (
                        "requires_rediagnosis"
                        if learning_status == "regressed"
                        else "already_covered"
                        if learning_status == "covered"
                        else "requires_split_or_manual_review"
                    ),
                    "failure_ids": failure_ids[:20],
                    "linked_failure_count": len(bucket_events),
                })
                continue
            sources = sorted({event.source for event in bucket_events})
            tasks.append(
                make_microtask(
                    source_type=self.source_type,
                    target_file=target_file,
                    verifiable_by=verification,
                    acceptance=(
                        "add or update a focused regression, then make the verification command pass"
                    ),
                    error_message=(
                        f"{failure_class}:{target_file}\n"
                        f"reason={classification.reason}\n"
                        f"owner={classification.suspected_owner}\n"
                        f"failure_ids={','.join(failure_ids[:20])}\n"
                        f"linked_failure_count={len(bucket_events)}\n"
                        f"sources={','.join(sources)}\n"
                        "regression_required=1"
                    ),
                    max_attempts=2,
                )
            )
        return tasks

    @staticmethod
    def _target_exists(project_root: Path, target_file: str) -> bool:
        try:
            path = (Path(project_root) / target_file).resolve()
            path.relative_to(Path(project_root).resolve())
        except (OSError, ValueError):
            return False
        return path.is_file()


# ── Orchestrator ─────────────────────────────────────────────────


@dataclass
class DiscoveryReport:
    """Outcome of one discovery cycle."""

    discovered: int           # candidates emitted by sources
    inserted: int             # new pending rows actually written
    by_source: dict[str, int]
    skipped: list[dict[str, Any]] = field(default_factory=list)


class TaskDiscovery:
    """Run every wired source and persist new candidates."""

    def __init__(
        self,
        store: MicroTaskStore,
        project_root: Path,
        sources: list[TaskSource] | None = None,
    ) -> None:
        self.store = store
        self.project_root = Path(project_root)
        self.sources = sources or [FailureEventSource(), PytestLastFailedSource(), RuffSource()]

    def run(self, *, source_types: set[str] | None = None) -> DiscoveryReport:
        discovered = 0
        inserted = 0
        by_source: dict[str, int] = {}
        skipped: list[dict[str, Any]] = []
        for source in self.sources:
            if source_types is not None and source.source_type not in source_types:
                continue
            try:
                candidates = source.discover(self.project_root)
            except Exception as exc:  # noqa: BLE001 — one bad source shouldn't kill the cycle
                logger.warning("source %s failed: %s", source.source_type, exc)
                continue
            source_skipped = getattr(source, "last_skipped", [])
            if isinstance(source_skipped, list):
                skipped.extend(source_skipped)
            discovered += len(candidates)
            new_count = 0
            for task in candidates:
                _, created = self.store.upsert_pending(task)
                if created:
                    new_count += 1
            inserted += new_count
            by_source[source.source_type] = new_count
        return DiscoveryReport(
            discovered=discovered,
            inserted=inserted,
            by_source=by_source,
            skipped=skipped,
        )
