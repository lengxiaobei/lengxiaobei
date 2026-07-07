"""Unit tests for the helpers in ``backend.api.routes.memory``."""

from __future__ import annotations

from backend.api.routes.memory import (
    _annotate_matches,
    _public_curator_report,
    _query_terms,
    _strip_heavy,
)


# ── _strip_heavy ──────────────────────────────────────────────


def test_strip_heavy_removes_embedding_arrays():
    node = {"id": "1", "content": "x", "embedding": [0.1] * 256}
    cleaned = _strip_heavy(node)
    assert "embedding" not in cleaned
    assert cleaned["content"] == "x"
    # Original untouched.
    assert "embedding" in node


def test_strip_heavy_handles_list_and_no_op():
    nodes = [
        {"id": "1", "vector": [0.0] * 3, "content": "a"},
        {"id": "2", "content": "b"},  # no heavy fields
    ]
    out = _strip_heavy(nodes)
    assert "vector" not in out[0]
    assert out[1] == {"id": "2", "content": "b"}


def test_strip_heavy_returns_non_dict_input_unchanged():
    assert _strip_heavy("plain") == "plain"
    assert _strip_heavy(42) == 42
    assert _strip_heavy(None) is None


# ── _query_terms ──────────────────────────────────────────────


def test_query_terms_dedupes_and_lowercases():
    terms = _query_terms("Hermes hermes HERMES weather")
    # Each unique stem appears once (the matcher does substring, so we
    # don't need both stems and bigrams for ASCII).
    assert terms.count("hermes") == 1
    assert "weather" in terms


def test_query_terms_emits_cjk_bigrams():
    terms = _query_terms("权限边界")
    # The original run is included, and at least one 2-char window.
    assert "权限边界" in terms
    assert any(len(t) == 2 and "权" in t for t in terms)


def test_query_terms_skips_single_chars():
    terms = _query_terms("a 我 hi")
    # Single-char tokens are intentionally dropped to avoid spammy matches.
    assert "a" not in terms
    assert "我" not in terms
    assert "hi" in terms


# ── _annotate_matches ─────────────────────────────────────────


def test_annotate_matches_records_overlap():
    items = [
        {"content": "Notes about Hermes design", "summary": "", "path": ""},
        {"content": "Calendar entry", "summary": "", "path": ""},
    ]
    out = _annotate_matches(items, "hermes")
    # Full stem must match — the helper also emits bigrams to support
    # CJK substring matching, so we just assert ``hermes`` is in.
    assert "hermes" in out[0]["match_terms"]
    assert out[1]["match_terms"] == []


def test_annotate_matches_no_query_is_no_op():
    items = [{"content": "x"}]
    assert _annotate_matches(items, "") is items
    assert _annotate_matches(items, "   ") is items


def test_annotate_matches_handles_cjk_substrings():
    items = [
        {"content": "讨论权限边界与审计", "summary": "", "path": ""},
        {"content": "无关条目", "summary": "", "path": ""},
    ]
    out = _annotate_matches(items, "权限")
    assert "权限" in out[0]["match_terms"]
    assert out[1]["match_terms"] == []


def test_public_curator_report_hides_runtime_metrics():
    report = {"status": "ok", "elapsed_ms": 12.3, "steps": {"prune": {"deleted": 1}}}
    public = _public_curator_report(report)

    assert "elapsed_ms" not in public
    assert report["elapsed_ms"] == 12.3
