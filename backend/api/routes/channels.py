"""Channel configuration and webhook API.

参考来源：OpenClaw 多渠道网关；Web、Telegram、WhatsApp、Slack 等渠道共享 Commander/Dispatcher。
"""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends

from backend.api.routes import runtime
from backend.gateway.channels.slack import SlackChannel
from backend.gateway.channels.telegram import TelegramChannel
from backend.gateway.channels.whatsapp import WhatsAppChannel

router = APIRouter()


@router.get("")
async def list_channels() -> dict:
    return {
        "items": [
            {"name": "web", "status": "enabled", "reference_agent": "OpenClaw"},
            {"name": "telegram", "status": "enabled" if os.getenv("TELEGRAM_BOT_TOKEN") else "needs_config", "reference_agent": "OpenClaw"},
            {"name": "whatsapp", "status": "enabled" if os.getenv("WHATSAPP_BRIDGE_URL") else "needs_config", "reference_agent": "OpenClaw"},
            {"name": "slack", "status": "enabled" if os.getenv("SLACK_BOT_TOKEN") else "needs_config", "reference_agent": "OpenClaw"},
        ]
    }


@router.post("/telegram/webhook")
async def telegram_webhook(payload: dict, rt=Depends(runtime)) -> dict:
    channel = TelegramChannel()
    event = channel.normalize_update(payload)
    if not event["text"]:
        return {"status": "ignored", "reason": "empty text"}
    result = await rt.commander.handle_message(event["text"], channel="telegram")
    return {"status": "processed", "result": result}


@router.post("/whatsapp/webhook")
async def whatsapp_webhook(payload: dict, rt=Depends(runtime)) -> dict:
    channel = WhatsAppChannel()
    event = channel.normalize_update(payload)
    if not event["text"]:
        return {"status": "ignored", "reason": "empty text"}
    result = await rt.commander.handle_message(event["text"], channel="whatsapp")
    return {"status": "processed", "result": result}


@router.post("/slack/webhook")
async def slack_webhook(payload: dict, rt=Depends(runtime)) -> dict:
    """Slack Events API entrypoint.

    Supports the URL-verification handshake (`challenge` echo) and routes
    incoming `message` events to the Commander.  Bot replies bounce
    through `SlackChannel.send_message` when the env is configured.
    """
    # URL verification handshake — Slack pings this once at app install.
    if payload.get("type") == "url_verification" and payload.get("challenge"):
        return {"challenge": payload["challenge"]}

    channel = SlackChannel()
    event = channel.normalize_update(payload)
    if not event.get("text"):
        return {"status": "ignored", "reason": "empty text"}
    # Ignore bot's own echoes — bot_id present on messages we sent.
    raw_event = payload.get("event") or {}
    if raw_event.get("bot_id") or raw_event.get("subtype") == "bot_message":
        return {"status": "ignored", "reason": "bot echo"}
    result = await rt.commander.handle_message(event["text"], channel="slack")
    return {"status": "processed", "result": result}
