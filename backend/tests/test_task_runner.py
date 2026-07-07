"""End-to-end tests for the v2 TaskRunner pipeline."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from backend.memory.sqlite_backend import SQLiteBackend
from backend.autonomy.microtask import MicroTaskStore, make_microtask
from backend.autonomy.task_source import PytestLastFailedSource, TaskDiscovery
from backend.autonomy.task_runner import (
    PatchContext,
    TaskLifecycleError,
    TaskRunner,
    empty_patch_generator,
    snapshot_stats,
    static_patch_generator,
)
from backend.autonomy.worktree import WorktreeManager


# ── Fixtures: tiny git repo + DB + runner harness ───────────────


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def project(tmp_path):
    """A minimal repo with one Python source file and a failing test."""
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t.local")
    _git(root, "config", "user.name", "t")
    (root / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (root / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    )
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    return root


def _seed_lastfailed(root: Path, nodeid: str) -> None:
    cache = root / ".pytest_cache" / "v" / "cache"
    cache.mkdir(parents=True)
    cache.joinpath("lastfailed").write_text(json.dumps({nodeid: True}))


@pytest.fixture
def runner_factory(project, tmp_path):
    """Builds a TaskRunner wired against ``project`` with an injectable generator."""

    def _build(generator):
        db = SQLiteBackend(tmp_path / "agent.db")
        store = MicroTaskStore(db)
        discovery = TaskDiscovery(
            store, project, sources=[PytestLastFailedSource(confirm_current_failure=False)]
        )
        worktree = WorktreeManager(project)
        runner = TaskRunner(
            store=store,
            discovery=discovery,
            worktree_manager=worktree,
            project_root=project,
            patch_generator=generator,
            test_timeout_sec=15.0,
        )
        return runner, store

    return _build


# Canned diffs ----------------------------------------------------

GOOD_DIFF = textwrap.dedent(
    """\
    diff --git a/calc.py b/calc.py
    --- a/calc.py
    +++ b/calc.py
    @@ -1,2 +1,2 @@
     def add(a, b):
    -    return a - b
    +    return a + b
    """
)
BROKEN_DIFF = textwrap.dedent(
    """\
    diff --git a/calc.py b/calc.py
    --- a/calc.py
    +++ b/calc.py
    @@ -1,2 +1,2 @@
     def something_else(a, b):
    -    return a - b
    +    return a + b
    """
)


def incomplete_html_diff(target_file: str) -> str:
    return textwrap.dedent(
        f"""\
        diff --git a/{target_file} b/{target_file}
        new file mode 100644
        --- /dev/null
        +++ b/{target_file}
        @@ -0,0 +1,8 @@
        +<!DOCTYPE html>
        +<html lang="zh-CN">
        +<head>
        +<meta charset="UTF-8">
        +<title>半成品页面</title>
        +</head>
        +<body>
        +<h1>这以前会被文件大小检查放过去</h1>
        """
    )


# ── End-to-end paths ────────────────────────────────────────────


def test_tick_passing_patch_marks_pending_review(project, runner_factory):
    nodeid = "test_calc.py::test_add"
    _seed_lastfailed(project, nodeid)
    runner, store = runner_factory(static_patch_generator({}))

    # The id depends on the discovered task id; resolve it after discovery.
    outcome = runner.tick()  # first tick discovers + tries empty gen → reverted
    assert outcome.action in ("reverted", "quarantined")

    task = store.list_by_status(["pending", "quarantined"])[0]
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})

    if task.status == "quarantined":
        store.update(task.id, status="pending", attempts=0)
    outcome = runner.tick()

    assert outcome.action == "passed", outcome.detail
    refreshed = store.get(task.id)
    assert refreshed is not None
    assert refreshed.status == "pending_review"
    assert refreshed.branch_name == f"lengxb/autonomy/{task.id}"
    assert refreshed.last_test_status == "passed"
    # The user's main branch is untouched.
    main_log = _git(project, "log", "--format=%s", "main")
    assert "autonomy:" not in main_log


def test_create_manual_task_seeds_pending_user_work(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)

    task = runner.create_manual_task(
        goal="做一个可打开的小页面",
        target_file="frontend/public/demo/page.html",
    )

    assert task.source_type == "manual"
    assert task.status == "pending"
    assert task.target_file == "frontend/public/demo/page.html"
    assert "用户任务: 做一个可打开的小页面" in task.error_message
    assert "frontend/public/demo/page.html" in task.verifiable_by
    assert store.next_pending() is not None


def test_create_manual_task_rejects_escaping_path(project, runner_factory):
    runner, _store = runner_factory(empty_patch_generator)

    with pytest.raises(TaskLifecycleError):
        runner.create_manual_task(goal="写文件", target_file="../outside.txt")


def test_dismiss_pending_task_closes_manual_work(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = runner.create_manual_task(goal="临时任务", target_file="tmp/demo.txt")

    closed = runner.dismiss_task(task.id, reason="not needed")

    assert closed.status == "dismissed"
    assert store.next_pending() is None


def test_manual_missing_html_uses_local_fallback_to_pending_review(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = runner.create_manual_task(
        goal="创建一个闭环烟测页面",
        target_file="frontend/public/autonomy-demo/test-page.html",
    )

    outcome = runner.tick()

    assert outcome.action == "passed", outcome.detail
    refreshed = store.get(task.id)
    assert refreshed is not None
    assert refreshed.status == "pending_review"
    assert refreshed.last_test_status == "passed"
    assert refreshed.branch_name == f"lengxb/autonomy/{task.id}"
    artifact = runner.review_artifact(task.id)
    assert artifact["size"] > 700
    assert "</html>" in artifact["content"].lower()
    assert "<button" in artifact["content"].lower()
    durable = store.tick_stats()
    assert durable["total_ticks"] == 1
    assert durable["productive_ticks"] == 1
    assert durable["by_test_status"] == {"passed": 1}


def test_manual_counter_html_fallback_matches_requested_tool(project, runner_factory):
    runner, _store = runner_factory(empty_patch_generator)
    task = runner.create_manual_task(
        goal="帮我做一个计数器网页工具",
        target_file="frontend/public/autonomy-demo/counter-page.html",
    )

    outcome = runner.run_task(task.id)

    assert outcome.action == "passed", outcome.detail
    artifact = runner.review_artifact(task.id)
    content = artifact["content"]
    assert "+1" in content
    assert "-1" in content
    assert "let count = 0" in content
    assert "标记完成" not in content


def test_manual_known_html_tool_skips_patch_generator(project, runner_factory):
    def generator(_task, _ctx):
        raise AssertionError("known local HTML tools should not wait for the LLM")

    runner, _store = runner_factory(generator)
    task = runner.create_manual_task(
        goal="帮我做一个计数器网页工具",
        target_file="frontend/public/autonomy-demo/fast-counter.html",
    )

    outcome = runner.run_task(task.id)

    assert outcome.action == "passed", outcome.detail
    assert "inner iter=1" in outcome.detail
    artifact = runner.review_artifact(task.id)
    assert "+1" in artifact["content"]


def test_manual_markdown_document_skips_patch_generator(project, runner_factory):
    def generator(_task, _ctx):
        raise AssertionError("markdown documents should not wait for the LLM")

    runner, _store = runner_factory(generator)
    task = runner.create_manual_task(
        goal="帮我写一份冷小北优化计划文档，保存到桌面",
        target_file="frontend/public/autonomy-demo/plan-doc.md",
    )

    outcome = runner.run_task(task.id)

    assert outcome.action == "passed", outcome.detail
    artifact = runner.review_artifact(task.id)
    assert artifact["preview_kind"] == "text"
    assert artifact["language"] == "markdown"
    content = artifact["content"]
    assert content.startswith("# 帮我写一份冷小北优化计划文档")
    assert "## 目标" in content
    assert "## 执行步骤" in content
    assert "## 验收清单" in content
    assert "- [ ]" in content


def test_desktop_doc_action_plan_markdown_includes_document_basis(project, runner_factory):
    def generator(_task, _ctx):
        raise AssertionError("desktop document action plans should not wait for the LLM")

    runner, _store = runner_factory(generator)
    task = runner.create_manual_task(
        goal=(
            "桌面文档行动清单。资料摘要: "
            "文件：冷小北架构复盘.md；判断：高；方向：产品目标、闭环验证；"
            "建议：把验收条件转成 pytest 或前端 smoke。"
        ),
        target_file="frontend/public/autonomy-demo/desktop-doc-plan.md",
    )

    outcome = runner.run_task(task.id)

    assert outcome.action == "passed", outcome.detail
    artifact = runner.review_artifact(task.id)
    content = artifact["content"]
    assert content.startswith("# 桌面文档行动清单")
    assert "## 文档依据" in content
    assert "冷小北架构复盘.md" in content
    assert "把验收条件转成 pytest 或前端 smoke" in content
    assert "## 验收清单" in content


def test_spawn_next_from_desktop_doc_action_plan_creates_pending_task(project, runner_factory):
    def generator(_task, _ctx):
        raise AssertionError("desktop document action plans should not wait for the LLM")

    runner, store = runner_factory(generator)
    plan = runner.create_manual_task(
        goal=(
            "桌面文档行动清单。资料摘要: "
            "文件：冷小北架构复盘.md；判断：高；方向：产品目标、闭环验证；"
            "建议：把验收条件转成 pytest 或前端 smoke。"
        ),
        target_file="frontend/public/autonomy-demo/desktop-doc-plan.md",
    )
    runner.run_task(plan.id)

    spawned = runner.spawn_next_from_action_plan(plan.id)

    assert spawned.status == "pending"
    assert spawned.source_type == "manual"
    assert spawned.target_file == "backend/tests/test_commander_fallback.py"
    assert "冷小北架构复盘.md" in spawned.error_message
    assert "pytest backend/tests/test_commander_fallback.py" in spawned.verifiable_by
    assert store.next_pending().id == spawned.id


def test_desktop_doc_action_plan_does_not_spawn_docs_only_task(project, runner_factory):
    def generator(_task, _ctx):
        raise AssertionError("desktop document action plans should not wait for the LLM")

    runner, _store = runner_factory(generator)
    plan = runner.create_manual_task(
        goal=(
            "桌面文档行动清单。资料摘要: "
            "文件：冷小北想法.md；判断：中；方向：背景材料；"
            "建议：先整理一下后续思路。"
        ),
        target_file="frontend/public/autonomy-demo/desktop-doc-plan.md",
    )
    runner.run_task(plan.id)
    artifact = runner.review_artifact(plan.id)
    content = artifact["content"]

    assert "docs/NEXT-PLAN.md" not in content
    assert "暂无可直接生成的 MicroTask" in content

    try:
        runner.spawn_next_from_action_plan(plan.id)
    except TaskLifecycleError as exc:
        assert "没有可解析" in str(exc)
    else:
        raise AssertionError("vague desktop doc plan should not spawn a docs-only task")


def test_split_smaller_task_from_failed_task_creates_reviewable_markdown(project, runner_factory):
    def generator(_task, _ctx):
        raise AssertionError("split markdown tasks should not wait for the LLM")

    runner, store = runner_factory(generator)
    original = runner.create_manual_task(
        goal="一个会失败的大任务",
        target_file="backend/tests/test_commander_fallback.py",
        verifiable_by="pytest backend/tests/test_commander_fallback.py -q",
    )
    store.update(
        original.id,
        status="pending",
        attempts=1,
        last_test_output="#1 apply→FAIL: patch generator produced no diff",
    )

    smaller = runner.split_smaller_task(original.id)
    outcome = runner.run_task(smaller.id)

    assert smaller.target_file.startswith("docs/autonomy-splits/")
    assert outcome.action == "passed", outcome.detail
    artifact = runner.review_artifact(smaller.id)
    content = artifact["content"]
    assert content.startswith("# 拆小任务：")
    assert original.id in content
    assert "没有生成可应用" in content or "patch generator produced no diff" in content
    assert "## 验收清单" in content


def test_manual_html_rejects_incomplete_artifact(project, runner_factory):
    def generator(task, _ctx):
        return incomplete_html_diff(task.target_file)

    runner, store = runner_factory(generator)
    task = runner.create_manual_task(
        goal="创建一个半成品页面",
        target_file="frontend/public/autonomy-demo/incomplete-page.html",
    )

    outcome = runner.run_task(task.id)

    assert outcome.action == "reverted"
    refreshed = store.get(task.id)
    assert refreshed is not None
    assert refreshed.status == "pending"
    assert refreshed.last_test_status == "failed"
    assert "html too small" in (refreshed.last_test_output or "")


def test_run_task_runs_only_the_requested_pending_task(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    first = runner.create_manual_task(
        goal="先别跑这个页面",
        target_file="frontend/public/autonomy-demo/first-page.html",
    )
    second = runner.create_manual_task(
        goal="只运行这个页面",
        target_file="frontend/public/autonomy-demo/second-page.html",
    )

    outcome = runner.run_task(second.id)

    assert outcome.action == "passed", outcome.detail
    assert store.get(second.id).status == "pending_review"
    assert store.get(first.id).status == "pending"
    durable = store.tick_stats()
    assert durable["total_ticks"] == 1
    assert durable["productive_ticks"] == 1


def test_review_artifact_returns_pending_review_html_preview(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = runner.create_manual_task(
        goal="创建一个可预览的小页面",
        target_file="frontend/public/autonomy-demo/preview-page.html",
    )
    runner.tick()

    artifact = runner.review_artifact(task.id)

    assert artifact["task"]["status"] == "pending_review"
    assert artifact["path"] == "frontend/public/autonomy-demo/preview-page.html"
    assert artifact["preview_kind"] == "html"
    assert artifact["language"] == "html"
    assert "创建一个可预览的小页面" in artifact["content"]
    assert artifact["content_truncated"] is False
    assert store.get(task.id).status == "pending_review"


def test_review_artifact_rejects_escaping_path(project, runner_factory):
    runner, _store = runner_factory(empty_patch_generator)
    task = runner.create_manual_task(
        goal="创建一个可预览的小页面",
        target_file="frontend/public/autonomy-demo/preview-page.html",
    )
    runner.tick()

    with pytest.raises(TaskLifecycleError):
        runner.review_artifact(task.id, path="../secrets.txt")


def test_no_task_tick_is_persisted(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)

    outcome = runner.tick()

    assert outcome.action == "no_task"
    durable = store.tick_stats()
    assert durable["total_ticks"] == 1
    assert durable["no_task_ticks"] == 1


def test_tick_failing_patch_reverts_and_keeps_pending(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()
    task = store.list_by_status(["pending"])[0]

    runner.patch_generator = static_patch_generator({task.id: BROKEN_DIFF})
    outcome = runner.tick()
    assert outcome.action == "reverted"
    assert outcome.test_result is None or outcome.test_result.status != "passed"
    refreshed = store.get(task.id)
    assert refreshed is not None
    assert refreshed.status in ("pending", "quarantined")
    # Worktree was cleaned up.
    assert not (project / ".autonomy" / "worktrees" / task.id).exists()


def test_max_attempts_quarantines(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(empty_patch_generator)
    # First tick adds the task at attempts=0 and ticks once.
    for _ in range(5):
        runner.tick()
    pending = store.list_by_status(["pending"])
    quarantined = store.list_by_status(["quarantined"])
    assert not pending
    assert quarantined and quarantined[0].status == "quarantined"


def test_failure_event_task_records_stalled_outcome(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="failure_event",
        target_file="calc.py",
        verifiable_by="python3 -m py_compile calc.py",
        acceptance="add or update a focused regression, then make the verification command pass",
        error_message=(
            "no_tool_call:calc.py\n"
            "failure_ids=fail_1,fail_2\n"
            "linked_failure_count=2\n"
            "regression_required=1"
        ),
        max_attempts=1,
    )
    store.upsert_pending(task)

    outcome = runner.run_task(task.id)

    assert outcome.action == "quarantined"
    journal = project / "data" / "autonomy" / "failure_task_outcomes.jsonl"
    payload = json.loads(journal.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert payload["task_id"] == task.id
    assert payload["failure_class"] == "no_tool_call"
    assert payload["failure_ids"] == ["fail_1", "fail_2"]
    assert payload["linked_failure_count"] == 2
    assert payload["resolution_status"] == "stalled"
    assert payload["target_file"] == "calc.py"


def test_empty_queue_returns_no_task(project, runner_factory):
    runner, _ = runner_factory(static_patch_generator({}))
    outcome = runner.tick()
    assert outcome.action == "no_task"
    assert runner.stats.no_task_ticks == 1


def test_stats_snapshot_tracks_outcomes(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()  # reverted (or quarantined)
    snap = snapshot_stats(runner.stats)
    assert snap["total_ticks"] == 1
    assert snap["productive_ratio"] == 0.0


def test_passed_run_keeps_worktree_for_review(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()
    task = store.list_by_status(["pending"])[0]
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})
    runner.tick()
    # Worktree directory must remain so the reviewer can inspect.
    assert (project / ".autonomy" / "worktrees" / task.id).exists()


def test_accept_review_merges_branch_and_closes_task(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()
    task = store.list_by_status(["pending"])[0]
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})
    runner.tick()

    accepted = runner.accept_review(task.id)

    assert accepted.status == "passed"
    assert accepted.branch_name is None
    assert accepted.worktree_path is None
    assert "return a + b" in (project / "calc.py").read_text()
    assert not (project / ".autonomy" / "worktrees" / task.id).exists()
    assert _git(project, "branch", "--list", f"lengxb/autonomy/{task.id}") == ""


def test_accept_review_exports_delivery_artifact(project, runner_factory, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    delivery = home / "Desktop" / "lengxiaobei-artifacts" / "demo" / "index.html"
    runner, store = runner_factory(empty_patch_generator)
    task = runner.create_manual_task(
        goal="创建一个采纳后导出的页面",
        target_file="frontend/public/autonomy-demo/exported-page.html",
        delivery_path=str(delivery),
    )
    outcome = runner.run_task(task.id)
    assert outcome.action == "passed", outcome.detail

    result = runner.accept_review_result(task.id)
    accepted = result.task

    assert accepted.status == "passed"
    assert delivery.is_file()
    assert "创建一个采纳后导出的页面" in delivery.read_text(encoding="utf-8")
    assert "exported to" in (accepted.last_test_output or "")
    assert result.delivery.to_dict() == {
        "path": str(delivery),
        "attempted": True,
        "exported": True,
        "opened": False,
        "error": "",
    }
    assert store.get(task.id).worktree_path is None


def test_dismiss_task_removes_review_artifacts_without_merging(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()
    task = store.list_by_status(["pending"])[0]
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})
    runner.tick()

    dismissed = runner.dismiss_task(task.id, reason="not useful")

    assert dismissed.status == "dismissed"
    assert dismissed.branch_name is None
    assert dismissed.worktree_path is None
    assert "return a - b" in (project / "calc.py").read_text()
    assert not (project / ".autonomy" / "worktrees" / task.id).exists()
    assert _git(project, "branch", "--list", f"lengxb/autonomy/{task.id}") == ""


def test_review_task_returns_branch_diff(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()
    task = store.list_by_status(["pending"])[0]
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})
    runner.tick()

    review = runner.review_task(task.id)

    assert review["task"]["status"] == "pending_review"
    assert review["branch"] == f"lengxb/autonomy/{task.id}"
    assert "calc.py" in review["stat"]
    assert "return a + b" in review["diff"]
    assert review["diff_truncated"] is False


def test_review_task_rejects_non_review_status(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="lint",
        target_file="x.py",
        verifiable_by="ruff check x.py",
        acceptance="exit_code==0",
        error_message="E501",
    )
    store.upsert_pending(task)

    with pytest.raises(TaskLifecycleError):
        runner.review_task(task.id)


def test_reconcile_reviews_dismisses_missing_review_branch(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="failing_test",
        target_file="test_calc.py",
        verifiable_by="pytest test_calc.py::test_add",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: test_calc.py::test_add",
    )
    task.status = "pending_review"
    task.branch_name = "lengxb/autonomy/missing"
    task.worktree_path = str(project / ".autonomy" / "worktrees" / task.id)
    store.upsert_pending(task)

    report = runner.reconcile_reviews()

    assert report.checked == 1
    assert report.repaired == 1
    assert report.intact == 0
    assert not report.errors
    refreshed = store.get(task.id)
    assert refreshed.status == "dismissed"
    assert refreshed.branch_name is None
    assert refreshed.worktree_path is None


def test_reconcile_reviews_keeps_live_review_branch(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()
    task = store.list_by_status(["pending"])[0]
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})
    runner.tick()

    report = runner.reconcile_reviews()

    assert report.checked == 1
    assert report.repaired == 0
    assert report.intact == 1
    assert store.get(task.id).status == "pending_review"


def test_tick_reconciles_stale_review_rows_before_running(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    stale = make_microtask(
        source_type="failing_test",
        target_file="stale.py",
        verifiable_by="pytest stale.py",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: stale.py::test_stale",
    )
    stale.status = "pending_review"
    stale.branch_name = "lengxb/autonomy/missing"
    store.upsert_pending(stale)

    runner.tick()

    assert store.get(stale.id).status == "dismissed"


def test_reconcile_running_releases_stale_running_task(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="failing_test",
        target_file="stale_running.py",
        verifiable_by="pytest stale_running.py::test_stale",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: stale_running.py::test_stale",
    )
    task.status = "running"
    task.updated_at = 1.0
    store.upsert_pending(task)

    report = runner.reconcile_running(older_than_seconds=60)

    assert report.checked == 1
    assert report.repaired == 1
    assert report.still_running == 0
    refreshed = store.get(task.id)
    assert refreshed.status == "reverted"
    assert refreshed.branch_name is None
    assert "stale running" in refreshed.last_test_output


def test_reconcile_running_keeps_fresh_running_task(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="failing_test",
        target_file="fresh_running.py",
        verifiable_by="pytest fresh_running.py::test_fresh",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: fresh_running.py::test_fresh",
    )
    task.status = "running"
    store.upsert_pending(task)

    report = runner.reconcile_running(older_than_seconds=3600)

    assert report.checked == 1
    assert report.repaired == 0
    assert report.still_running == 1
    assert store.get(task.id).status == "running"


def test_bulk_dismiss_closes_parked_tasks(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    tasks = []
    for status in ("quarantined", "reverted"):
        task = make_microtask(
            source_type="lint",
            target_file=f"{status}.py",
            verifiable_by=f"ruff check {status}.py",
            acceptance="exit_code==0",
            error_message=status,
        )
        task.status = status
        store.upsert_pending(task)
        tasks.append(task)

    report = runner.dismiss_tasks(
        statuses=["quarantined", "reverted"],
        reason="cleanup",
    )

    assert report.dismissed == 2
    assert not report.errors
    assert {store.get(t.id).status for t in tasks} == {"dismissed"}


def test_bulk_dismiss_requires_age_for_pending_review(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="failing_test",
        target_file="test_calc.py",
        verifiable_by="pytest test_calc.py::test_add",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: test_calc.py::test_add",
    )
    task.status = "pending_review"
    task.updated_at = 1.0
    store.upsert_pending(task)

    with pytest.raises(TaskLifecycleError):
        runner.dismiss_tasks(statuses=["pending_review"], reason="unsafe")

    report = runner.dismiss_tasks(
        statuses=["pending_review"],
        reason="stale",
        older_than_hours=1,
    )
    assert report.dismissed == 1
    assert store.get(task.id).status == "dismissed"


def test_bulk_dismiss_skips_fresh_pending_review(project, runner_factory):
    runner, store = runner_factory(empty_patch_generator)
    task = make_microtask(
        source_type="failing_test",
        target_file="test_calc.py",
        verifiable_by="pytest test_calc.py::test_add",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: test_calc.py::test_add",
    )
    task.status = "pending_review"
    store.upsert_pending(task)

    report = runner.dismiss_tasks(
        statuses=["pending_review"],
        reason="stale",
        older_than_hours=1,
    )

    assert report.dismissed == 0
    assert report.skipped == [{"id": task.id, "reason": "too_new"}]
    assert store.get(task.id).status == "pending_review"


def test_patch_context_exposes_target_file(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    captured: list[PatchContext] = []

    def spy(task, ctx):
        captured.append(ctx)
        return ""

    runner, store = runner_factory(spy)
    runner.tick()
    assert captured
    ctx = captured[0]
    # MicroTask.target_file for a failing_test is the test file itself —
    # the patch generator chases the import to the implementation.
    assert ctx.task.target_file == "test_calc.py"
    assert "from calc import" in ctx.target_file_content
    assert ctx.target_file_exists


def test_quarantined_env_failure_is_not_retried(project, runner_factory):
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()  # makes task pending
    task = store.list_by_status(["pending"])[0]

    # A patch that compiles but the verify_by command then fails with a
    # "missing dependency" — simulate by replacing verifiable_by.
    store.update(task.id, verifiable_by="python3 -c 'import nonexistent_xyz_2026'")
    runner.patch_generator = static_patch_generator({task.id: GOOD_DIFF})
    outcome = runner.tick()
    assert outcome.action == "quarantined"
    refreshed = store.get(task.id)
    assert refreshed and refreshed.status == "quarantined"
    assert refreshed.last_test_status == "missing_dependency"


# ── Ralph inner loop ────────────────────────────────────────────


def test_ralph_inner_loop_uses_history_to_succeed(project, runner_factory):
    """First attempt fails, second attempt (informed by failure) passes."""
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.tick()  # discovers + parks as pending
    task = store.list_by_status(["pending"])[0]

    call_log: list[int] = []

    def adaptive(_task, ctx):
        call_log.append(len(ctx.previous_attempts))
        # 1st attempt: broken patch.  2nd attempt (history len ≥ 1): correct patch.
        return BROKEN_DIFF if not ctx.previous_attempts else GOOD_DIFF

    runner.patch_generator = adaptive
    outcome = runner.tick()

    assert outcome.action == "passed", outcome.detail
    # Generator was invoked at least twice, and the second call saw history.
    assert call_log[0] == 0
    assert len(call_log) >= 2
    assert call_log[1] >= 1
    refreshed = store.get(task.id)
    assert refreshed and refreshed.status == "pending_review"


def test_ralph_inner_loop_exhausts_and_reverts(project, runner_factory):
    """If every inner iteration fails, the tick reverts and bumps outer attempts."""
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.inner_max_attempts = 3
    runner.tick()  # discover
    task = store.list_by_status(["pending"])[0]

    call_log: list[int] = []

    def always_broken(_task, ctx):
        call_log.append(len(ctx.previous_attempts))
        return BROKEN_DIFF

    runner.patch_generator = always_broken
    runner.tick()  # exhaust inner budget

    # Generator was called inner_max_attempts times, history grew each time.
    assert call_log == [0, 1, 2]
    refreshed = store.get(task.id)
    assert refreshed is not None
    assert refreshed.status in ("pending", "quarantined")
    assert refreshed.attempts >= 1
    # Worktree was torn down because nothing made it to pending_review.
    assert not (project / ".autonomy" / "worktrees" / task.id).exists()


def test_ralph_passes_attempts_in_context(project, runner_factory):
    """previous_attempts records the diff + classified test status."""
    _seed_lastfailed(project, "test_calc.py::test_add")
    runner, store = runner_factory(static_patch_generator({}))
    runner.inner_max_attempts = 2
    runner.tick()
    store.list_by_status(["pending"])[0]  # confirm one queued

    seen_contexts: list[PatchContext] = []

    def fail_then_skip(_task, ctx):
        seen_contexts.append(ctx)
        return BROKEN_DIFF if not ctx.previous_attempts else ""

    runner.patch_generator = fail_then_skip
    runner.tick()

    # The 2nd-iteration context carries the first attempt's classified result.
    assert len(seen_contexts) == 2
    history = seen_contexts[1].previous_attempts
    assert len(history) == 1
    attempt = history[0]
    assert attempt.iteration == 1
    # BROKEN_DIFF doesn't apply (its context lines don't match), so apply
    # itself fails — the history records that.
    assert attempt.apply_ok is False
    assert "git apply" in attempt.apply_error
