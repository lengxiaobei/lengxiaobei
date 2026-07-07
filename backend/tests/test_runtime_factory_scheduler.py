"""Runtime scheduler wiring regressions."""

from __future__ import annotations

from backend.autonomy.failure_event import FailureEventJournal
from backend.core.runtime_factory import build_runtime


def test_microtask_runner_is_wired_but_not_scheduled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_V2_AUTO_TICK", raising=False)

    runtime = build_runtime(project_root=tmp_path, data_dir=tmp_path / "data")

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is not None
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is False
    assert runtime.scheduler.has_job("autonomy-loop") is False
    assert runtime.scheduler.has_job("reflection") is False
    assert runtime.scheduler.has_job("daily-review") is False
    assert runtime.scheduler.has_job("weekly-cleanup") is False


def test_runtime_default_data_dir_wires_task_runner_without_auto_tick(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_V2_AUTO_TICK", raising=False)

    runtime = build_runtime(project_root=tmp_path)

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is not None
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False


def test_internal_runtime_wires_task_runner_for_debug_api(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_V2_AUTO_TICK", raising=False)

    runtime = build_runtime(
        project_root=tmp_path,
        data_dir=tmp_path / "data",
        enable_internal_runtime=True,
    )

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is not None
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is False


def test_failure_event_discovery_uses_runtime_data_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_V2_AUTO_TICK", raising=False)
    root = tmp_path / "project"
    data = tmp_path / "custom-data"
    owner = root / "backend" / "core" / "commander.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("# commander\n", encoding="utf-8")
    FailureEventJournal(data / "failure_events.jsonl").append(
        source="didnt_act",
        user_signal="didnt_act_button",
        assistant_text="我来查但没有动作",
    )

    runtime = build_runtime(project_root=root, data_dir=data)
    report = runtime.task_runner.discovery.run(source_types={"failure_event"})

    assert report.inserted == 1
    assert runtime.task_runner.store.counts() == {"pending": 1}


def test_autonomy_v2_tick_requires_explicit_env_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_V2_AUTO_TICK", "1")

    runtime = build_runtime(project_root=tmp_path, data_dir=tmp_path / "data")

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is not None
    assert runtime.scheduler.has_job("autonomy-v2-tick") is True
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is True
