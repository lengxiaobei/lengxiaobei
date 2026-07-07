"""Git worktree manager for autonomy task isolation.

Every MicroTask runs in its **own worktree on its own branch**, so a
failed attempt cannot touch the user's working tree and a successful
patch is naturally bundled as a reviewable branch.

  - worktrees live under a runtime-managed worktree directory
  - branches are named ``lengxb/autonomy/<task_id>``
  - ``open`` creates both; ``commit_all`` stages-and-commits in the
    worktree; ``discard`` deletes the worktree and removes the branch;
    ``cleanup_stale`` is the periodic janitor for crashed runs.

The manager is intentionally a thin wrapper over the ``git`` CLI — no
extra dependency, no in-process git state to coordinate.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


logger = logging.getLogger(__name__)


_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitise(task_id: str) -> str:
    """Constrain task ids to characters safe for branch & dir names."""
    cleaned = _SAFE_ID_RE.sub("-", (task_id or "").strip()).strip("-_.")
    return cleaned or "task"


def _normalise_repo_path(path: str) -> str:
    """Validate a repo-relative path before reading a review artifact."""
    raw = " ".join((path or "").split()).strip()
    if not raw:
        raise WorktreeError("artifact path is empty")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise WorktreeError("artifact path must be relative")
    if any(part in ("", ".", "..") for part in candidate.parts):
        raise WorktreeError("artifact path cannot contain .. or empty segments")
    return candidate.as_posix()


class WorktreeError(RuntimeError):
    """Raised when a git worktree operation fails."""


@dataclass
class WorktreeHandle:
    """Result of ``WorktreeManager.open``.  All paths are absolute."""

    task_id: str
    path: Path
    branch: str
    base_sha: str


@dataclass
class ReviewDiff:
    """Read-only diff snapshot for a pending-review task branch."""

    branch: str
    base_sha: str
    head_sha: str
    stat: str
    diff: str
    diff_truncated: bool
    can_fast_forward: bool

    def to_dict(self) -> dict:
        return {
            "branch": self.branch,
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "stat": self.stat,
            "diff": self.diff,
            "diff_truncated": self.diff_truncated,
            "can_fast_forward": self.can_fast_forward,
        }


@dataclass
class ReviewFile:
    """Bounded file snapshot from a pending-review task artifact."""

    path: str
    size: int
    content: str
    content_truncated: bool

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "size": self.size,
            "content": self.content,
            "content_truncated": self.content_truncated,
        }


class WorktreeManager:
    """Open / commit / discard isolated git worktrees per MicroTask."""

    base_dir_name = Path(".autonomy") / "worktrees"
    branch_prefix = "lengxb/autonomy/"

    def __init__(self, project_root: Path, worktree_root: Path | None = None):
        self.project_root = Path(project_root).resolve()
        if worktree_root is None:
            self.wt_base = self.project_root / self.base_dir_name
        else:
            root = Path(worktree_root)
            self.wt_base = root if root.is_absolute() else self.project_root / root
            self.wt_base = self.wt_base.resolve()
        self.wt_base.mkdir(parents=True, exist_ok=True)

    # ── Public API ─────────────────────────────────────────────

    def open(self, task_id: str, base_sha: str | None = None) -> WorktreeHandle:
        """Create (or reset) a worktree+branch pair for the task.

        If a worktree already exists for this id (e.g. from a crashed
        previous attempt) it is discarded first so the new attempt
        starts from a known clean state.
        """
        safe = _sanitise(task_id)
        path = self.wt_base / safe
        branch = self.branch_prefix + safe

        if path.exists():
            logger.info("worktree %s already present, discarding stale copy", safe)
            self._force_discard(path, branch)

        sha = base_sha or self._git_out("rev-parse", "HEAD").strip()

        # Reuse the branch name from a prior aborted run instead of erroring.
        if self._branch_exists(branch):
            self._git("branch", "-D", branch)

        self._git("worktree", "add", "-b", branch, str(path), sha)
        return WorktreeHandle(task_id=task_id, path=path, branch=branch, base_sha=sha)

    def commit_all(self, handle: WorktreeHandle, message: str) -> str | None:
        """Stage everything in the worktree and commit.

        Returns the new commit sha, or ``None`` if there was nothing to
        commit (so the caller can treat the no-op cleanly).
        """
        self._git_in(handle.path, "add", "-A")
        # ``diff --cached --quiet`` exits 0 when there is nothing staged.
        result = self._git_in(
            handle.path, "diff", "--cached", "--quiet", check=False
        )
        if result.returncode == 0:
            return None
        # ``commit`` with a deterministic identity so audit trails read
        # back consistently across hosts.
        self._git_in(
            handle.path,
            "-c", "user.email=autonomy@lengxiaobei.local",
            "-c", "user.name=lengxiaobei-autonomy",
            "commit", "-m", message,
        )
        return self._git_out_in(handle.path, "rev-parse", "HEAD").strip()

    def discard(self, handle: WorktreeHandle) -> None:
        """Remove the worktree and delete the branch.

        Use after a failed attempt so the queue can retry from a fresh
        base.  Safe to call multiple times.
        """
        self._force_discard(handle.path, handle.branch)

    def discard_task(
        self,
        task_id: str,
        *,
        path: str | Path | None = None,
        branch: str | None = None,
    ) -> None:
        """Remove a task worktree/branch from persisted task metadata.

        The stored path is treated as advisory only.  We constrain it to
        the autonomy worktree directory so a corrupted DB row cannot ask
        the janitor to delete an arbitrary path.
        """
        safe = _sanitise(task_id)
        task_path = self._task_path_from_metadata(safe, path)
        task_branch = branch if branch and branch.startswith(self.branch_prefix) else self.branch_prefix + safe
        self._force_discard(task_path, task_branch)

    def merge_branch_ff(self, branch: str) -> str:
        """Fast-forward the current checkout to a reviewed task branch.

        This is intentionally strict.  If the current branch has moved,
        or local changes would be overwritten, git refuses the merge and
        the caller keeps the task in ``pending_review``.
        """
        if not branch.startswith(self.branch_prefix):
            raise WorktreeError(f"refusing non-autonomy branch: {branch}")
        if not self._branch_exists(branch):
            raise WorktreeError(f"branch not found: {branch}")
        self._git("merge", "--ff-only", branch)
        return self._git_out("rev-parse", "HEAD").strip()

    def review_branch_available(self, branch: str | None) -> bool:
        """Whether a stored review branch still exists and is ours."""
        if not branch or not branch.startswith(self.branch_prefix):
            return False
        return self._branch_exists(branch)

    def review_diff(self, branch: str, *, max_chars: int = 20000) -> ReviewDiff:
        """Return a bounded read-only diff for a review branch."""
        if not branch.startswith(self.branch_prefix):
            raise WorktreeError(f"refusing non-autonomy branch: {branch}")
        if not self._branch_exists(branch):
            raise WorktreeError(f"branch not found: {branch}")

        base = self._git_out("merge-base", "HEAD", branch).strip()
        head = self._git_out("rev-parse", branch).strip()
        spec = f"{base}..{branch}"
        stat = self._git_out("diff", "--stat", "--find-renames", spec)
        diff = self._git_out("diff", "--find-renames", "--no-ext-diff", spec)
        max_chars = max(1000, int(max_chars or 20000))
        truncated = len(diff) > max_chars
        if truncated:
            diff = diff[:max_chars] + "\n… diff truncated …\n"
        can_ff = self._git(
            "merge-base", "--is-ancestor", "HEAD", branch, check=False
        ).returncode == 0
        return ReviewDiff(
            branch=branch,
            base_sha=base,
            head_sha=head,
            stat=stat,
            diff=diff,
            diff_truncated=truncated,
            can_fast_forward=can_ff,
        )

    def review_file(
        self,
        task_id: str,
        file_path: str,
        *,
        worktree_path: str | Path | None = None,
        branch: str | None = None,
        max_chars: int = 60000,
    ) -> ReviewFile:
        """Return a bounded read-only file snapshot for a review artifact."""
        safe = _sanitise(task_id)
        rel_path = _normalise_repo_path(file_path)
        limit = min(max(int(max_chars or 60000), 1000), 200000)
        task_path = self._task_path_from_metadata(safe, worktree_path)

        if task_path.exists():
            root = task_path.resolve()
            candidate = (root / rel_path).resolve()
            try:
                candidate.relative_to(root)
            except ValueError as exc:
                raise WorktreeError("refusing file outside review worktree") from exc
            if not candidate.is_file():
                raise WorktreeError(f"file not found in review worktree: {rel_path}")
            size = candidate.stat().st_size
            with candidate.open("r", encoding="utf-8", errors="replace") as handle:
                content = handle.read(limit + 1)
            truncated = len(content) > limit
            if truncated:
                content = content[:limit]
            return ReviewFile(
                path=rel_path,
                size=size,
                content=content,
                content_truncated=truncated,
            )

        if not branch:
            raise WorktreeError("review worktree missing")
        if not branch.startswith(self.branch_prefix):
            raise WorktreeError(f"refusing non-autonomy branch: {branch}")
        if not self._branch_exists(branch):
            raise WorktreeError(f"branch not found: {branch}")

        content = self._git_out("show", f"{branch}:{rel_path}")
        size = len(content.encode("utf-8", errors="replace"))
        truncated = len(content) > limit
        if truncated:
            content = content[:limit]
        return ReviewFile(
            path=rel_path,
            size=size,
            content=content,
            content_truncated=truncated,
        )

    def cleanup_stale(self, max_age_hours: float = 24.0) -> int:
        """Remove worktrees whose directory mtime is older than the bound.

        Returns the number of directories removed.  Defensive: any
        worktree we created and crashed before tearing down would
        otherwise pile up indefinitely under ``.autonomy/worktrees/``.
        """
        if not self.wt_base.exists():
            return 0
        cutoff = time.time() - max_age_hours * 3600
        removed = 0
        for child in self.wt_base.iterdir():
            if not child.is_dir():
                continue
            try:
                mtime = child.stat().st_mtime
            except OSError:
                continue
            if mtime > cutoff:
                continue
            branch = self.branch_prefix + child.name
            self._force_discard(child, branch)
            removed += 1
        return removed

    def list_active(self) -> list[str]:
        """Return the task ids of currently-open worktrees."""
        if not self.wt_base.exists():
            return []
        return sorted(p.name for p in self.wt_base.iterdir() if p.is_dir())

    # ── Internal helpers ───────────────────────────────────────

    def _force_discard(self, path: Path, branch: str) -> None:
        # ``worktree remove --force`` cleans git's bookkeeping; falling
        # back to a recursive rmtree handles the case where git's record
        # is already gone (e.g. user wiped .git/worktrees).
        if path.exists():
            self._git("worktree", "remove", "--force", str(path), check=False)
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
        # Always try to prune leftovers and delete the branch — both are
        # no-ops if already clean.
        self._git("worktree", "prune", check=False)
        if self._branch_exists(branch):
            self._git("branch", "-D", branch, check=False)

    def _task_path_from_metadata(self, safe_task_id: str, path: str | Path | None) -> Path:
        fallback = self.wt_base / safe_task_id
        if path is None:
            return fallback
        try:
            candidate = Path(path).expanduser().resolve()
            base = self.wt_base.resolve()
            candidate.relative_to(base)
        except (OSError, ValueError):
            return fallback
        if candidate.name != safe_task_id:
            return fallback
        return candidate

    def _branch_exists(self, branch: str) -> bool:
        result = self._git(
            "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False
        )
        return result.returncode == 0

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return self._run(self.project_root, ["git", *args], check=check)

    def _git_in(self, cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return self._run(cwd, ["git", *args], check=check)

    def _git_out(self, *args: str) -> str:
        """Run a git command at project root and return its stdout."""
        return self._git(*args).stdout or ""

    def _git_out_in(self, cwd: Path, *args: str) -> str:
        """Run a git command in ``cwd`` and return its stdout."""
        return self._git_in(cwd, *args).stdout or ""

    @staticmethod
    def _run(cwd: Path, cmd: list[str], *, check: bool) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
        )
        if check and proc.returncode != 0:
            raise WorktreeError(
                f"{' '.join(cmd)} failed (rc={proc.returncode}): "
                f"{proc.stderr.strip() or proc.stdout.strip()}"
            )
        return proc
