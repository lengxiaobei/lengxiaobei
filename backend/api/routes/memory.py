"""Memory tree, search, and local import API."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends

from backend.api.routes import runtime
from backend.api.schemas import MemoryNodeInput

router = APIRouter()


# Fields that bloat API responses without serving the UI.  256-float embedding
# arrays push each node from ~400 bytes to ~9 KB; the UI never reads them.
# We strip them at the route boundary so internal callers still see the raw
# shape from the vector / memory store.
_HIDDEN_NODE_FIELDS = ("embedding", "embeddings", "vector")

# Token splitter shared with the vector store / loader: latin runs +
# CJK runs.  Used to extract "why this node matched" terms so the UI
# can highlight them per result.
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[一-鿿]+")


def _strip_heavy(node: Any) -> Any:
    """Remove embedding arrays from a node dict (or list of dicts).

    Returns the input unchanged if it isn't a dict/list.  Mutates a shallow
    copy so the underlying memory representation isn't touched.
    """
    if isinstance(node, list):
        return [_strip_heavy(n) for n in node]
    if not isinstance(node, dict):
        return node
    if not any(k in node for k in _HIDDEN_NODE_FIELDS):
        return node
    cleaned = dict(node)
    for k in _HIDDEN_NODE_FIELDS:
        cleaned.pop(k, None)
    return cleaned


def _query_terms(query: str) -> list[str]:
    """Tokenize a search query into matchable terms.

    For CJK runs longer than a single character we also emit every
    2-char sliding window so a query like ``权限边界`` will surface
    individual phrase fragments (``权限``, ``限边``, ``边界``) that the
    UI can highlight inside a long result body.
    """
    out: list[str] = []
    seen: set[str] = set()
    for chunk in _TOKEN_RE.findall(query or ""):
        for piece in (chunk, *(chunk[i:i + 2] for i in range(len(chunk) - 1) if len(chunk) > 2)):
            low = piece.lower().strip()
            if not low or len(low) < 2 or low in seen:
                continue
            seen.add(low)
            out.append(low)
    return out


def _annotate_matches(items: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Add ``match_terms`` to each result so the UI can explain "why".

    ``match_terms`` is the subset of ``_query_terms(query)`` that
    actually appear (case-insensitive substring) in either ``content``,
    ``summary`` or ``path``.  Each hit also carries a single-best
    highlight snippet for compact rendering.
    """
    if not items or not query.strip():
        return items
    terms = _query_terms(query)
    if not terms:
        return items
    annotated: list[dict[str, Any]] = []
    for it in items:
        haystack = " ".join(
            str(it.get(k) or "") for k in ("content", "summary", "path")
        ).lower()
        matched = [t for t in terms if t in haystack]
        new = dict(it)
        new["match_terms"] = matched
        annotated.append(new)
    return annotated


def _public_curator_report(report: Any) -> Any:
    """Return a memory-curator report without internal runtime metrics."""

    if not isinstance(report, dict):
        return report
    public = dict(report)
    public.pop("elapsed_ms", None)
    return public


@router.get("")
async def list_memory(limit: int = 100, rt=Depends(runtime)) -> dict:
    return {"items": _strip_heavy(rt.memory.list_recent(limit=limit))}


@router.post("")
async def add_memory(payload: MemoryNodeInput, rt=Depends(runtime)) -> dict:
    node = rt.memory.add_node(
        content=payload.content,
        node_type=payload.type,
        parent_id=payload.parent_id,
        metadata=payload.metadata or {"source": "manual"},
        summary=payload.summary,
    )
    rt.vector_store.index_node(node)
    return {"status": "success", "node": _strip_heavy(node)}


@router.post("/import")
async def import_memory(payload: dict, rt=Depends(runtime)) -> dict:
    """Import pasted local text into the memory tree.

    This replaces the old SyncManager route for the only product-backed
    use case: pasting material in the Memory page. External sync
    connectors are not part of the default execution kernel.
    """
    if not isinstance(payload, dict):
        return {"status": "error", "error": "body must be a JSON object", "created": 0}
    service = str(payload.get("service") or "manual").strip() or "manual"
    raw_items = payload.get("items")
    if raw_items is None:
        raw_items = [payload.get("content")] if payload.get("content") else []
    if not isinstance(raw_items, list):
        raw_items = [raw_items]

    texts = [str(item).strip() for item in raw_items if str(item or "").strip()]
    if not texts:
        return {"status": "error", "error": "content or items is required", "created": 0}

    nodes = []
    for text in texts:
        node = rt.memory.add_node(
            content=text,
            node_type="knowledge",
            metadata={"source": "import", "service": service},
        )
        rt.vector_store.index_node(node)
        nodes.append(_strip_heavy(node))
    return {"status": "success", "ok": True, "created": len(nodes), "nodes": nodes}


@router.get("/tree")
async def memory_tree(
    root_id: str | None = None,
    limit: int = 500,
    offset: int = 0,
    rt=Depends(runtime),
) -> dict:
    items = rt.memory.tree(root_id=root_id, limit=limit, offset=offset)
    # Total count so the UI knows whether more nodes are hidden.
    # limit=0 means "give me everything" — used for the "load all" button.
    total = rt.memory.count() if root_id is None else len(items)
    return {"items": _strip_heavy(items), "total": total, "limit": limit, "offset": offset}


@router.get("/search")
async def search_memory(q: str = "", limit: int = 10, rt=Depends(runtime)) -> dict:
    raw = rt.vector_store.search(q, limit=limit)
    items = _annotate_matches(_strip_heavy(raw), q)
    return {"items": items, "query": q, "query_terms": _query_terms(q)}


@router.post("/search")
async def search_memory_post(payload: dict, rt=Depends(runtime)) -> dict:
    query = str(payload.get("q") or payload.get("query") or "")
    limit = int(payload.get("limit") or 10)
    raw = rt.vector_store.search(query, limit=limit)
    items = _annotate_matches(_strip_heavy(raw), query)
    return {"items": items, "query": query, "query_terms": _query_terms(query)}


@router.post("/reindex")
async def reindex_memory(limit: int = 1000, rt=Depends(runtime)) -> dict:
    return rt.vector_store.reindex(limit=limit)


@router.get("/{node_id}")
async def get_memory(node_id: str, rt=Depends(runtime)) -> dict:
    """Fetch a single memory node by id.  Returns 404 if missing.

    Previously only PATCH/DELETE were registered on ``/{node_id}``, so
    a plain GET returned 405 Method Not Allowed — confusing for clients
    who built the URL from a list payload.
    """
    node = rt.memory.get(node_id)
    if not node:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="memory node not found")
    return node


@router.patch("/{node_id}")
async def update_memory(node_id: str, payload: dict, rt=Depends(runtime)) -> dict:
    node = rt.memory.update_node(node_id, **payload)
    return {"status": "success" if node else "not_found", "node": node}


@router.delete("/{node_id}")
async def delete_memory(node_id: str, rt=Depends(runtime)) -> dict:
    return {"status": "success" if rt.memory.delete_node(node_id) else "not_found"}


# ── Curator (memory housekeeping) ───────────────────────────────

@router.get("/curator/stats")
async def curator_stats(rt=Depends(runtime)) -> dict:
    """Snapshot of memory health: total / archived / by-type / last run."""
    curator = getattr(rt, "memory_curator", None)
    if curator is None:
        return {"status": "unavailable", "reason": "curator not initialized"}
    return curator.stats()


@router.post("/curator/run")
async def curator_run(
    decay_days: int = 30,
    compress_age_days: int = 14,
    compress_min_group: int = 3,
    grace_days: int = 7,
    similarity_threshold: float = 0.85,
    rt=Depends(runtime),
) -> dict:
    """Manually trigger a full curator cycle.  The scheduler runs this
    daily so most of the time you don't need to call it by hand.
    """
    curator = getattr(rt, "memory_curator", None)
    if curator is None:
        return {"status": "unavailable", "reason": "curator not initialized"}
    report = await curator.run_full_cycle(
        decay_days=decay_days,
        compress_age_days=compress_age_days,
        compress_min_group=compress_min_group,
        grace_days=grace_days,
        similarity_threshold=similarity_threshold,
    )
    return _public_curator_report(report)


@router.post("/curator/consolidate")
async def curator_consolidate(
    similarity_threshold: float = 0.85,
    rt=Depends(runtime),
) -> dict:
    curator = getattr(rt, "memory_curator", None)
    if curator is None:
        return {"status": "unavailable"}
    return curator.consolidate_duplicates(similarity_threshold=similarity_threshold)


@router.post("/curator/decay")
async def curator_decay(days: int = 30, rt=Depends(runtime)) -> dict:
    curator = getattr(rt, "memory_curator", None)
    if curator is None:
        return {"status": "unavailable"}
    return curator.decay_unused(days=days)


@router.post("/curator/prune")
async def curator_prune(grace_days: int = 7, rt=Depends(runtime)) -> dict:
    curator = getattr(rt, "memory_curator", None)
    if curator is None:
        return {"status": "unavailable"}
    return curator.prune_archived(grace_days=grace_days)


@router.get("/curator/archived")
async def curator_archived_list(limit: int = 100, rt=Depends(runtime)) -> dict:
    """List currently-archived nodes so the user can audit / undo."""
    if not rt.sqlite:
        return {"items": []}
    return {"items": _strip_heavy(rt.sqlite.list_archived(limit=limit))}
