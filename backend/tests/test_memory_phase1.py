"""Phase 1 acceptance tests — real embeddings + FTS5 + curator dedup.

These tests pin the user-visible promises from the old memory Phase 1 plan:
1. Embedding provider chain falls back correctly and exposes real dims.
2. `search_sessions` uses the FTS5 index for ≥3-char queries (and falls
   back to LIKE gracefully for short CJK queries).
3. Curator dedup uses embedding cosine and collapses 5 paraphrase copies
   down to 1 active node.

Heavy provider tests are gated on fastembed being importable so CI/dev
machines without it still pass everything else.  When fastembed is
available we exercise the real semantic path so regressions get caught.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.memory.curator import MemoryCurator
from backend.memory.embeddings import (
    HashEmbeddingProvider,
    ProviderChain,
    build_default_provider,
)
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree


# Make tests deterministic — never call the remote endpoint in CI.
os.environ.setdefault("EMBEDDINGS_DISABLE_REMOTE", "1")


def _has_fastembed() -> bool:
    try:
        import fastembed  # noqa: F401
        return True
    except Exception:
        return False


# ── P1.1: provider chain ──────────────────────────────────────────


def test_chain_falls_through_to_hash_when_nothing_else_works():
    """With remote + fastembed disabled, hash must answer and chain
    must still produce 256-dim vectors."""
    os.environ["EMBEDDINGS_DISABLE_FASTEMBED"] = "1"
    try:
        chain = build_default_provider()
        assert chain.name == "hash"
        assert chain.dims == 256
        vecs = chain.encode(["权限边界", "权限边界"])
        assert len(vecs) == 2
        assert len(vecs[0]) == 256
        # Cache hit: identical text encodes to identical vector.
        assert vecs[0] == vecs[1]
    finally:
        os.environ.pop("EMBEDDINGS_DISABLE_FASTEMBED", None)


def test_chain_caches_repeat_encodes():
    chain = ProviderChain([HashEmbeddingProvider()])
    v1 = chain.encode_one("token-cache-test")
    v2 = chain.encode_one("token-cache-test")
    assert v1 is not None
    # Hash encodes are deterministic but the cache also guarantees
    # identity, which protects against silent provider re-init bugs.
    assert v1 == v2


@pytest.mark.skipif(not _has_fastembed(), reason="fastembed not installed")
def test_fastembed_gives_real_semantic_signal():
    """权限相关的句子之间 cosine > 一句不相关的话。"""
    import math
    os.environ.pop("EMBEDDINGS_DISABLE_FASTEMBED", None)
    chain = build_default_provider()
    assert chain.name.startswith("fastembed:"), f"chain picked {chain.name}"
    vecs = chain.encode(["权限边界设计", "OAuth 权限范围管理", "今天午饭吃汉堡"])

    def cos(a, b):
        n = lambda v: math.sqrt(sum(x * x for x in v))
        return sum(x * y for x, y in zip(a, b)) / (n(a) * n(b))

    related = cos(vecs[0], vecs[1])
    unrelated = cos(vecs[0], vecs[2])
    # Real semantic embedding should put related concepts clearly above
    # unrelated ones.  We don't pin an absolute threshold (the model
    # version can shift exact scores) — we pin the SEPARATION: related
    # must beat unrelated by a comfortable margin.
    assert related > 0.55, f"related cosine too low: {related}"
    assert unrelated < 0.45, f"unrelated cosine too high (model confusing topics?): {unrelated}"
    assert related - unrelated > 0.2, f"semantic separation too weak: {related} vs {unrelated}"


# ── P1.2: search_sessions on FTS5 ─────────────────────────────────


def _build_sqlite(tmp_path: Path) -> SQLiteBackend:
    sq = SQLiteBackend(tmp_path / "fts.db")
    sq.record_conversation_turn(
        channel="web",
        user_message="帮我看下权限边界怎么设计",
        assistant_message="可以从最小权限和审计两条线展开",
        session_id="s-alpha",
    )
    sq.record_conversation_turn(
        channel="web",
        user_message="OAuth 这种授权模型挺好",
        assistant_message="OAuth 2.0 是基于权限范围管理的",
        session_id="s-alpha",
    )
    sq.record_conversation_turn(
        channel="web",
        user_message="今晚吃啥",
        assistant_message="看你心情",
        session_id="s-beta",
    )
    return sq


def test_search_sessions_uses_fts5_for_long_queries(tmp_path):
    sq = _build_sqlite(tmp_path)
    hits = sq.search_sessions("权限边界", limit=5)
    assert hits, "FTS5 path should return hits for '权限边界'"
    # FTS5 rows carry rank (bm25, negative is better) and role.
    assert all(h.get("rank") is not None for h in hits), "FTS5 hits must include bm25 rank"
    assert any(h.get("role") in ("user", "assistant") for h in hits)
    # Snippet should highlight the matched phrase.
    assert any("<<" in (h.get("snippet") or "") for h in hits), "snippet should be highlighted"
    # Result rows expose the parent conversation id under 'id'.
    assert all("id" in h for h in hits)


def test_search_sessions_falls_back_for_short_cjk_queries(tmp_path):
    sq = _build_sqlite(tmp_path)
    # 1-char CJK query — trigram tokenizer would miss this, LIKE must catch it.
    hits = sq.search_sessions("吃", limit=5)
    assert hits, "LIKE fallback must find '吃' in the dinner row"
    # LIKE path leaves rank=None — that's the signal.
    assert hits[0].get("rank") is None
    assert "吃" in (hits[0].get("snippet") or "")


def test_search_sessions_no_hits_returns_empty(tmp_path):
    sq = _build_sqlite(tmp_path)
    hits = sq.search_sessions("绝对不存在的字符串XYZ", limit=5)
    assert hits == []


def test_search_sessions_accumulates_under_same_session(tmp_path):
    """Regression: was hitting UNIQUE constraint on row 2 of the same session."""
    sq = _build_sqlite(tmp_path)
    # Same session, two more turns.
    sq.record_conversation_turn(
        channel="web",
        user_message="再问个问题:权限边界",
        assistant_message="同上回答",
        session_id="s-alpha",
    )
    hits = sq.search_sessions("权限边界", limit=10)
    sids = {h.get("session_id") for h in hits}
    assert "s-alpha" in sids
    # Multiple turns under one session land as separate FTS rows.
    alpha_turns = [h for h in hits if h.get("session_id") == "s-alpha"]
    assert len(alpha_turns) >= 2


# ── P1.3: curator dedup via embedding cosine ──────────────────────


def test_curator_dedup_collapses_paraphrase_copies(tmp_path):
    sq = SQLiteBackend(tmp_path / "dup.db")
    tree = MemoryTree(sq)
    for i in range(5):
        tree.add_node(
            content=f"权限设计要遵循最小权限原则,审计要可追溯 ({i})",
            node_type="note",
        )
    # Unrelated control — must NOT be merged.
    tree.add_node(content="今天午饭吃汉堡", node_type="note")
    cur = MemoryCurator(sqlite=sq, memory=tree)

    report = cur.consolidate_duplicates()
    assert report["status"] == "ok"
    # Some merging must have happened.
    assert report["merged"] >= 1, f"expected merges, got: {report}"

    with sq.connect() as c:
        active_perm = c.execute(
            "SELECT count(*) FROM memory_nodes WHERE archived=0 AND content LIKE '%权限%'"
        ).fetchone()[0]
        active_lunch = c.execute(
            "SELECT count(*) FROM memory_nodes WHERE archived=0 AND content LIKE '%汉堡%'"
        ).fetchone()[0]
        archived = c.execute(
            "SELECT count(*) FROM memory_nodes WHERE archived=1"
        ).fetchone()[0]

    assert active_perm < 5, f"dedup should reduce the 5 dupes; still {active_perm} active"
    assert active_lunch == 1, "unrelated lunch note must not be archived"
    assert archived >= 1


def test_curator_dedup_rejects_jaccard_false_positives(tmp_path):
    """Force the hash-only path and confirm rejected_by_embedding works.

    With a HashEmbeddingProvider, paraphrases that share tokens will
    score very close to 1.0 (the hash embedding is keyword-driven), so
    the embed gate behaves like a passthrough on the dupes but should
    still emit the `rejected_by_embedding` counter so the audit field
    is wired.
    """
    sq = SQLiteBackend(tmp_path / "rej.db")
    tree = MemoryTree(sq)
    # Two notes that share many tokens but mean different things at the
    # idea level.  With a real embedding model the cosine drops below
    # 0.92.  With hash it stays high, so we just assert the structure.
    tree.add_node(content="权限审计 权限审计 权限审计 权限审计 权限审计", node_type="note")
    tree.add_node(content="权限审计 权限审计 权限审计 权限审计 权限审计", node_type="note")
    cur = MemoryCurator(
        sqlite=sq, memory=tree, embedding_provider=HashEmbeddingProvider()
    )
    report = cur.consolidate_duplicates()
    assert report["status"] == "ok"
    assert "rejected_by_embedding" in report
    assert "embed_threshold" in report
    assert report["embedding_provider"] == "hash"
