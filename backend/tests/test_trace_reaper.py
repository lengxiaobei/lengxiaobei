"""Tests for the trace stuck-run reaper."""

from __future__ import annotations

import time

import pytest

from backend.memory.sqlite_backend import SQLiteBackend


@pytest.fixture
def db(tmp_path):
    return SQLiteBackend(tmp_path / "agent.db")


def test_reap_flips_stale_running_to_timeout(db):
    rid_fresh = db.trace_start_run("fresh", "web")
    rid_stuck = db.trace_start_run("stuck", "web")
    # Backdate the stuck row.
    with db.connect() as conn:
        conn.execute(
            "UPDATE agent_runs SET created_at=? WHERE id=?",
            (time.time() - 3600, rid_stuck),
        )

    reaped = db.trace_reap_stale_runs(max_age_seconds=300)
    assert reaped == 1

    with db.connect() as conn:
        row_stuck = conn.execute(
            "SELECT status, final_reply, finished_at FROM agent_runs WHERE id=?",
            (rid_stuck,),
        ).fetchone()
        row_fresh = conn.execute(
            "SELECT status FROM agent_runs WHERE id=?", (rid_fresh,),
        ).fetchone()

    assert row_stuck["status"] == "timeout"
    assert "reaped by watchdog" in row_stuck["final_reply"]
    assert row_stuck["finished_at"] > 0
    assert row_fresh["status"] == "running"  # fresh row left alone


def test_reap_no_op_when_nothing_stale(db):
    db.trace_start_run("recent", "web")
    assert db.trace_reap_stale_runs(max_age_seconds=300) == 0


def test_reap_handles_completed_runs(db):
    rid = db.trace_start_run("done", "web")
    db.trace_finish_run(rid, status="completed", final_reply="ok")
    # Backdate but it's already not 'running', so reaper ignores it.
    with db.connect() as conn:
        conn.execute(
            "UPDATE agent_runs SET created_at=? WHERE id=?",
            (time.time() - 3600, rid),
        )
    assert db.trace_reap_stale_runs(max_age_seconds=60) == 0
