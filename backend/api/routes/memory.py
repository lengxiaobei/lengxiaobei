"""Memory tree API.

参考来源：OpenHuman 的可编辑记忆树、语义检索、知识图谱和外部同步后的知识节点管理。
"""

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


@router.get("")
async def list_memory(limit: int = 100, rt=Depends(runtime)) -> dict:
    return {"items": _strip_heavy(rt.memory.list_recent(limit=limit))}


@router.post("")
async def add_memory(payload: MemoryNodeInput, rt=Depends(runtime)) -> dict:
    node = rt.memory.add_node(
        content=payload.content,
        node_type=payload.type,
        parent_id=payload.parent_id,
        metadata=payload.metadata or {"reference_agent": "OpenHuman"},
        summary=payload.summary,
    )
    rt.vector_store.index_node(node)
    return {"status": "success", "node": _strip_heavy(node)}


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


@router.post("/graph/edge")
async def add_edge(payload: dict, rt=Depends(runtime)) -> dict:
    """Persist a directed edge between two memory entities.

    Required body: ``{"source": "...", "target": "..."}``.  Optional:
    ``relation`` (defaults to ``related_to``) and ``metadata``.  Returns
    400 with a useful message on missing fields instead of a 500.
    """
    if not isinstance(payload, dict):
        return _bad("body must be a JSON object")
    source = payload.get("source") or payload.get("src")
    target = payload.get("target") or payload.get("dst")
    if not source or not target:
        return _bad("source and target are required")
    relation = str(payload.get("relation") or "related_to")
    metadata = payload.get("metadata") or {}
    if not isinstance(metadata, dict):
        return _bad("metadata must be an object")
    edge = rt.graph_store.add_edge(str(source), relation, str(target), **metadata)
    return {"status": "success", "edge": edge}


def _bad(message: str) -> dict:
    """Helper for shape-validation failures so the route returns a 200 with
    ``status='error'`` rather than a 500 traceback."""
    return {"status": "error", "error": message}


@router.get("/graph/{entity}")
async def neighbors(entity: str, limit: int = 100, rt=Depends(runtime)) -> dict:
    return {"items": rt.graph_store.neighbors(entity, limit=limit)}


@router.post("/sync/import")
async def import_sync(payload: dict, rt=Depends(runtime)) -> dict:
    service = str(payload.get("service") or "manual")
    items = [str(item) for item in payload.get("items") or ([payload.get("content")] if payload.get("content") else [])]
    rt.sync_manager.register_inline(service, items)
    return await rt.sync_manager.run_once(service)


@router.get("/sync/status")
async def sync_status(rt=Depends(runtime)) -> dict:
    return rt.sync_manager.status()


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
    return await curator.run_full_cycle(
        decay_days=decay_days,
        compress_age_days=compress_age_days,
        compress_min_group=compress_min_group,
        grace_days=grace_days,
        similarity_threshold=similarity_threshold,
    )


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
