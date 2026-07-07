"""Tests for TaskSource discovery and dedup."""

from __future__ import annotations

import json

import pytest

from backend.memory.sqlite_backend import SQLiteBackend
from backend.autonomy.microtask import MicroTaskStore, compute_id
from backend.autonomy.failure_event import FailureEventJournal, FailureTaskOutcomeJournal
from backend.autonomy.task_source import (
    FailureEventSource,
    PytestLastFailedSource,
    RuffSource,
    TaskDiscovery,
    TaskSource,
)


@pytest.fixture
def store(tmp_path):
    db = SQLiteBackend(tmp_path / "agent.db")
    return MicroTaskStore(db)


# ── PytestLastFailedSource ──────────────────────────────────────


class _PytestProc:
    def __init__(self, returncode: int):
        self.returncode = returncode
        self.stdout = ""
        self.stderr = ""


def _write_target_file(root, nodeid, content="def test_placeholder():\n    assert False\n"):
    path = root / nodeid.split("::", 1)[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def test_pytest_source_reads_lastfailed_cache(tmp_path):
    _write_target_file(tmp_path, "backend/tests/test_x.py::test_y")
    _write_target_file(tmp_path, "backend/tests/test_z.py::test_alpha")
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text(json.dumps({
        "backend/tests/test_x.py::test_y": True,
        "backend/tests/test_x.py::test_skipped_false_marker": False,
        "backend/tests/test_z.py::test_alpha": True,
    }))

    source = PytestLastFailedSource(confirm_current_failure=False)
    tasks = source.discover(tmp_path)

    nodes = {t.verifiable_by for t in tasks}
    assert any("test_x.py::test_y" in n for n in nodes)
    assert any("test_z.py::test_alpha" in n for n in nodes)
    assert not any("test_skipped_false_marker" in n for n in nodes)
    for t in tasks:
        assert t.source_type == "failing_test"
        assert t.acceptance == "exit_code==0"
        assert t.priority == 10


def test_pytest_source_prefers_data_cache(tmp_path):
    data_node = "backend/tests/test_data_cache.py::test_new"
    legacy_node = "backend/tests/test_legacy_cache.py::test_old"
    _write_target_file(tmp_path, data_node)
    _write_target_file(tmp_path, legacy_node)
    data_cache = tmp_path / "data" / "pytest_cache" / "v" / "cache"
    legacy_cache = tmp_path / ".pytest_cache" / "v" / "cache"
    data_cache.mkdir(parents=True)
    legacy_cache.mkdir(parents=True)
    (data_cache / "lastfailed").write_text(json.dumps({data_node: True}))
    (legacy_cache / "lastfailed").write_text(json.dumps({legacy_node: True}))

    tasks = PytestLastFailedSource(confirm_current_failure=False).discover(tmp_path)

    assert len(tasks) == 1
    assert data_node in tasks[0].verifiable_by


def test_pytest_source_handles_missing_cache(tmp_path):
    assert PytestLastFailedSource().discover(tmp_path) == []


def test_pytest_source_handles_garbage_cache(tmp_path):
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text("not json {{{")
    assert PytestLastFailedSource().discover(tmp_path) == []


def test_pytest_source_skips_missing_target_file(tmp_path):
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text(json.dumps({
        "backend/tests/deleted_test.py::test_old": True,
    }))

    assert PytestLastFailedSource(confirm_current_failure=False).discover(tmp_path) == []


def test_pytest_source_confirms_test_is_currently_failing(tmp_path, monkeypatch):
    nodeid = "backend/tests/test_x.py::test_y"
    _write_target_file(tmp_path, nodeid)
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text(json.dumps({nodeid: True}))

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _PytestProc(returncode=1)

    monkeypatch.setattr("backend.autonomy.task_source.subprocess.run", fake_run)
    tasks = PytestLastFailedSource().discover(tmp_path)

    assert len(tasks) == 1
    assert calls and calls[0][-2:] == [nodeid, "-q"]


def test_pytest_source_skips_cache_entry_that_now_passes(tmp_path, monkeypatch):
    nodeid = "backend/tests/test_x.py::test_y"
    _write_target_file(tmp_path, nodeid)
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text(json.dumps({nodeid: True}))

    def fake_run(*args, **kwargs):
        return _PytestProc(returncode=0)

    monkeypatch.setattr("backend.autonomy.task_source.subprocess.run", fake_run)
    assert PytestLastFailedSource().discover(tmp_path) == []


def test_pytest_source_skips_cache_entry_that_no_longer_collects(tmp_path, monkeypatch):
    nodeid = "backend/tests/test_x.py::test_old_name"
    _write_target_file(tmp_path, nodeid)
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text(json.dumps({nodeid: True}))

    def fake_run(*args, **kwargs):
        return _PytestProc(returncode=4)

    monkeypatch.setattr("backend.autonomy.task_source.subprocess.run", fake_run)
    assert PytestLastFailedSource().discover(tmp_path) == []


# ── RuffSource ──────────────────────────────────────────────────


def test_ruff_source_collapses_same_rule_in_same_file(tmp_path, monkeypatch):
    class _Proc:
        stdout = json.dumps([
            {"filename": str(tmp_path / "backend" / "a.py"), "code": "E501", "message": "line too long"},
            {"filename": str(tmp_path / "backend" / "a.py"), "code": "E501", "message": "line too long"},
            {"filename": str(tmp_path / "backend" / "a.py"), "code": "F401", "message": "unused import"},
        ])
        stderr = ""
        returncode = 1

    (tmp_path / "backend").mkdir()

    def fake_run(*args, **kwargs):
        return _Proc()

    monkeypatch.setattr("backend.autonomy.task_source.subprocess.run", fake_run)
    source = RuffSource(ruff_binary="/bin/true")
    tasks = source.discover(tmp_path)
    codes = sorted(t.error_message.split(":", 1)[0] for t in tasks)
    assert codes == ["E501", "F401"]  # one each, dedup worked
    for t in tasks:
        assert t.source_type == "lint"
        assert t.priority == 30
        assert "a.py" in t.target_file


def test_ruff_source_skips_when_scope_missing(tmp_path):
    assert RuffSource(ruff_binary="/bin/true").discover(tmp_path) == []


# ── FailureEventSource ──────────────────────────────────────────


def test_failure_event_source_creates_actionable_microtask(tmp_path):
    owner = tmp_path / "backend" / "core" / "commander.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("# commander\n")
    journal = FailureEventJournal(tmp_path / "data" / "failure_events.jsonl")
    journal.append(
        source="didnt_act",
        session_id="session-1",
        message_id="a-1",
        user_signal="didnt_act_button",
        assistant_text="我来搜索，但没有动作",
    )

    tasks = FailureEventSource().discover(tmp_path)

    assert len(tasks) == 1
    task = tasks[0]
    assert task.source_type == "failure_event"
    assert task.priority == 12
    assert task.target_file == "backend/core/commander.py"
    assert "test_unfulfilled_intent_guard.py" in task.verifiable_by
    assert "regression_required=1" in task.error_message
    assert "failure_ids=" in task.error_message
    assert "linked_failure_count=1" in task.error_message
    assert "commander/tool-call guard" in task.error_message
    assert task.max_attempts == 2


def test_failure_event_source_ignores_user_cancel(tmp_path):
    owner = tmp_path / "frontend" / "src" / "stores" / "chatStore.ts"
    owner.parent.mkdir(parents=True)
    owner.write_text("// chat store\n")
    journal = FailureEventJournal(tmp_path / "data" / "failure_events.jsonl")
    journal.append(source="user_cancel", user_signal="cancel_button")

    assert FailureEventSource().discover(tmp_path) == []


def test_failure_event_source_dedups_through_store(tmp_path, store):
    owner = tmp_path / "backend" / "core" / "commander.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("# commander\n")
    journal = FailureEventJournal(tmp_path / "data" / "failure_events.jsonl")
    journal.append(source="didnt_act", user_signal="didnt_act_button", assistant_text="我来做")
    journal.append(source="didnt_act", user_signal="didnt_act_button", assistant_text="我来查")
    discovery = TaskDiscovery(store, tmp_path, sources=[FailureEventSource()])

    first = discovery.run()
    second = discovery.run()

    assert first.discovered == 1
    assert first.inserted == 1
    assert second.discovered == 1
    assert second.inserted == 0
    assert store.counts() == {"pending": 1}


def test_failure_event_source_skips_stalled_class_with_audit(tmp_path, store):
    owner = tmp_path / "backend" / "core" / "commander.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("# commander\n")
    event = FailureEventJournal(tmp_path / "data" / "failure_events.jsonl").append(
        source="didnt_act",
        user_signal="didnt_act_button",
        assistant_text="我来处理但没动作",
    )
    FailureTaskOutcomeJournal(
        tmp_path / "data" / "autonomy" / "failure_task_outcomes.jsonl"
    ).append(
        task_id="task-1",
        failure_class="no_tool_call",
        failure_ids=[event.id],
        linked_failure_count=1,
        action="quarantined",
        target_file="backend/core/commander.py",
        verifiable_by="pytest backend/tests/test_unfulfilled_intent_guard.py -q",
        test_status="",
    )
    source = FailureEventSource()
    discovery = TaskDiscovery(store, tmp_path, sources=[source])

    report = discovery.run()

    assert report.discovered == 0
    assert report.inserted == 0
    assert report.skipped == [{
        "source_type": "failure_event",
        "failure_class": "no_tool_call",
        "target_file": "backend/core/commander.py",
        "status": "stalled",
        "reason": "requires_split_or_manual_review",
        "failure_ids": [event.id],
        "linked_failure_count": 1,
    }]


def test_failure_event_source_skips_covered_class(tmp_path, store):
    owner = tmp_path / "backend" / "core" / "commander.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("# commander\n")
    event = FailureEventJournal(tmp_path / "data" / "failure_events.jsonl").append(
        source="didnt_act",
        user_signal="didnt_act_button",
        assistant_text="我来处理但没动作",
    )
    FailureTaskOutcomeJournal(
        tmp_path / "data" / "autonomy" / "failure_task_outcomes.jsonl"
    ).append(
        task_id="task-1",
        failure_class="no_tool_call",
        failure_ids=[event.id],
        linked_failure_count=1,
        action="passed",
        target_file="backend/core/commander.py",
        verifiable_by="pytest backend/tests/test_unfulfilled_intent_guard.py -q",
        test_status="passed",
    )
    discovery = TaskDiscovery(store, tmp_path, sources=[FailureEventSource()])

    report = discovery.run()

    assert report.discovered == 0
    assert report.inserted == 0
    assert report.skipped[0]["status"] == "covered"
    assert report.skipped[0]["reason"] == "already_covered"


def test_failure_event_task_id_ignores_volatile_linked_ids():
    first_id, _ = compute_id(
        "failure_event",
        "backend/core/commander.py",
        "pytest regression.py -q",
        "no_tool_call:backend/core/commander.py\nfailure_ids=fail_1\nlinked_failure_count=1\nsources=didnt_act",
    )
    second_id, _ = compute_id(
        "failure_event",
        "backend/core/commander.py",
        "pytest regression.py -q",
        "no_tool_call:backend/core/commander.py\nfailure_ids=fail_1,fail_2\nlinked_failure_count=2\nsources=bad_answer,didnt_act",
    )

    assert first_id == second_id


# ── TaskDiscovery orchestration ─────────────────────────────────


def _make_pytest_cache(root, *nodes):
    cache = root / ".pytest_cache" / "v" / "cache"
    cache.mkdir(parents=True)
    for node in nodes:
        _write_target_file(root, node)
    cache.joinpath("lastfailed").write_text(json.dumps({n: True for n in nodes}))


def test_discovery_dedups_across_cycles(tmp_path, store):
    _make_pytest_cache(tmp_path, "tests/test_a.py::test_one")
    discovery = TaskDiscovery(
        store, tmp_path, sources=[PytestLastFailedSource(confirm_current_failure=False)]
    )

    first = discovery.run()
    second = discovery.run()

    assert first.discovered == 1
    assert first.inserted == 1
    # Second cycle sees the same failure and emits zero new rows.
    assert second.discovered == 1
    assert second.inserted == 0
    assert store.counts() == {"pending": 1}


def test_discovery_one_bad_source_does_not_kill_cycle(tmp_path, store):
    class _Bad(TaskSource):
        source_type = "build"
        def discover(self, project_root):
            raise RuntimeError("boom")

    _make_pytest_cache(tmp_path, "tests/test_a.py::test_one")
    discovery = TaskDiscovery(
        store, tmp_path, sources=[_Bad(), PytestLastFailedSource(confirm_current_failure=False)]
    )
    report = discovery.run()
    assert report.inserted == 1
    assert "failing_test" in report.by_source


def test_discovery_skips_already_running(tmp_path, store):
    """Re-discovery must not flip a running task back to pending."""
    _make_pytest_cache(tmp_path, "tests/test_a.py::test_one")
    discovery = TaskDiscovery(
        store, tmp_path, sources=[PytestLastFailedSource(confirm_current_failure=False)]
    )
    discovery.run()

    task = store.next_pending()
    assert task is not None
    store.update(task.id, status="running")

    again = discovery.run()
    assert again.inserted == 0  # upsert preserves the in-flight row
    fresh = store.get(task.id)
    assert fresh is not None and fresh.status == "running"
