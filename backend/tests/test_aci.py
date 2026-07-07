"""Tests for the Autonomy ACI (apply_patch + run_test + revert)."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from backend.autonomy.aci import (
    ACIError,
    AutonomyACI,
    _is_safe_relative_path,
    _parse_diff_targets,
)
from backend.autonomy.worktree import WorktreeManager


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@test.local")
    _git(root, "config", "user.name", "test")
    (root / "hello.py").write_text("def hello():\n    return 'old'\n")
    _git(root, "add", "hello.py")
    _git(root, "commit", "-qm", "init")
    return root


@pytest.fixture
def aci(repo):
    mgr = WorktreeManager(repo)
    handle = mgr.open("t-apply")
    return AutonomyACI(handle, mgr)


# ── Diff parsing helpers ────────────────────────────────────────


def test_parse_diff_targets_collects_b_side():
    diff = textwrap.dedent(
        """\
        diff --git a/x.py b/x.py
        --- a/x.py
        +++ b/x.py
        @@ -1 +1 @@
        -old
        +new
        """
    )
    assert _parse_diff_targets(diff) == ["x.py"]


def test_parse_diff_targets_handles_new_file():
    diff = textwrap.dedent(
        """\
        diff --git a/new.py b/new.py
        --- /dev/null
        +++ b/new.py
        @@ -0,0 +1 @@
        +hi
        """
    )
    assert _parse_diff_targets(diff) == ["new.py"]


def test_parse_diff_targets_rejects_non_diff():
    with pytest.raises(ValueError):
        _parse_diff_targets("just a commit message")


def test_is_safe_relative_path():
    assert _is_safe_relative_path("backend/x.py")
    assert not _is_safe_relative_path("../escape.py")
    assert not _is_safe_relative_path("/etc/passwd")
    assert not _is_safe_relative_path("")
    assert not _is_safe_relative_path("backend/../etc")


# ── apply_patch ─────────────────────────────────────────────────


def test_apply_patch_accepts_valid_diff(aci):
    diff = textwrap.dedent(
        """\
        diff --git a/hello.py b/hello.py
        --- a/hello.py
        +++ b/hello.py
        @@ -1,2 +1,2 @@
         def hello():
        -    return 'old'
        +    return 'new'
        """
    )
    result = aci.apply_patch(diff)
    assert result.ok, result.message
    assert (aci.worktree_root / "hello.py").read_text() == "def hello():\n    return 'new'\n"
    assert result.files_changed == ["hello.py"]


def test_apply_patch_rejects_empty(aci):
    assert aci.apply_patch("").ok is False
    assert aci.apply_patch("   \n  ").ok is False


def test_apply_patch_rejects_escape(aci):
    diff = textwrap.dedent(
        """\
        diff --git a/../escape.py b/../escape.py
        --- a/../escape.py
        +++ b/../escape.py
        @@ -0,0 +1 @@
        +pwn
        """
    )
    r = aci.apply_patch(diff)
    assert r.ok is False
    assert "unsafe path" in r.message


def test_apply_patch_rejects_malformed_diff(aci):
    r = aci.apply_patch("not a patch")
    assert r.ok is False


def test_apply_patch_rejects_unappliable_diff(aci):
    """A syntactically-valid diff whose context doesn't match the file."""
    diff = textwrap.dedent(
        """\
        diff --git a/hello.py b/hello.py
        --- a/hello.py
        +++ b/hello.py
        @@ -1,2 +1,2 @@
         def something_else():
        -    return 'old'
        +    return 'new'
        """
    )
    r = aci.apply_patch(diff)
    assert r.ok is False
    assert "git apply" in r.message


# ── run_test classification ────────────────────────────────────


def test_run_test_passed_for_zero_exit(aci):
    r = aci.run_test("python3 -c 'pass'", bound_to="t1")
    assert r.passed
    assert r.status == "passed"
    assert r.bound_to == "t1"


def test_run_test_failed_for_nonzero_exit(aci):
    r = aci.run_test("python3 -c 'raise SystemExit(2)'")
    assert r.status == "failed"
    assert r.exit_code == 2


def test_run_test_detects_syntax_error(aci):
    r = aci.run_test("python3 -c 'def x('")
    assert r.status == "syntax_error"


def test_run_test_detects_missing_dependency(aci):
    r = aci.run_test("python3 -c 'import nonexistent_module_xyz_2026'")
    assert r.status == "missing_dependency"


def test_run_test_detects_timeout(aci):
    r = aci.run_test("python3 -c 'import time; time.sleep(5)'", timeout=0.2)
    assert r.status == "timeout"


def test_run_test_detects_missing_binary(aci):
    r = aci.run_test("definitely-not-a-real-binary-2026")
    assert r.status == "missing_dependency"
    assert r.exit_code == 127


def test_run_test_rejects_empty_spec(aci):
    with pytest.raises(ACIError):
        aci.run_test("")


# ── revert / commit / cleanup round-trip ───────────────────────


def test_revert_drops_changes(aci, repo):
    diff = textwrap.dedent(
        """\
        diff --git a/hello.py b/hello.py
        --- a/hello.py
        +++ b/hello.py
        @@ -1,2 +1,2 @@
         def hello():
        -    return 'old'
        +    return 'new'
        """
    )
    aci.apply_patch(diff)
    aci.revert()
    assert (aci.worktree_root / "hello.py").read_text() == "def hello():\n    return 'old'\n"


def test_commit_only_after_pass(aci, repo):
    diff = textwrap.dedent(
        """\
        diff --git a/hello.py b/hello.py
        --- a/hello.py
        +++ b/hello.py
        @@ -1,2 +1,2 @@
         def hello():
        -    return 'old'
        +    return 'new'
        """
    )
    aci.apply_patch(diff)
    r = aci.run_test("python3 -c 'pass'")
    assert r.passed
    sha = aci.commit("autonomy: hello returns new")
    assert sha and len(sha) == 40
    # Branch isolation: commit lives on the task branch, never on main.
    main_log = _git(repo, "log", "--format=%s", "main")
    assert "hello returns new" not in main_log


def test_cleanup_removes_worktree(aci):
    path = aci.worktree_root
    aci.cleanup()
    assert not path.exists()
