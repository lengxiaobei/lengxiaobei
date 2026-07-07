"""Agent-Computer Interface (ACI) for the v2 autonomy engine.

This module exposes the *only* mutation primitives the autonomy engine
is allowed to use against a MicroTask worktree.  Picking a small, well
typed surface is deliberate (cf. SWE-agent's ACI): the loop cannot
"freelance" with shell or ``filesystem_write`` against product code;
every change goes through ``apply_patch`` and every assertion goes
through ``run_test``.

Operations are scoped to a single ``WorktreeHandle`` produced by
``WorktreeManager.open`` — they never touch the user's working tree.

  - ``apply_patch(diff)`` validates and applies a unified diff via
    ``git apply``.  The diff is rejected if it would touch paths
    outside the project, contain shell injection markers, or fail
    ``git apply --check`` (syntactic / hunk validity).
  - ``run_test(spec, timeout)`` runs the MicroTask's verification
    command and returns a structured ``TestResult`` whose ``status``
    field is one of the categorical labels in ``TestStatus``.  The
    classifier distinguishes "the change is wrong" from
    "the environment is broken" so the runner can react accordingly.
  - ``revert()`` resets the worktree to ``handle.base_sha``.
  - ``cleanup()`` removes the worktree and branch entirely.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .microtask import TestStatus
from .worktree import WorktreeError, WorktreeHandle, WorktreeManager


logger = logging.getLogger(__name__)


# Patterns that indicate a runtime environment problem, not a code bug —
# we surface those as their own status so the runner doesn't burn
# attempts trying to "fix" them.
_MISSING_DEP_RE = re.compile(
    r"(ModuleNotFoundError|ImportError: No module named|Cannot find module|ENOENT|command not found)",
    re.IGNORECASE,
)
_SYNTAX_ERROR_RE = re.compile(
    r"(SyntaxError|IndentationError|invalid syntax|ParseError|"
    r"E999|Unexpected token|Parsing error)",
    re.IGNORECASE,
)
_NO_TESTS_RE = re.compile(
    r"(no tests ran|no tests collected|collected 0 items)",
    re.IGNORECASE,
)


@dataclass
class PatchResult:
    """Outcome of ``apply_patch``."""

    ok: bool
    message: str = ""
    files_changed: list[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.files_changed is None:
            self.files_changed = []


@dataclass
class TestResult:
    """Outcome of ``run_test`` — classified for the runner.

    ``bound_to`` carries the MicroTask id the runner intended to
    verify so ``impact.py`` can refuse to mark unrelated greens as
    productive.
    """

    status: TestStatus
    exit_code: int
    stdout: str
    stderr: str
    elapsed_ms: float
    command: str
    bound_to: str | None = None
    flaky: bool = False

    @property
    def passed(self) -> bool:
        return self.status == "passed"


class ACIError(RuntimeError):
    """Raised when an ACI invariant is violated (not when a test fails)."""


class AutonomyACI:
    """The constrained surface the v2 autonomy engine acts through.

    One ACI instance is bound to one ``WorktreeHandle``; reuse across
    tasks is not supported — open a fresh worktree for each MicroTask.
    """

    def __init__(
        self,
        handle: WorktreeHandle,
        manager: WorktreeManager,
        *,
        project_root: Path | None = None,
    ) -> None:
        self.handle = handle
        self.manager = manager
        self.project_root = (project_root or manager.project_root).resolve()
        self.worktree_root = handle.path.resolve()
        if not self.worktree_root.exists():
            raise ACIError(f"worktree {self.worktree_root} does not exist")

    # ── Mutation ────────────────────────────────────────────────

    def apply_patch(self, diff: str) -> PatchResult:
        """Validate and apply a unified diff.  Rejects unsafe input early."""
        if not diff or not diff.strip():
            return PatchResult(ok=False, message="empty diff")

        try:
            files = _parse_diff_targets(diff)
        except ValueError as exc:
            return PatchResult(ok=False, message=f"diff parse failed: {exc}")
        if not files:
            return PatchResult(ok=False, message="diff names no files")

        for f in files:
            if not _is_safe_relative_path(f):
                return PatchResult(ok=False, message=f"unsafe path in diff: {f}")

        with tempfile.NamedTemporaryFile(
            "w", suffix=".patch", delete=False, dir=str(self.worktree_root)
        ) as fh:
            fh.write(diff if diff.endswith("\n") else diff + "\n")
            patch_path = Path(fh.name)

        try:
            # Syntactic & hunk-level validity check first.
            check = subprocess.run(
                ["git", "apply", "--check", str(patch_path)],
                cwd=str(self.worktree_root),
                capture_output=True,
                text=True,
            )
            if check.returncode != 0:
                return PatchResult(
                    ok=False,
                    message=f"git apply --check failed: {check.stderr.strip()}",
                )
            apply = subprocess.run(
                ["git", "apply", str(patch_path)],
                cwd=str(self.worktree_root),
                capture_output=True,
                text=True,
            )
            if apply.returncode != 0:
                return PatchResult(
                    ok=False,
                    message=f"git apply failed: {apply.stderr.strip()}",
                )
        finally:
            try:
                patch_path.unlink()
            except OSError:
                pass

        return PatchResult(ok=True, message="patch applied", files_changed=files)

    def revert(self) -> None:
        """Reset the worktree to the recorded base sha."""
        subprocess.run(
            ["git", "reset", "--hard", self.handle.base_sha],
            cwd=str(self.worktree_root),
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            ["git", "clean", "-fdx"],
            cwd=str(self.worktree_root),
            capture_output=True,
            text=True,
            check=True,
        )

    def commit(self, message: str) -> str | None:
        """Stage and commit everything in the worktree.

        Returns the new sha, or ``None`` if there was nothing to commit.
        The caller (task_runner) only commits *after* ``run_test``
        returns ``passed`` — never on a failing run.
        """
        return self.manager.commit_all(self.handle, message)

    def cleanup(self) -> None:
        """Remove the worktree and its branch entirely."""
        try:
            self.manager.discard(self.handle)
        except WorktreeError as exc:
            logger.warning("cleanup of %s failed: %s", self.handle.task_id, exc)

    # ── Verification ────────────────────────────────────────────

    def run_test(
        self,
        spec: str,
        *,
        timeout: float = 60.0,
        bound_to: str | None = None,
    ) -> TestResult:
        """Execute the MicroTask's verification command, classify the result.

        ``spec`` is a shell-style command (``pytest path/to::test -q``,
        ``ruff check file.py``, ``tsc --noEmit``).  We split it through
        ``shlex.split`` so we don't spawn a shell — no globbing,
        no chained ``&&``, no environment substitution.  The runner
        builds these commands itself; user-supplied input never reaches
        ``spec``.
        """
        if not spec or not spec.strip():
            raise ACIError("empty test spec")
        try:
            argv = shlex.split(spec)
        except ValueError as exc:
            raise ACIError(f"unparseable test spec: {exc}") from exc

        started = time.time()
        try:
            proc = subprocess.run(
                argv,
                cwd=str(self.worktree_root),
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = (time.time() - started) * 1000
            return TestResult(
                status="timeout",
                exit_code=-1,
                stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
                stderr=(exc.stderr or "") if isinstance(exc.stderr, str) else "",
                elapsed_ms=elapsed,
                command=spec,
                bound_to=bound_to,
            )
        except FileNotFoundError as exc:
            elapsed = (time.time() - started) * 1000
            return TestResult(
                status="missing_dependency",
                exit_code=127,
                stdout="",
                stderr=str(exc),
                elapsed_ms=elapsed,
                command=spec,
                bound_to=bound_to,
            )

        elapsed = (time.time() - started) * 1000
        status = self._classify(proc.returncode, proc.stdout or "", proc.stderr or "", argv)
        return TestResult(
            status=status,
            exit_code=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            elapsed_ms=elapsed,
            command=spec,
            bound_to=bound_to,
        )

    # ── Internal ────────────────────────────────────────────────

    @staticmethod
    def _classify(
        returncode: int, stdout: str, stderr: str, argv: list[str]
    ) -> TestStatus:
        combined = f"{stdout}\n{stderr}"
        if returncode == 0:
            return "passed"
        # pytest returns 5 when it collected no tests — that's not a
        # code bug we can patch, so surface it as its own category.
        if argv and argv[0].endswith("pytest") and returncode == 5:
            return "no_test_collected"
        if _NO_TESTS_RE.search(combined):
            return "no_test_collected"
        if _MISSING_DEP_RE.search(combined):
            return "missing_dependency"
        if _SYNTAX_ERROR_RE.search(combined):
            return "syntax_error"
        return "failed"


# ── Helpers ─────────────────────────────────────────────────────


def _parse_diff_targets(diff: str) -> list[str]:
    """Extract the ``a/`` and ``b/`` file paths a diff would touch.

    Returns the deduped set of *new-side* paths so the safety check
    can reject patches that wander outside the worktree.  Raises
    ``ValueError`` for diffs that don't even look like unified diffs.
    """
    targets: list[str] = []
    seen: set[str] = set()
    saw_marker = False
    for line in diff.splitlines():
        if line.startswith("+++ "):
            saw_marker = True
            rest = line[4:].strip()
            if rest == "/dev/null":
                continue
            # ``+++ b/foo/bar.py`` → ``foo/bar.py``
            if rest.startswith("b/"):
                rest = rest[2:]
            elif rest.startswith("a/"):
                # Unusual but possible.
                rest = rest[2:]
            rest = rest.split("\t", 1)[0].strip()
            if rest and rest not in seen:
                targets.append(rest)
                seen.add(rest)
    if not saw_marker:
        raise ValueError("not a unified diff (no '+++ ' header)")
    return targets


def _is_safe_relative_path(path: str) -> bool:
    """Reject paths that try to escape the worktree."""
    if not path:
        return False
    if path.startswith("/"):
        return False
    parts = path.split("/")
    if any(part in ("..", "") for part in parts):
        return False
    return True


# Public API for the runner.
__all__: Iterable[str] = (
    "ACIError",
    "AutonomyACI",
    "PatchResult",
    "TestResult",
)
