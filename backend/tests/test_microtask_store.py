"""Tests for MicroTask data layer."""

from __future__ import annotations

import pytest

from backend.memory.sqlite_backend import SQLiteBackend
from backend.autonomy.microtask import (
    MicroTaskStore,
    compute_id,
    make_microtask,
    PRIORITY_BY_SOURCE,
)


@pytest.fixture
def store(tmp_path):
    db = SQLiteBackend(tmp_path / "agent.db")
    return MicroTaskStore(db)


def test_compute_id_is_deterministic():
    a, _ = compute_id("lint", "backend/x.py", "ruff check", "E501 line too long")
    b, _ = compute_id("lint", "backend/x.py", "ruff check", "E501 line too long")
    assert a == b


def test_compute_id_collapses_whitespace_noise():
    a, _ = compute_id("lint", "x.py", "v", "E501  line  too long")
    b, _ = compute_id("lint", "x.py", "v", "E501 line too long")
    assert a == b


def test_compute_id_differs_for_different_files():
    a, _ = compute_id("lint", "x.py", "v", "E501")
    b, _ = compute_id("lint", "y.py", "v", "E501")
    assert a != b


def test_make_microtask_uses_priority_map():
    t = make_microtask(
        source_type="failing_test",
        target_file="t.py",
        verifiable_by="pytest t.py",
        acceptance="exit_code==0",
        error_message="boom",
    )
    assert t.priority == PRIORITY_BY_SOURCE["failing_test"]
    assert t.status == "pending"
    assert t.error_hash


def test_upsert_dedups_same_failure(store):
    t = make_microtask(
        source_type="lint", target_file="x.py",
        verifiable_by="ruff x.py", acceptance="exit_code==0",
        error_message="E501",
    )
    a, created_a = store.upsert_pending(t)
    b, created_b = store.upsert_pending(t)
    assert created_a is True
    assert created_b is False
    assert a.id == b.id


def test_next_pending_orders_by_priority(store):
    high = make_microtask(
        source_type="failing_test", target_file="t.py",
        verifiable_by="pytest t.py", acceptance="exit_code==0",
        error_message="fail",
    )
    low = make_microtask(
        source_type="lint", target_file="x.py",
        verifiable_by="ruff x.py", acceptance="exit_code==0",
        error_message="E501",
    )
    store.upsert_pending(low)
    store.upsert_pending(high)
    nxt = store.next_pending()
    assert nxt is not None
    assert nxt.id == high.id


def test_bump_attempts_quarantines_at_max(store):
    t = make_microtask(
        source_type="lint", target_file="x.py",
        verifiable_by="ruff x.py", acceptance="exit_code==0",
        error_message="E501",
        max_attempts=2,
    )
    store.upsert_pending(t)
    store.bump_attempts(t.id)
    after = store.bump_attempts(t.id)
    assert after is not None
    assert after.attempts == 2
    assert after.status == "quarantined"


def test_update_persists_test_status(store):
    t = make_microtask(
        source_type="lint", target_file="x.py",
        verifiable_by="ruff x.py", acceptance="exit_code==0",
        error_message="E501",
    )
    store.upsert_pending(t)
    updated = store.update(t.id, last_test_status="failed", status="reverted")
    assert updated is not None
    assert updated.last_test_status == "failed"
    assert updated.status == "reverted"


def test_counts_groups_by_status(store):
    store.upsert_pending(make_microtask(
        source_type="lint", target_file="a.py",
        verifiable_by="ruff a.py", acceptance="exit_code==0", error_message="E1",
    ))
    store.upsert_pending(make_microtask(
        source_type="lint", target_file="b.py",
        verifiable_by="ruff b.py", acceptance="exit_code==0", error_message="E2",
    ))
    assert store.counts() == {"pending": 2}


def test_record_tick_persists_durable_stats(store):
    store.record_tick(
        task_id="task-1",
        action="passed",
        detail="awaiting review",
        test_status="passed",
        branch="lengxb/autonomy/task-1",
        sha="abc123",
        elapsed_ms=123.4,
    )
    store.record_tick(
        task_id=None,
        action="no_task",
        detail="queue empty",
        elapsed_ms=1.0,
    )

    stats = store.tick_stats()

    assert stats["total_ticks"] == 2
    assert stats["productive_ticks"] == 1
    assert stats["no_task_ticks"] == 1
    assert stats["by_test_status"] == {"passed": 1}
    recent = store.recent_ticks(limit=2)
    assert len(recent) == 2
    assert {row["action"] for row in recent} == {"passed", "no_task"}
