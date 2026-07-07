from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.memory.sqlite_backend import SQLiteBackend
from backend.storage.failure_pattern_store import SQLiteFailurePatternStore
from backend.storage.profile_store import SQLiteProfileStore


def _connect_factory(db_path: Path):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    return connect


def test_failure_pattern_store_increments_and_resolves_patterns(tmp_path: Path) -> None:
    connect = _connect_factory(tmp_path / "failure.db")
    with connect() as conn:
        SQLiteFailurePatternStore.ensure_schema(conn)
    store = SQLiteFailurePatternStore(connect)

    first = store.record_failure_pattern("timeout", "shell", "timeout:30s")
    second = store.record_failure_pattern("timeout again", "shell", "timeout:30s")

    assert first == second
    unresolved = store.get_failure_patterns(tool="shell", min_occurrences=2)
    assert len(unresolved) == 1
    assert unresolved[0]["occurrence_count"] == 2

    store.resolve_failure_pattern(first, resolution="increase timeout")

    assert store.get_failure_patterns(tool="shell", min_occurrences=1) == []
    resolved = store.get_failure_patterns(
        tool="shell",
        unresolved_only=False,
        min_occurrences=1,
    )
    assert resolved[0]["resolved"] == 1
    assert resolved[0]["resolution"] == "increase timeout"


def test_profile_store_overwrites_profile_values(tmp_path: Path) -> None:
    connect = _connect_factory(tmp_path / "profile.db")
    with connect() as conn:
        SQLiteProfileStore.ensure_schema(conn)
    store = SQLiteProfileStore(connect)

    store.set_user_profile("user", "冷小北")
    store.set_user_profile("user", "冷小北: 做 AI 工具")

    assert store.get_user_profile("user") == "冷小北: 做 AI 工具"
    assert store.get_user_profile("missing") is None


def test_sqlite_backend_failure_and_profile_methods_delegate(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "agent.db")

    pattern_id = backend.record_failure_pattern("bad args", "tool-x", "bad-args")
    backend.record_failure_pattern("bad args again", "tool-x", "bad-args")
    backend.set_user_profile("memory", "偏好短回复")

    patterns = backend.get_failure_patterns(tool="tool-x")

    assert patterns[0]["id"] == pattern_id
    assert patterns[0]["occurrence_count"] == 2
    assert backend.get_user_profile("memory") == "偏好短回复"
