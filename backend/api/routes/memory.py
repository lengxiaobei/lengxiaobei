"""Memory tree API.

参考来源：OpenHuman 的可编辑记忆树、语义检索、知识图谱和外部同步后的知识节点管理。
"""

from __future__ import annotations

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
    return {"items": _strip_heavy(rt.vector_store.search(q, limit=limit))}


@router.post("/search")
async def search_memory_post(payload: dict, rt=Depends(runtime)) -> dict:
    query = str(payload.get("q") or payload.get("query") or "")
    limit = int(payload.get("limit") or 10)
    return {"items": _strip_heavy(rt.vector_store.search(query, limit=limit))}


@router.post("/reindex")
async def reindex_memory(limit: int = 1000, rt=Depends(runtime)) -> dict:
    return rt.vector_store.reindex(limit=limit)


@router.patch("/{node_id}")
async def update_memory(node_id: str, payload: dict, rt=Depends(runtime)) -> dict:
    node = rt.memory.update_node(node_id, **payload)
    return {"status": "success" if node else "not_found", "node": node}


@router.delete("/{node_id}")
async def delete_memory(node_id: str, rt=Depends(runtime)) -> dict:
    return {"status": "success" if rt.memory.delete_node(node_id) else "not_found"}


@router.post("/graph/edge")
async def add_edge(payload: dict, rt=Depends(runtime)) -> dict:
    edge = rt.graph_store.add_edge(str(payload["source"]), str(payload.get("relation") or "related_to"), str(payload["target"]), **(payload.get("metadata") or {}))
    return {"status": "success", "edge": edge}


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
