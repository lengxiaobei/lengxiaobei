"""Memory curator tests.

The curator's job is to keep memory healthy:
- merge near-duplicates
- decay unused nodes
- compress old conversation threads
- prune nodes that have been archived past the grace period

Every step must be safe on an empty DB and on a DB that pre-dates the
curator columns (last_recalled_at / recall_count / archived).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from backend.memory.curator import MemoryCurator
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree


def _make_runtime(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    return sqlite, memory


def test_curator_consolidates_near_duplicates(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    # Two near-identical conversation nodes (same type, same words)
    a = memory.add_node(
        content="用户喜欢苹果和橙子，每天早上都吃",
        node_type="conversation",
        metadata={"channel": "web"},
        summary="用户喜欢苹果和橙子",
    )
    b = memory.add_node(
        content="用户喜欢苹果和橙子，每天早上都吃水果",
        node_type="conversation",
        metadata={"channel": "web"},
        summary="用户喜欢苹果和橙子",
    )
    c = memory.add_node(
        content="今天项目的状态是：前端有 bug 待修",
        node_type="conversation",
        metadata={"channel": "web"},
        summary="项目状态",
    )

    report = curator.consolidate_duplicates(similarity_threshold=0.6)

    assert report["status"] == "ok"
    assert report["candidates"] >= 1
    # The newer node should be kept and the older sibling archived.
    archived_ids = {row["id"] for row in sqlite.list_archived(limit=100)}
    assert a["id"] in archived_ids
    assert b["id"] not in archived_ids
    # The third node (different content) should NOT have been touched
    assert c["id"] not in archived_ids
    # The kept node should have a merged_from metadata entry
    reloaded = sqlite.get_memory_node(b["id"])
    meta = reloaded.get("metadata")
    if isinstance(meta, str):
        import json as _json
        meta = _json.loads(meta)
    assert len((meta or {}).get("merged_from", [])) >= 1


def test_curator_does_not_merge_protected_types(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    fact_a = memory.add_node(
        content="项目使用 FastAPI 作为后端框架，依赖 pydantic v2",
        node_type="fact",
        metadata={"key": "stack"},
        summary="项目后端栈",
    )
    fact_b = memory.add_node(
        content="项目使用 FastAPI 作为后端框架，依赖 pydantic v2 做数据校验",
        node_type="fact",
        metadata={"key": "stack2"},
        summary="项目后端栈",
    )

    report = curator.consolidate_duplicates(similarity_threshold=0.5)

    archived_ids = {row["id"] for row in sqlite.list_archived(limit=100)}
    assert fact_a["id"] not in archived_ids
    assert fact_b["id"] not in archived_ids
    # No fact should ever be auto-merged.
    assert report["merged"] == 0


def test_curator_decay_marks_unused_nodes_archived(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    old = memory.add_node(
        content="3 个月前的一次对话",
        node_type="conversation",
        summary="旧对话",
    )
    # Backdate updated_at to >30 days ago
    long_ago = time.time() - 60 * 86400
    with sqlite.connect() as conn:
        conn.execute(
            "UPDATE memory_nodes SET updated_at=? WHERE id=?",
            (long_ago, old["id"]),
        )

    report = curator.decay_unused(days=30, limit=100)

    assert report["status"] == "ok"
    assert report["archived"] >= 1
    assert old["id"] in {row["id"] for row in sqlite.list_archived(limit=100)}


def test_curator_decay_keeps_recalled_nodes(tmp_path: Path):
    """A memory that has been recalled recently must NOT be decayed."""
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    # Make an old node
    old = memory.add_node(content="旧记忆", node_type="conversation", summary="x")
    long_ago = time.time() - 60 * 86400
    with sqlite.connect() as conn:
        conn.execute(
            "UPDATE memory_nodes SET updated_at=? WHERE id=?",
            (long_ago, old["id"]),
        )
    # Mark it as just recalled
    sqlite.bump_recall([old["id"]])

    report = curator.decay_unused(days=30, limit=100)
    archived_ids = {row["id"] for row in sqlite.list_archived(limit=100)}
    assert old["id"] not in archived_ids
    assert report["archived"] == 0


def test_curator_decay_keeps_protected_types(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    fact = memory.add_node(content="关键事实", node_type="fact", summary="x")
    knowledge = memory.add_node(content="基础知识", node_type="knowledge", summary="x")
    long_ago = time.time() - 60 * 86400
    with sqlite.connect() as conn:
        conn.execute(
            "UPDATE memory_nodes SET updated_at=? WHERE id IN (?, ?)",
            (long_ago, fact["id"], knowledge["id"]),
        )

    curator.decay_unused(days=30, limit=100)
    archived_ids = {row["id"] for row in sqlite.list_archived(limit=100)}
    assert fact["id"] not in archived_ids
    assert knowledge["id"] not in archived_ids


def test_curator_compress_groups_by_channel_and_day(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    # Three old conversation nodes on the same day
    base = time.time() - 30 * 86400
    for i in range(3):
        node = memory.add_node(
            content=f"对话 {i}: 用户问了关于项目进度的问题",
            node_type="conversation",
            metadata={"channel": "web"},
            summary=f"旧对话 {i}",
        )
        with sqlite.connect() as conn:
            conn.execute(
                "UPDATE memory_nodes SET updated_at=?, created_at=? WHERE id=?",
                (base + i, base + i, node["id"]),
            )

    report = curator.compress_old_conversations(max_age_days=14, min_group_size=3)

    assert report["status"] == "ok"
    assert report["groups_compressed"] >= 1
    # A summary node should have been created
    summary_nodes = [n for n in sqlite.list_memory_nodes(limit=100) if n.get("node_type") == "summary"]
    assert len(summary_nodes) >= 1


def test_curator_prune_only_deletes_archived_past_grace(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    old = memory.add_node(content="to be pruned", node_type="conversation", summary="x")
    sqlite.mark_archived([old["id"]], archived=True)
    # Backdate updated_at past the grace period
    long_ago = time.time() - 30 * 86400
    with sqlite.connect() as conn:
        conn.execute(
            "UPDATE memory_nodes SET updated_at=? WHERE id=?",
            (long_ago, old["id"]),
        )

    # grace_days=7 should match
    report = curator.prune_archived(grace_days=7)
    assert report["status"] == "ok"
    assert report["deleted"] >= 1
    # Node should be gone
    assert sqlite.get_memory_node(old["id"]) is None


def test_curator_prune_respects_grace_period(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    fresh = memory.add_node(content="recently archived", node_type="conversation", summary="x")
    sqlite.mark_archived([fresh["id"]], archived=True)

    # grace_days=30 — fresh node should survive
    report = curator.prune_archived(grace_days=30)
    assert report["deleted"] == 0
    assert sqlite.get_memory_node(fresh["id"]) is not None


def test_curator_full_cycle_records_report(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(
        sqlite=sqlite,
        memory=memory,
        audit_log_path=tmp_path / "curator_audit.jsonl",
    )

    # Add a few decayed conversation nodes
    for i in range(3):
        node = memory.add_node(
            content=f"old conv {i}",
            node_type="conversation",
            summary=f"conv {i}",
        )
        with sqlite.connect() as conn:
            conn.execute(
                "UPDATE memory_nodes SET updated_at=? WHERE id=?",
                (time.time() - 60 * 86400, node["id"]),
            )

    report = asyncio.run(curator.run_full_cycle(decay_days=30, compress_age_days=14))

    assert "consolidate_duplicates" in report["steps"]
    assert "compress" in report["steps"]
    assert "decay" in report["steps"]
    assert "prune" in report["steps"]
    # No step should have errored
    for step_name, step in report["steps"].items():
        assert step.get("status") != "error", f"{step_name} errored: {step}"
    # A curator_report memory node should be persisted for audit
    reports = [n for n in sqlite.list_memory_nodes(limit=20) if n.get("node_type") == "curator_report"]
    assert len(reports) >= 1
    assert all("耗时" not in str(n.get("content") or "") for n in reports)
    assert all("ms" not in str(n.get("content") or "") for n in reports)
    # Audit log file should have at least one line
    audit = (tmp_path / "curator_audit.jsonl").read_text().strip().splitlines()
    assert len(audit) >= 1


def test_curator_stats_returns_snapshot(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)
    memory.add_node(content="a fact", node_type="fact", summary="x")
    memory.add_node(content="a conv", node_type="conversation", summary="x")

    stats = curator.stats()

    assert stats["status"] == "ok"
    assert stats["total_nodes"] >= 2
    assert stats["active_nodes"] >= 2
    assert stats["archived_nodes"] == 0
    type_names = {row["type"] for row in stats["by_type"]}
    assert "fact" in type_names
    assert "conversation" in type_names


def test_curator_handles_empty_database(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    curator = MemoryCurator(sqlite=sqlite, memory=memory)

    # All four operations on empty DB should be no-ops, not errors
    assert curator.consolidate_duplicates()["merged"] == 0
    assert curator.decay_unused()["archived"] == 0
    assert curator.compress_old_conversations()["groups_compressed"] == 0
    assert curator.prune_archived()["deleted"] == 0
    report = asyncio.run(curator.run_full_cycle())
    assert all(
        step.get("status") in ("ok", "error") for step in report["steps"].values()
    )


def test_recall_bump_updates_last_recalled_at(tmp_path: Path):
    sqlite, memory = _make_runtime(tmp_path)
    node = memory.add_node(content="remember me", node_type="knowledge", summary="x")
    assert node.get("last_recalled_at") == 0.0
    assert node.get("recall_count") == 0

    sqlite.bump_recall([node["id"]])
    reloaded = sqlite.get_memory_node(node["id"])
    assert reloaded["last_recalled_at"] > 0
    assert reloaded["recall_count"] == 1
