"""Clarify API — surfaces agent-asked questions to the UI.

参考来源：Hermes 的 clarify pattern.  When the agent invokes the
`clarify` tool it appends a pending question to data/tools/
clarifications.json; the frontend polls `/api/clarify/pending` and
posts answers to `/api/clarify/respond` which writes back to the
same file.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.api.routes import runtime
from backend.tools.builtin import clarify as clarify_tool

router = APIRouter()


@router.get("/pending")
async def list_pending(session: str | None = None, rt=Depends(runtime)) -> dict:
    items = clarify_tool.list_pending(rt.project_root, session=session)
    return {"items": items, "count": len(items)}


@router.post("/respond")
async def respond(payload: dict, rt=Depends(runtime)) -> dict:
    clarify_id = str(payload.get("id") or "").strip()
    answer = payload.get("answer")
    if not clarify_id:
        raise HTTPException(status_code=422, detail="id is required")
    if answer is None or str(answer).strip() == "":
        raise HTTPException(status_code=422, detail="answer is required")
    result = clarify_tool.respond(rt.project_root, clarify_id, str(answer))
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result
