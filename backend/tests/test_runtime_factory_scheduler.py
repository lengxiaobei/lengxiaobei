"""Runtime scheduler wiring regressions."""

from __future__ import annotations

from backend.core.runtime_factory import build_runtime


def test_autonomy_v2_tick_is_not_scheduled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_V2_AUTO_TICK", raising=False)

    runtime = build_runtime(project_root=tmp_path, data_dir=tmp_path / "data")

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is None
    assert runtime.scheduler.has_job("autonomy-v2-tick") is False
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is False
    assert runtime.scheduler.has_job("autonomy-loop") is False
    assert runtime.scheduler.has_job("reflection") is False
    assert runtime.scheduler.has_job("daily-review") is False
    assert runtime.scheduler.has_job("weekly-cleanup") is False


def test_runtime_default_data_dir_does_not_wire_task_runner(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_V2_AUTO_TICK", raising=False)

    runtime = build_runtime(project_root=tmp_path)

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is None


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


def test_autonomy_v2_tick_requires_explicit_env_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_V2_AUTO_TICK", "1")

    runtime = build_runtime(project_root=tmp_path, data_dir=tmp_path / "data")

    assert not hasattr(runtime, "autonomy")
    assert runtime.task_runner is not None
    assert runtime.scheduler.has_job("autonomy-v2-tick") is True
    assert runtime.scheduler.has_job("autonomy-v2-cleanup") is True
