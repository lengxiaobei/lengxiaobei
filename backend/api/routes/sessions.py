"""Conversation session management API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Optional

from backend.api.routes import runtime

router = APIRouter()


class CreateSessionRequest(BaseModel):
    name: str = ""
    agent_id: str = "main"
    max_context_tokens: Optional[int] = None


class AddMessageRequest(BaseModel):
    role: str
    content: str
    token_count: int = 0


# Hard cap so a runaway frontend can't blow up the session list with
# an 8 MB name.  80 chars fits a couple of Chinese sentences and is
# well under any reasonable display width.
_RENAME_NAME_MAX = 80


class RenameSessionRequest(BaseModel):
    name: str = Field(..., max_length=_RENAME_NAME_MAX)


@router.post("")
async def create_session(payload: CreateSessionRequest, rt=Depends(runtime)) -> dict:
    """Create a new conversation session."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    session = sm.create_session(
        name=payload.name,
        agent_id=payload.agent_id,
        max_context=payload.max_context_tokens,
    )
    return {
        "id": session.id,
        "name": session.name,
        "agent_id": session.agent_id,
        "max_context_tokens": session.max_context_tokens,
    }


@router.get("")
async def list_sessions(
    agent_id: Optional[str] = None,
    include_archived: bool = False,
    rt=Depends(runtime),
) -> dict:
    """List all sessions."""
    sm = rt.session_manager
    if not sm:
        return {"sessions": []}
    return {
        "sessions": sm.list_sessions(
            agent_id=agent_id,
            include_archived=include_archived,
        )
    }


@router.get("/{session_id}")
async def get_session(session_id: str, rt=Depends(runtime)) -> dict:
    """Get session details."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    session = sm.get_session(session_id)
    if not session:
        return {"error": "session not found"}
    return {
        "id": session.id,
        "name": session.name,
        "agent_id": session.agent_id,
        "message_count": session.message_count,
        "context_tokens": session.context_tokens,
        "max_context_tokens": session.max_context_tokens,
        "compaction_count": session.compaction_count,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
    }


@router.delete("/{session_id}")
async def delete_session(session_id: str, rt=Depends(runtime)) -> dict:
    """Delete a session."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    ok = sm.delete_session(session_id)
    return {"ok": ok}


@router.post("/{session_id}/archive")
async def archive_session(session_id: str, rt=Depends(runtime)) -> dict:
    """Archive a session without deleting its messages."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    ok = sm.archive_session(session_id, archived=True)
    return {
        "ok": ok,
        "active_session": sm.get_stats().get("active_session") if ok else None,
    }


@router.post("/{session_id}/restore")
async def restore_session(session_id: str, rt=Depends(runtime)) -> dict:
    """Restore a previously archived session."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    ok = sm.archive_session(session_id, archived=False)
    return {"ok": ok}


@router.get("/{session_id}/history")
async def get_history(session_id: str, limit: int = 50, rt=Depends(runtime)) -> dict:
    """Get session message history."""
    sm = rt.session_manager
    if not sm:
        return {"messages": []}
    return {"messages": sm.get_history(session_id, limit=limit)}


@router.post("/{session_id}/messages")
async def add_message(session_id: str, payload: AddMessageRequest, rt=Depends(runtime)) -> dict:
    """Add a message to a session."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    msg = sm.add_message(
        session_id=session_id,
        role=payload.role,
        content=payload.content,
        token_count=payload.token_count,
    )
    if not msg:
        return {"error": "session not found"}
    return {"ok": True, "message_count": sm.get_session(session_id).message_count}


@router.post("/{session_id}/active")
async def set_active(session_id: str, rt=Depends(runtime)) -> dict:
    """Set a session as the active session."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    ok = sm.set_active(session_id)
    return {"ok": ok}


@router.patch("/{session_id}")
async def rename_session(session_id: str, payload: RenameSessionRequest, rt=Depends(runtime)) -> dict:
    """Rename a session — the new name is persisted to sqlite so it
    survives a backend restart.  Empty / whitespace-only names are
    rejected at the route layer (the SessionManager rename primitive
    is a pure setter and would happily store an empty string)."""
    sm = rt.session_manager
    if not sm:
        raise HTTPException(status_code=503, detail="session manager not available")
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="name cannot be empty")
    ok = sm.rename_session(session_id, name)
    if not ok:
        raise HTTPException(status_code=404, detail=f"session not found: {session_id}")
    return {"status": "renamed", "id": session_id, "name": name}


@router.get("/stats/overview")
async def session_stats(rt=Depends(runtime)) -> dict:
    """Get session manager statistics."""
    sm = rt.session_manager
    if not sm:
        return {"error": "session manager not available"}
    return sm.get_stats()
