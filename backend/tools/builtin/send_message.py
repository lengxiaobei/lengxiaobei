"""Send-message tool — record an in-app delivery for the web client.

The execution-kernel rebuild keeps the public tool name so cron jobs and
agent plans still have a delivery primitive, but the default product no
longer carries half-wired Telegram/WhatsApp/Slack adapters. External
channels should come back only as a complete product slice with auth,
tests, and UI.
"""

from __future__ import annotations

from typing import Any

_KNOWN = ("web", "none")


async def send_message(
    text: str,
    target: str = "web",
    chat_id: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Deliver a message to a channel.

    target:
        "web"  — record delivery as an in-app message.
        "none" — explicitly skip delivery.
    """
    text = (text or "").strip()
    if not text:
        return {"status": "error", "error": "text is required"}

    target = (target or "web").lower()
    if target not in _KNOWN:
        return {"status": "error", "error": f"unknown target: {target}", "valid": list(_KNOWN)}

    if target == "none":
        return {"status": "skipped", "channel": "none"}

    return {"status": "queued", "channel": "web", "text_preview": text[:80]}
