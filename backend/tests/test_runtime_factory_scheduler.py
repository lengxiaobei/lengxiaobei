"""Runtime scheduler wiring regressions."""

from __future__ import annotations

from backend.core.runtime_factory import build_runtime


def test_microtask_runner_is_not_wired_by_default(tmp_path):
    runtime = build_runtime(project_root=tmp_path, data_dir=tmp_path / "data")

    assert not hasattr(runtime, "autonomy")
    assert not hasattr(runtime, "task_runner")
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is False
    assert runtime.scheduler.has_job("autonomy-loop") is False
    assert runtime.scheduler.has_job("reflection") is False
    assert runtime.scheduler.has_job("daily-review") is False
    assert runtime.scheduler.has_job("weekly-cleanup") is False


def test_runtime_default_data_dir_keeps_task_runner_disabled(tmp_path):
    runtime = build_runtime(project_root=tmp_path)

    assert not hasattr(runtime, "autonomy")
    assert not hasattr(runtime, "task_runner")
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False


def test_autonomy_v2_auto_tick_env_flag_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_V2_AUTO_TICK", "1")

    runtime = build_runtime(project_root=tmp_path, data_dir=tmp_path / "data")

    assert not hasattr(runtime, "autonomy")
    assert not hasattr(runtime, "task_runner")
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is False
