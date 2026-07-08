"""Shared Pydantic schemas for API boundaries."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ConversationInput(BaseModel):
    message: str = Field(min_length=1)
    channel: str = "web"
    # Client-supplied id for the user message we're about to store.
    # When present, the session manager stores this id as ``client_id``
    # metadata — the same id the frontend rendered for the optimistic
    # placeholder. Refreshed history can then preserve stable message ids.
    # When absent the backend generates one for non-chat callers.
    #
    # Format: free-form.  The chat frontend uses ``u-<uuid>``.  No
    # length / character validation here; the session manager stores
    # whatever it's handed. We only require it to be non-empty when supplied.
    client_id: str | None = None
    # Optional user-facing text for generated follow-up actions. The backend
    # still sends ``message`` to Commander; this value is only stored in chat
    # history metadata so the workbench can restore a concise user row.
    display_text: str | None = Field(default=None, max_length=500)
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
