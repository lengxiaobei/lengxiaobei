"""Shared Pydantic schemas for API boundaries."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ConversationInput(BaseModel):
    message: str = Field(min_length=1)
    channel: str = "web"
    # Optional message id from the same chat session to quote / reply
    # to.  When set, the route looks the message up from the session
    # manager (never trusts client-supplied text) and injects a
    # "引用上文" prefix into the user message so the agent sees the
    # context anchor.  Unknown id → 422.
    referenced_message_id: str | None = None
    # Client-supplied id for the user message we're about to store.
    # When present, the session manager uses this id verbatim as the
    # ``client_id`` metadata — the same id the frontend just rendered
    # for the optimistic placeholder — so a quote the user makes on
    # the freshly-sent message resolves immediately.  When absent the
    # backend generates one (legacy / non-chat callers).
    #
    # Format: free-form.  The chat frontend uses ``u-<uuid>``.  No
    # length / character validation here; the session manager stores
    # whatever it's handed and ``find_message_by_client_id`` matches
    # exactly.  We only require it to be non-empty when supplied.
    client_id: str | None = None
    # Explicit target chat session.  When omitted, legacy callers use the
    # backend's active session; the web UI always sends this to avoid mixing
    # turns into whichever session happens to be globally active.
    session_id: str | None = Field(default=None, max_length=200)


FailureSource = Literal[
    "user_cancel",
    "regenerate",
    "edit_resend",
    "bad_answer",
    "didnt_act",
    "tool_error",
    "no_tool_call",
    "stream_error",
]


class FailureFeedbackInput(BaseModel):
    source: FailureSource
    session_id: str | None = Field(default=None, max_length=200)
    message_id: str | None = Field(default=None, max_length=200)
    user_signal: str = Field(default="", max_length=200)
    user_text: str = Field(default="", max_length=20000)
    assistant_text: str = Field(default="", max_length=20000)


class MemoryNodeInput(BaseModel):
    content: str
    type: str = "knowledge"
    parent_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    summary: str | None = None
