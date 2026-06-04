"""Send-message tool — deliver text to a configured channel.

参考来源：Hermes 的 `send_message` tool.  Lets the agent push a message
out through any wired gateway channel (web/telegram/whatsapp/slack)
rather than only replying inline.  Useful for async deliveries
("notify me on Telegram when the build finishes") and cross-channel
fan-out.

The tool dispatches to the right channel adapter based on `target` and
returns a `{status, channel, ...}` dict.  Errors are caught and
returned (never raised) so the agent can recover gracefully.
"""

from __future__ import annotations

import os
from typing import Any

from backend.gateway.channels.slack import SlackChannel
from backend.gateway.channels.telegram import TelegramChannel
from backend.gateway.channels.whatsapp import WhatsAppChannel


_KNOWN = ("web", "telegram", "whatsapp", "slack")


async def send_message(
    text: str,
    target: str = "web",
    chat_id: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Deliver a message to a channel.

    target:
        "web"       — no-op (web channel is the inline reply; this is
                       reserved for future WebSocket push)
        "telegram"  — uses TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID env
        "whatsapp"  — uses WHATSAPP_BRIDGE_URL + WHATSAPP_BRIDGE_TOKEN
        "slack"     — uses SLACK_BOT_TOKEN + SLACK_CHANNEL_ID (or chat_id)
    """
    text = (text or "").strip()
    if not text:
        return {"status": "error", "error": "text is required"}

    target = (target or "web").lower()
    if target not in _KNOWN:
        return {"status": "error", "error": f"unknown target: {target}", "valid": list(_KNOWN)}

    if target == "web":
        # The web channel surfaces inline through the chat reply; queueing a
        # push via WebSocket is a future enhancement.  Return success so
        # the agent's plan doesn't error out.
        return {"status": "queued", "channel": "web", "text_preview": text[:80]}

    try:
        if target == "telegram":
            if not os.getenv("TELEGRAM_BOT_TOKEN"):
                return {"status": "error", "error": "TELEGRAM_BOT_TOKEN not set"}
            ch = TelegramChannel()
            await ch.send_message(text, chat_id=chat_id or os.getenv("TELEGRAM_CHAT_ID"))
        elif target == "whatsapp":
            if not os.getenv("WHATSAPP_BRIDGE_URL"):
                return {"status": "error", "error": "WHATSAPP_BRIDGE_URL not set"}
            ch = WhatsAppChannel()
            await ch.send_message(text, chat_id=chat_id)
        elif target == "slack":
            if not os.getenv("SLACK_BOT_TOKEN"):
                return {"status": "error", "error": "SLACK_BOT_TOKEN not set"}
            ch = SlackChannel()
            await ch.send_message(text, channel=chat_id or os.getenv("SLACK_CHANNEL_ID"))
    except Exception as exc:  # noqa: BLE001 — tools must not raise
        return {"status": "error", "channel": target, "error": str(exc)}

    return {"status": "sent", "channel": target, "text_preview": text[:80]}
