"""Tests for the LLM patch generator (offline, no real LLM)."""

from __future__ import annotations

from pathlib import Path


from backend.autonomy.llm_patch import (
    _default_extra_context,
    _extract_diff,
    _first_local_import,
    make_llm_patch_generator,
)
from backend.autonomy.microtask import make_microtask
from backend.autonomy.task_runner import PatchContext


def _task():
    return make_microtask(
        source_type="failing_test",
        target_file="test_calc.py",
        verifiable_by="pytest test_calc.py::test_add -q",
        acceptance="exit_code==0",
        error_message="AssertionError",
    )


def _ctx(content: str = "from calc import add\n", worktree=Path(".")):
    return PatchContext(
        task=_task(),
        worktree_root=worktree,
        target_file_content=content,
        target_file_exists=True,
    )


# ── _extract_diff ──────────────────────────────────────────────


def test_extract_diff_handles_plain_diff():
    raw = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new"
    assert _extract_diff(raw).startswith("diff --git")


def test_extract_diff_strips_markdown_fence():
    raw = "```diff\ndiff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n```"
    out = _extract_diff(raw)
    assert "```" not in out
    assert out.startswith("diff --git")


def test_extract_diff_pulls_blob_from_prose():
    raw = "Here is the fix:\n\ndiff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
    out = _extract_diff(raw)
    assert out.startswith("diff --git")


def test_extract_diff_returns_empty_for_no_diff():
    assert _extract_diff("I refuse.") == ""
    assert _extract_diff("") == ""


def test_extract_diff_accepts_minus_minus_header():
    raw = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
    assert _extract_diff(raw).startswith("--- a/")


# ── extra context inlining ─────────────────────────────────────


def test_first_local_import_picks_first_from():
    src = "from calc import add\nimport os\n"
    assert _first_local_import(src) == "calc"


def test_first_local_import_picks_plain_import():
    src = "import calc\n"
    assert _first_local_import(src) == "calc"


def test_first_local_import_handles_none():
    assert _first_local_import("def foo(): pass\n") is None


def test_default_extra_context_inlines_impl_file(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a,b): return a+b\n")
    ctx = _ctx(content="from calc import add\n", worktree=tmp_path)
    out = _default_extra_context(ctx.task, ctx)
    assert "IMPL FILE" in out
    assert "def add" in out


def test_default_extra_context_skips_when_impl_missing(tmp_path):
    ctx = _ctx(content="from missing_xyz import add\n", worktree=tmp_path)
    assert _default_extra_context(ctx.task, ctx) == ""


def test_default_extra_context_skips_non_test_target():
    task = make_microtask(
        source_type="lint",
        target_file="backend/calc.py",
        verifiable_by="ruff backend/calc.py",
        acceptance="exit_code==0",
        error_message="E501",
    )
    ctx = PatchContext(task=task, worktree_root=Path("."), target_file_content="x", target_file_exists=True)
    assert _default_extra_context(task, ctx) == ""


# ── generator wiring (with a fake LLM) ─────────────────────────


def test_generator_returns_extracted_diff():
    async def fake_llm(prompt: str, system: str = "", history=None) -> str:
        assert "test_calc.py" in prompt
        assert "AssertionError" in prompt
        return "```diff\ndiff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n```"

    gen = make_llm_patch_generator(fake_llm)
    out = gen(_task(), _ctx())
    assert out.startswith("diff --git")


def test_generator_prompt_includes_acceptance_and_failure_event_regression():
    task = make_microtask(
        source_type="failure_event",
        target_file="backend/core/commander.py",
        verifiable_by="env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_unfulfilled_intent_guard.py -q",
        acceptance="add or update a focused regression, then make the verification command pass",
        error_message="no_tool_call:didnt_act:didnt_act_button\nregression_required=1",
    )
    ctx = PatchContext(
        task=task,
        worktree_root=Path("."),
        target_file_content="def handle_message(): pass\n",
        target_file_exists=True,
    )
    captured: list[str] = []

    async def fake_llm(prompt: str, system: str = "", history=None) -> str:
        captured.append(prompt)
        return "diff --git a/backend/core/commander.py b/backend/core/commander.py\n--- a/backend/core/commander.py\n+++ b/backend/core/commander.py\n@@ -1 +1 @@\n-old\n+new"

    out = make_llm_patch_generator(fake_llm)(task, ctx)

    assert out.startswith("diff --git")
    prompt = captured[0]
    assert "- acceptance: add or update a focused regression" in prompt
    assert "REGRESSION REQUIREMENT" in prompt
    assert "real user-visible failure event" in prompt


def test_generator_returns_empty_when_llm_refuses():
    async def fake_llm(prompt: str, system: str = "", history=None) -> str:
        return "I cannot help with this."

    gen = make_llm_patch_generator(fake_llm)
    assert gen(_task(), _ctx()) == ""


def test_generator_returns_empty_on_llm_error():
    async def fake_llm(prompt: str, system: str = "", history=None) -> str:
        raise RuntimeError("upstream timeout")

    gen = make_llm_patch_generator(fake_llm)
    assert gen(_task(), _ctx()) == ""
