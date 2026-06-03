"""Editable memory tree API.

参考来源：OpenHuman 的记忆树：节点可层级化、可编辑、可摘要、可检索，并能被同步器写入。
增强：接入 VectorStore 进行语义混合检索。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class MemoryTree:
    """长期记忆树门面，隔离 SQLite/向量库具体实现。"""

    def __init__(self, sqlite_backend: Any, vector_store: Any | None = None):
        self.sqlite = sqlite_backend
        self._vector_store = vector_store

    @property
    def vector_store(self) -> Any | None:
        return self._vector_store

    @vector_store.setter
    def vector_store(self, store: Any) -> None:
        self._vector_store = store

    def add_node(
        self,
        content: str,
        node_type: str = "knowledge",
        parent_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        summary: str | None = None,
    ) -> dict[str, Any]:
        """写入一个 OpenHuman 风格记忆节点。"""
        node = self.sqlite.insert_memory_node(content, node_type, parent_id, metadata, summary)
        # Auto-index in vector store if available
        if self._vector_store and node:
            try:
                self._vector_store.index_node(node)
            except Exception:
                logger.debug("Failed to index node %s in vector store", node.get("id"), exc_info=True)
        return node

    def update_node(self, node_id: str, **changes: Any) -> dict[str, Any] | None:
        """允许人工修正记忆，这是 OpenHuman 记忆系统的关键特征。"""
        node = self.sqlite.update_memory_node(node_id, **changes)
        if self._vector_store and node:
            try:
                self._vector_store.index_node(node)
            except Exception:
                logger.debug("Failed to re-index node %s after update", node_id, exc_info=True)
        return node

    def delete_node(self, node_id: str) -> bool:
        return self.sqlite.delete_memory_node(node_id)

    def get(self, node_id: str) -> dict[str, Any] | None:
        return self.sqlite.get_memory_node(node_id)

    def search(self, query: str, limit: int = 10, node_types: list[str] | None = None) -> list[dict[str, Any]]:
        """Hybrid search: blend vector similarity with keyword matching.

        当 VectorStore 可用时，优先使用语义检索，补充关键词结果。
        否则回退到 SQLite LIKE 查询。
        """
        query = (query or "").strip()
        if not query:
            return self.list_recent(limit=limit, node_types=node_types)

        keyword_results: list[dict[str, Any]] = []
        vector_results: list[dict[str, Any]] = []

        # Always run keyword search
        try:
            keyword_results = self.sqlite.search_memory_nodes(query, limit=limit)
        except Exception:
            logger.debug("Keyword search failed for query '%s'", query[:50], exc_info=True)

        # Also run vector search if available
        if self._vector_store:
            try:
                vector_results = self._vector_store.search(query, limit=limit)
            except Exception:
                logger.debug("Vector search failed for query '%s'", query[:50], exc_info=True)

        # If only one source returned results, use it directly
        if not vector_results:
            results = keyword_results
        elif not keyword_results:
            results = vector_results
        else:
            # Blend: deduplicate by node id, boost vector scores by 1.5x
            seen: set[str] = set()
            merged: list[dict[str, Any]] = []

            for node in keyword_results:
                nid = str(node.get("id", ""))
                if nid not in seen:
                    seen.add(nid)
                    merged.append(node)

            for node in vector_results:
                nid = str(node.get("id", ""))
                if nid in seen:
                    continue
                seen.add(nid)
                score = node.get("score", 0)
                if isinstance(score, (int, float)):
                    node = {**node, "score": score * 1.5}
                merged.append(node)

            merged.sort(key=lambda n: n.get("score", 0), reverse=True)
            results = merged

        # Filter by node_types if specified
        if node_types:
            type_set = set(node_types)
            results = [n for n in results if n.get("type", n.get("node_type", "")) in type_set]

        return results[:limit]

    def children(self, parent_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return self.sqlite.list_memory_nodes(limit=limit, parent_id=parent_id)

    def tree(self, root_id: str | None = None, limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
        # Pagination must use a single, consistent ordering — otherwise
        # pages will overlap or skip rows. list_memory_nodes uses
        # updated_at DESC; memory_tree uses path. We use list_memory_nodes
        # for the flat paginated case (no root_id), and only fall back to
        # the path-ordered tree when the caller explicitly asks for a subtree.
        if root_id is None:
            return self.sqlite.list_memory_nodes(limit=limit, offset=offset)
        return self.sqlite.memory_tree(root_id=root_id, limit=limit)

    def list_recent(self, limit: int = 100, node_types: list[str] | None = None) -> list[dict[str, Any]]:
        if node_types and len(node_types) == 1:
            return self.sqlite.list_memory_nodes(limit=limit, node_type=node_types[0])
        results = self.sqlite.list_memory_nodes(limit=limit)
        if node_types:
            type_set = set(node_types)
            results = [n for n in results if n.get("type", n.get("node_type", "")) in type_set]
        return results

    def count(self, node_type: str | None = None) -> int:
        """Count memory nodes, optionally filtered by type."""
        with self.sqlite.connect() as conn:
            if node_type:
                row = conn.execute("SELECT COUNT(*) as c FROM memory_nodes WHERE type = ?", (node_type,)).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) as c FROM memory_nodes").fetchone()
        return row["c"] if row else 0

    def prune(self, keep_count: int = 5000) -> int:
        """Remove oldest nodes beyond keep_count. Returns count removed."""
        total = self.count()
        if total <= keep_count:
            return 0
        to_remove = total - keep_count
        with self.sqlite.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM memory_nodes ORDER BY created_at ASC LIMIT ?",
                (to_remove,),
            ).fetchall()
            for row in rows:
                conn.execute("DELETE FROM memory_nodes WHERE id = ?", (row["id"],))
        return len(rows)
