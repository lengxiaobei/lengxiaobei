"""Per-request event sink for live streaming UIs.

Commander is a process-wide singleton; threading a "stream events into
this channel" parameter through every handle_message → agent loop →
tool dispatch call would be invasive.  Instead we expose a
``ContextVar`` so a request handler (currently the SSE endpoint) can
opt-in for the duration of one ``handle_message`` call, and any
commander helper that wants to surface a milestone can publish to it
without taking a new keyword argument.

Default: ``None`` — every helper that calls ``emit_stream_event``
is a no-op when no sink is bound, so non-streaming callers see zero
behaviour change.
"""

from __future__ import annotations

import contextvars
from typing import Any, Callable


# Sink takes (event_type, payload) and never returns a value.
EventSink = Callable[[str, dict[str, Any]], None]


_event_sink: contextvars.ContextVar[EventSink | None] = contextvars.ContextVar(
    "commander_event_sink",
    default=None,
)


def set_event_sink(sink: EventSink) -> contextvars.Token:
    """Bind a sink for the current async task.  Returns a token the
    caller must hand to ``reset_event_sink`` in a ``finally`` block."""
    return _event_sink.set(sink)


def reset_event_sink(token: contextvars.Token) -> None:
    _event_sink.reset(token)


def emit_stream_event(event_type: str, payload: dict[str, Any] | None = None) -> None:
    """Publish to the current task's sink, if any.  Swallow all failures
    so a broken sink never breaks the user-visible request."""
    sink = _event_sink.get()
    if sink is None:
        return
    try:
        sink(event_type, dict(payload or {}))
    except Exception:
        # Streaming is a UI affordance — never bubble a sink error up
        # into the commander loop.
        pass
