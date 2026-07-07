"""Tests for case-insensitive search on memory / sessions."""

from __future__ import annotations

import time

import pytest

from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree


@pytest.fixture
def db(tmp_path):
    return SQLiteBackend(tmp_path / "agent.db")


@pytest.fixture
def memory(tmp_path):
    return MemoryTree(SQLiteBackend(tmp_path / "agent.db"))


# ── memory_nodes ──────────────────────────────────────────────


def test_memory_search_finds_mixed_case_ascii(memory):
    memory.add_node("Notes about Hermes design", node_type="fact")
    # search lower-case → finds mixed-case
    assert memory.search("hermes")
    assert memory.search("HERMES")
    assert memory.search("Hermes")


def test_memory_search_finds_cjk_mixed_with_ascii(memory):
    memory.add_node("讨论 PyTHon 项目细节", node_type="fact")
    # Old LIKE would have missed pytHon if any byte>127 present.
    assert memory.search("python")
    assert memory.search("项目")


def test_search_memory_nodes_lower_case_query(db):
    db.insert_memory_node(content="The QUICK brown FOX", node_type="fact")
    hits = db.search_memory_nodes("quick")
    assert hits and "QUICK" in hits[0]["content"]


def test_search_memory_nodes_keywords_case_insensitive(db):
    db.insert_memory_node(content="Run Hermes again", node_type="fact")
    hits = db.search_memory_nodes_by_keywords(["hermes"])
    assert hits
    assert any("Hermes" in r["content"] for r in hits)


# ── conversations search (FTS LIKE fallback) ─────────────────


def test_conversations_search_lower_finds_mixed(db):
    db.record_conversation_turn(
        channel="web",
        user_message="昨天讨论了 Hermes 的 Ralph loop",
        assistant_message="对，Ralph 是 Hermes 的核心机制",
    )
    # tiny sleep so the conversation row is written before the search
    time.sleep(0.05)
    hits = db.search_sessions("hermes")
    assert hits and "Hermes" in str(hits[0]["messages"])
    hits2 = db.search_sessions("RALPH")
    assert hits2
