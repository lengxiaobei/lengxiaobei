from pathlib import Path
import sqlite3

from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree
from backend.memory.vector_store import VectorStore


def test_memory_tree_crud_and_vector_search(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    tree = MemoryTree(sqlite)
    vector = VectorStore(tree, sqlite=sqlite, persist_dir=str(tmp_path / "chroma"))

    node = tree.add_node("OpenHuman memory tree banana", "knowledge")
    vector.index_node(node)

    assert tree.get(node["id"])["content"].startswith("OpenHuman")
    assert vector.search("banana", limit=1)[0]["id"] == node["id"]

    updated = tree.update_node(node["id"], summary="fruit memory")
    assert updated["summary"] == "fruit memory"
    assert tree.delete_node(node["id"]) is True


def test_sqlite_backend_migrates_legacy_memory_archive_columns(tmp_path: Path):
    db_path = tmp_path / "agent.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE memory_nodes (
                id TEXT PRIMARY KEY,
                parent_id TEXT,
                path TEXT,
                type TEXT NOT NULL,
                content TEXT NOT NULL,
                summary TEXT,
                embedding TEXT,
                metadata TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )

    sqlite = SQLiteBackend(db_path)

    with sqlite.connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()}
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(memory_nodes)").fetchall()}
    assert {"last_recalled_at", "recall_count", "archived"} <= columns
    assert "idx_memory_archived" in indexes
