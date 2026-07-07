"""Tests for the per-task git worktree manager."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from backend.autonomy.worktree import (
    WorktreeError,
    WorktreeManager,
    _sanitise,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A throwaway git repo with one initial commit."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@test.local")
    _git(root, "config", "user.name", "test")
    (root / "README.md").write_text("hi\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-qm", "init")
    return root


def test_sanitise_strips_unsafe_chars():
    assert _sanitise("abc/def") == "abc-def"
    assert _sanitise("../escape") == "escape"
    assert _sanitise("") == "task"
    assert _sanitise("name with spaces!") == "name-with-spaces"


def test_open_creates_worktree_and_branch(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t1")

    assert handle.path.exists()
    assert (handle.path / "README.md").exists()
    assert handle.branch == "lengxb/autonomy/t1"
    # ``git branch`` in the main repo lists the new branch.
    out = _git(repo, "branch", "--list", handle.branch)
    assert handle.branch in out


def test_open_resets_existing_worktree(repo):
    mgr = WorktreeManager(repo)
    h1 = mgr.open("t1")
    (h1.path / "scratch.txt").write_text("dirty")
    # Open again with the same id — should clean up the previous one.
    h2 = mgr.open("t1")
    assert not (h2.path / "scratch.txt").exists()
    assert h2.path.exists()


def test_commit_all_returns_sha_after_change(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-edit")
    (handle.path / "NEW.md").write_text("body\n")
    sha = mgr.commit_all(handle, "test commit")
    assert sha is not None and len(sha) == 40
    # The new commit should live on the task branch, not main.
    log_branch = _git(repo, "log", "--format=%s", handle.branch)
    assert "test commit" in log_branch
    main_log = _git(repo, "log", "--format=%s", "main")
    assert "test commit" not in main_log


def test_commit_all_returns_none_when_nothing_changed(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-noop")
    assert mgr.commit_all(handle, "no change") is None


def test_merge_branch_ff_fast_forwards_current_branch(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-merge")
    (handle.path / "README.md").write_text("hi\nmerged\n")
    sha = mgr.commit_all(handle, "reviewed change")

    merged_sha = mgr.merge_branch_ff(handle.branch)

    assert sha == merged_sha
    assert (repo / "README.md").read_text() == "hi\nmerged\n"


def test_review_diff_returns_bounded_stat_and_diff(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-review")
    (handle.path / "README.md").write_text("hi\nreviewed\n")
    sha = mgr.commit_all(handle, "review diff")

    review = mgr.review_diff(handle.branch, max_chars=10_000)

    assert review.branch == handle.branch
    assert review.head_sha == sha
    assert "README.md" in review.stat
    assert "+reviewed" in review.diff
    assert review.diff_truncated is False
    assert review.can_fast_forward is True


def test_review_branch_available_only_accepts_existing_autonomy_branch(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-available")

    assert mgr.review_branch_available(handle.branch) is True
    assert mgr.review_branch_available("main") is False
    assert mgr.review_branch_available("lengxb/autonomy/missing") is False


def test_discard_removes_worktree_and_branch(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-throwaway")
    mgr.discard(handle)
    assert not handle.path.exists()
    assert _git(repo, "branch", "--list", handle.branch) == ""


def test_discard_is_idempotent(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-twice")
    mgr.discard(handle)
    # Second discard on the already-cleaned handle should not raise.
    mgr.discard(handle)


def test_discard_task_ignores_path_outside_autonomy_dir(repo, tmp_path):
    mgr = WorktreeManager(repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("safe\n")

    mgr.discard_task("outside", path=outside, branch="not/autonomy")

    assert outside.exists()
    assert (outside / "keep.txt").exists()


def test_cleanup_stale_removes_old_dirs(repo):
    mgr = WorktreeManager(repo)
    h_fresh = mgr.open("fresh")
    h_old = mgr.open("old")
    # Backdate the "old" worktree dir by 48 hours.
    old_time = h_old.path.stat().st_mtime - 48 * 3600
    import os
    os.utime(h_old.path, (old_time, old_time))
    removed = mgr.cleanup_stale(max_age_hours=24)
    assert removed == 1
    assert not h_old.path.exists()
    assert h_fresh.path.exists()


def test_list_active(repo):
    mgr = WorktreeManager(repo)
    mgr.open("a")
    mgr.open("b")
    assert sorted(mgr.list_active()) == ["a", "b"]


def test_open_fails_loudly_on_bad_base_sha(repo):
    mgr = WorktreeManager(repo)
    with pytest.raises(WorktreeError):
        mgr.open("bad", base_sha="deadbeef0000000000000000000000000000dead")
