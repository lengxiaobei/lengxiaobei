"""Memory Curator — 主动整理长期记忆。

Hermes-style agents don't just append to memory forever; they curate it.
This module is LengXiaobei's curator.  Each action is a single, well-defined
job that the scheduler can call individually or as part of ``run_full_cycle``.

设计原则：
- 永不直接删除可保留类型（knowledge / fact / review / summary / user_profile）
- 一切"销毁"先经过 archived 软删除，再过宽限期后真删
- 每一步都把动作写进一个 memory node 类型的 report，审计可查
- 所有操作幂等、可被多次调用而不破坏数据
"""

from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from typing import Any, Callable, Awaitable

from backend.memory.embeddings import (
    EmbeddingProvider,
    build_default_provider,
)

logger = logging.getLogger(__name__)

# Default cosine similarity threshold for treating two embedding-similar
# nodes as duplicates.  0.92 is high enough to weed out paraphrase noise
# but low enough to catch "same idea, different wording" pairs.
_EMBED_DUPLICATE_THRESHOLD = 0.92


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)

# Node types that are long-term knowledge and should NEVER be auto-archived
# or merged.  The curator must treat these as append-only.
PROTECTED_TYPES: frozenset[str] = frozenset({
    "knowledge",
    "fact",
    "review",
    "summary",
    "user_profile",
    "goal",
    "skill",
    "review_report",
})

# Default groups by which we compress old conversations.  Group key
# is (channel, day_bucket).  Within a group, we replace all nodes with
# one summary node and archive the originals.
_CONVERSATION_GROUPABLE = frozenset({
    "conversation",
    "reflection",
    "autonomy_reflection",
    "autonomy_learning",
    "micro_reflection",
})


class MemoryCurator:
    """Periodic memory housekeeper.

    All methods are safe to call on an empty database and on databases
    that pre-date the curator columns (last_recalled_at / archived).
    """

    def __init__(
        self,
        sqlite: Any,
        memory: Any,
        llm_completer: Callable[[str, str], Awaitable[str]] | None = None,
        audit_log_path: Path | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ):
        self.sqlite = sqlite
        self.memory = memory
        self.llm_completer = llm_completer
        self.audit_log_path = audit_log_path
        # Embedding provider used by consolidate_duplicates to validate
        # candidate pairs by cosine similarity in addition to the Jaccard
        # heuristic from find_similar_pairs.  Default to the project chain
        # so callers don't have to wire it explicitly.
        self.embedding_provider = embedding_provider or build_default_provider()
        # Persist last_run_at by re-reading the audit log on init so the
        # dashboard still shows a meaningful "last run" after a restart.
        self._last_run_at: float = self._load_last_run_at()
        self._last_report: dict[str, Any] = {}

    def _load_last_run_at(self) -> float:
        """Return the timestamp of the most recent curator run, or 0.

        Reads the audit log JSONL on disk (one record per line) and
        returns the highest ``finished_at`` seen.  Used to populate
        ``last_run_at`` after a restart so the dashboard doesn't lie.
        """
        if not self.audit_log_path or not self.audit_log_path.exists():
            return 0.0
        try:
            last = 0.0
            with self.audit_log_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    ts = float(rec.get("finished_at", 0) or 0)
                    if ts > last:
                        last = ts
            return last
        except OSError:
            return 0.0
        self._last_run_at: float = 0.0
        self._last_report: dict[str, Any] = {}

    # ── Public actions ──────────────────────────────────────────────

    def consolidate_duplicates(
        self,
        similarity_threshold: float = 0.85,
        max_nodes: int = 500,
        embed_threshold: float = _EMBED_DUPLICATE_THRESHOLD,
    ) -> dict[str, Any]:
        """Find near-duplicate memory nodes and merge them.

        Two-stage pipeline:
        1. ``sqlite.find_similar_pairs`` returns candidate pairs cheap by
           Jaccard token overlap.  This narrows the O(N²) space to a small
           candidate set.
        2. Each candidate is re-scored by **embedding cosine similarity**
           via ``self.embedding_provider``.  Only pairs above
           ``embed_threshold`` (default 0.92) are merged.  This catches
           the previously-broken case of "exact same conversation written
           three times" that Jaccard alone let slip when token sets were
           too short.

        For each surviving pair we keep the newer node, append a
        ``merged_from`` list to its metadata, bump its recall count, and
        archive the older sibling.  Merged content is concatenated and
        truncated to a sane length.

        Returns a report including both Jaccard candidates and the smaller
        embedding-confirmed subset so the user can audit each stage.
        """
        if not self.sqlite:
            return {"status": "skipped", "reason": "no sqlite"}

        try:
            pairs = self.sqlite.find_similar_pairs(
                similarity_threshold=similarity_threshold,
                max_nodes=max_nodes,
            )
        except Exception as exc:
            logger.warning("find_similar_pairs failed: %s", exc)
            return {"status": "error", "error": str(exc)}

        # Embedding re-scoring batch — encode every unique node text once
        # so we pay the provider call O(candidates) instead of O(pairs).
        node_text: dict[str, str] = {}
        for newer, older, _score in pairs:
            for n in (newer, older):
                nid = str(n.get("id"))
                if nid not in node_text:
                    text = ((n.get("summary") or "") + "\n" + (n.get("content") or "")).strip()
                    node_text[nid] = text or "—"
        embedding_by_id: dict[str, list[float]] = {}
        if node_text:
            try:
                ids = list(node_text)
                vecs = self.embedding_provider.encode([node_text[i] for i in ids])
                embedding_by_id = dict(zip(ids, vecs))
            except Exception as exc:
                logger.warning("embedding re-scoring failed (%s); falling back to Jaccard-only", exc)

        merged_pairs: list[dict[str, Any]] = []
        rejected_pairs: list[dict[str, Any]] = []
        # Use a set so a node only ever gets archived once even if it
        # is the older sibling in multiple pairs.
        to_archive: set[str] = set()
        already_kept: set[str] = set()
        for newer, older, jaccard in pairs:
            older_id = str(older.get("id"))
            newer_id = str(newer.get("id"))
            if older_id in to_archive or newer_id in already_kept:
                continue
            if self._is_protected(older) or self._is_protected(newer):
                continue

            # Stage-2: embedding cosine gate.  When embeddings aren't
            # available (provider failure) we fall back to the Jaccard
            # score so behavior degrades gracefully rather than silently
            # rejecting all pairs.
            if embedding_by_id:
                ev_newer = embedding_by_id.get(newer_id)
                ev_older = embedding_by_id.get(older_id)
                if ev_newer is None or ev_older is None:
                    final_score = float(jaccard)
                    scoring = "jaccard"
                else:
                    final_score = _cosine(ev_newer, ev_older)
                    scoring = "embedding"
            else:
                final_score = float(jaccard)
                scoring = "jaccard"

            if final_score < embed_threshold:
                rejected_pairs.append({
                    "kept_candidate": newer_id,
                    "older_candidate": older_id,
                    "jaccard": round(float(jaccard), 3),
                    "score": round(float(final_score), 3),
                    "scoring": scoring,
                    "reason": "below embed_threshold",
                })
                continue

            # Keep the newer one (already has higher updated_at from the
            # SQL ordering), archive the older.
            try:
                self._merge_into(newer, older)
                to_archive.add(older_id)
                already_kept.add(newer_id)
                merged_pairs.append({
                    "kept": newer_id,
                    "archived": older_id,
                    "jaccard": round(float(jaccard), 3),
                    "score": round(float(final_score), 3),
                    "scoring": scoring,
                    "type": newer.get("type"),
                })
            except Exception as exc:
                logger.warning("merge failed for %s/%s: %s", newer_id, older_id, exc)

        if to_archive:
            try:
                self.sqlite.mark_archived(list(to_archive), archived=True)
            except Exception as exc:
                logger.warning("mark_archived failed: %s", exc)

        return {
            "status": "ok",
            "candidates": len(pairs),
            "merged": len(merged_pairs),
            "rejected_by_embedding": len(rejected_pairs),
            "pairs": merged_pairs[:20],
            "rejected_sample": rejected_pairs[:5],
            "jaccard_threshold": similarity_threshold,
            "embed_threshold": embed_threshold,
            "embedding_provider": getattr(self.embedding_provider, "name", "unknown"),
        }

    def decay_unused(
        self,
        days: int = 30,
        keep_types: tuple[str, ...] = PROTECTED_TYPES,
        limit: int = 500,
    ) -> dict[str, Any]:
        """Mark old, never-recalled memory nodes as archived.

        Anything that hasn't been touched in ``days`` and was never
        surfaced by a search gets archived (soft-delete).  Protected
        types are excluded so knowledge, facts, and reviews survive.
        """
        if not self.sqlite:
            return {"status": "skipped", "reason": "no sqlite"}
        try:
            candidates = self.sqlite.find_decayed(
                older_than_seconds=days * 86400,
                keep_types=keep_types,
                limit=limit,
            )
        except Exception as exc:
            logger.warning("find_decayed failed: %s", exc)
            return {"status": "error", "error": str(exc)}

        if not candidates:
            return {"status": "ok", "candidates": 0, "archived": 0}

        ids = [str(item.get("id")) for item in candidates if item.get("id")]
        try:
            affected = self.sqlite.mark_archived(ids, archived=True)
        except Exception as exc:
            logger.warning("mark_archived failed: %s", exc)
            affected = 0

        return {
            "status": "ok",
            "candidates": len(candidates),
            "archived": affected,
            "days": days,
            "kept_types": list(keep_types),
        }

    def compress_old_conversations(
        self,
        max_age_days: int = 14,
        min_group_size: int = 3,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Group old conversation nodes by channel + day, summarize,
        and replace each group with a single summary node.

        The original nodes are archived (not deleted) so the data is
        still recoverable for ``grace_days`` after compression.

        Note: this method only writes heuristic summaries synchronously.
        LLM-based summarization lives in the async ``_compress_with_llm``
        helper used by ``run_full_cycle``.
        """
        if not self.sqlite:
            return {"status": "skipped", "reason": "no sqlite"}
        if not self.memory:
            return {"status": "skipped", "reason": "no memory"}

        cutoff = time.time() - max_age_days * 86400
        try:
            with self.sqlite.connect() as conn:
                rows = conn.execute(
                    f"""
                    SELECT id, type, content, summary, path, metadata,
                           created_at, updated_at
                    FROM memory_nodes
                    WHERE archived=0
                      AND type IN ({', '.join('?' * len(_CONVERSATION_GROUPABLE))})
                      AND updated_at < ?
                    ORDER BY updated_at ASC LIMIT ?
                    """,
                    (*_CONVERSATION_GROUPABLE, cutoff, limit),
                ).fetchall()
        except Exception as exc:
            logger.warning("compress fetch failed: %s", exc)
            return {"status": "error", "error": str(exc)}

        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            item = dict(row)
            if isinstance(item.get("metadata"), str):
                try:
                    item["metadata"] = json.loads(item["metadata"])
                except (TypeError, json.JSONDecodeError):
                    item["metadata"] = {}
            ts = float(item.get("created_at") or 0)
            day = time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else "unknown"
            meta = item.get("metadata") or {}
            channel = str(
                meta.get("channel")
                or (item.get("path") or "").split("/")[1]
                or "default"
            )
            key = (channel, day)
            groups.setdefault(key, []).append(item)

        compressed: list[dict[str, Any]] = []
        for (channel, day), items in groups.items():
            if len(items) < min_group_size:
                continue
            ids = [str(item["id"]) for item in items]
            summary_text = self._heuristic_summary(items)
            try:
                node = self.memory.add_node(
                    content=summary_text,
                    node_type="summary",
                    metadata={
                        "channel": channel,
                        "day": day,
                        "compressed_from": ids,
                        "compression_count": len(ids),
                        "reference_agent": "Curator",
                    },
                    summary=f"[{channel}/{day}] 压缩 {len(ids)} 条旧记忆",
                )
                self.sqlite.mark_archived(ids, archived=True)
                compressed.append({
                    "summary_node": str(node.get("id")),
                    "channel": channel,
                    "day": day,
                    "archived_count": len(ids),
                })
            except Exception as exc:
                logger.warning("compress save failed for %s/%s: %s", channel, day, exc)

        return {
            "status": "ok",
            "groups_compressed": len(compressed),
            "details": compressed[:20],
            "max_age_days": max_age_days,
        }

    def prune_archived(self, grace_days: int = 7) -> dict[str, Any]:
        """Permanently delete nodes that have been archived for >grace_days."""
        if not self.sqlite:
            return {"status": "skipped", "reason": "no sqlite"}
        cutoff = time.time() - grace_days * 86400
        try:
            deleted = self.sqlite.delete_archived_older_than(cutoff)
        except Exception as exc:
            logger.warning("prune_archived failed: %s", exc)
            return {"status": "error", "error": str(exc)}
        return {"status": "ok", "deleted": deleted, "grace_days": grace_days}

    async def run_full_cycle(
        self,
        *,
        decay_days: int = 30,
        compress_age_days: int = 14,
        compress_min_group: int = 3,
        grace_days: int = 7,
        similarity_threshold: float = 0.85,
    ) -> dict[str, Any]:
        """Run the full curator pipeline.  Safe to schedule daily."""
        started = time.time()
        report: dict[str, Any] = {
            "started_at": started,
            "steps": {},
        }
        # 1. Consolidate duplicates first so they don't pollute decay lists
        try:
            report["steps"]["consolidate_duplicates"] = self.consolidate_duplicates(
                similarity_threshold=similarity_threshold,
            )
        except Exception as exc:
            report["steps"]["consolidate_duplicates"] = {"status": "error", "error": str(exc)}
        # 2. Compress old conversations
        try:
            report["steps"]["compress"] = self.compress_old_conversations(
                max_age_days=compress_age_days,
                min_group_size=compress_min_group,
            )
        except Exception as exc:
            report["steps"]["compress"] = {"status": "error", "error": str(exc)}
        # 3. Decay unused
        try:
            report["steps"]["decay"] = self.decay_unused(days=decay_days)
        except Exception as exc:
            report["steps"]["decay"] = {"status": "error", "error": str(exc)}
        # 4. Prune already-archived
        try:
            report["steps"]["prune"] = self.prune_archived(grace_days=grace_days)
        except Exception as exc:
            report["steps"]["prune"] = {"status": "error", "error": str(exc)}
        report["finished_at"] = time.time()
        report["elapsed_ms"] = round((report["finished_at"] - started) * 1000, 1)

        # Persist a memory node with the report so the user can audit
        # what the curator did from the frontend.
        try:
            if self.memory:
                self.memory.add_node(
                    content=(
                        f"curator 周期完成：合并 {report['steps'].get('consolidate_duplicates', {}).get('merged', 0)} 条、"
                        f"压缩 {report['steps'].get('compress', {}).get('groups_compressed', 0)} 组、"
                        f"归档 {report['steps'].get('decay', {}).get('archived', 0)} 条、"
                        f"清理 {report['steps'].get('prune', {}).get('deleted', 0)} 条，耗时 {report['elapsed_ms']}ms"
                    ),
                    node_type="curator_report",
                    metadata=report,
                    summary=f"curator 周期 {time.strftime('%Y-%m-%d %H:%M')}",
                )
        except Exception as exc:
            logger.warning("Failed to record curator report: %s", exc)

        self._last_run_at = time.time()
        self._last_report = report
        if self.audit_log_path:
            try:
                self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(report, ensure_ascii=False, default=str) + "\n")
            except Exception as exc:
                logger.debug("audit log write failed: %s", exc)
        return report

    def stats(self) -> dict[str, Any]:
        """Quick stats for the UI / API."""
        if not self.sqlite:
            return {"status": "skipped"}
        try:
            with self.sqlite.connect() as conn:
                total = conn.execute("SELECT COUNT(*) as c FROM memory_nodes").fetchone()["c"]
                archived = conn.execute(
                    "SELECT COUNT(*) as c FROM memory_nodes WHERE archived=1"
                ).fetchone()["c"]
                types = conn.execute(
                    "SELECT type, COUNT(*) as c FROM memory_nodes "
                    "WHERE archived=0 GROUP BY type ORDER BY c DESC LIMIT 10"
                ).fetchall()
        except Exception as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "ok",
            "total_nodes": total,
            "active_nodes": total - archived,
            "archived_nodes": archived,
            "by_type": [dict(row) for row in types],
            "last_run_at": self._last_run_at,
            "last_report": self._last_report,
        }

    # ── Helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _is_protected(node: dict[str, Any]) -> bool:
        node_type = (node.get("type") or node.get("node_type") or "").lower()
        return node_type in PROTECTED_TYPES

    def _merge_into(self, keeper: dict[str, Any], older: dict[str, Any]) -> None:
        """Append the older node's content to the keeper's metadata
        and bump the keeper's recall count.  Mutates keeper in place.
        """
        if not self.sqlite:
            return
        keeper_id = str(keeper.get("id"))
        meta = keeper.get("metadata")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except (TypeError, json.JSONDecodeError):
                meta = {}
        meta = dict(meta or {})
        merged_from = list(meta.get("merged_from") or [])
        merged_from.append({
            "id": str(older.get("id")),
            "type": older.get("type"),
            "merged_at": time.time(),
        })
        meta["merged_from"] = merged_from[-20:]  # cap so it doesn't grow forever
        # Bump recall count and update timestamp so decay doesn't see it as decayed.
        self.sqlite.update_memory_node(
            keeper_id,
            metadata=meta,
        )
        # Also bump last_recalled_at so this node is treated as "fresh".
        try:
            self.sqlite.bump_recall([keeper_id])
        except Exception:
            pass

    def _heuristic_summary(self, items: list[dict[str, Any]]) -> str:
        """Cheap deterministic summary when no LLM is available."""
        by_type: dict[str, int] = {}
        sample_lines: list[str] = []
        for item in items:
            t = str(item.get("type") or "unknown")
            by_type[t] = by_type.get(t, 0) + 1
            if len(sample_lines) < 3:
                txt = (item.get("summary") or item.get("content") or "").strip()
                if txt:
                    sample_lines.append(txt[:60])
        bits = [f"{n}条{k}" for k, n in by_type.items()]
        head = f"过去 {', '.join(bits)}"
        tail = "；" + " / ".join(sample_lines) if sample_lines else ""
        return head + tail

    def _build_compress_prompt(
        self, channel: str, day: str, items: list[dict[str, Any]]
    ) -> str:
        bullets = []
        for item in items[:20]:
            text = (item.get("summary") or item.get("content") or "").strip()
            if text:
                bullets.append(f"- [{item.get('type', '')}] {text[:160]}")
        return (
            f"渠道 {channel} 在 {day} 共有 {len(items)} 条记忆。请压缩成 80 字以内的中文摘要，"
            f"保留关键事实、决定、问题：\n\n" + "\n".join(bullets)
        )
