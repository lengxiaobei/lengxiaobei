"""Minimal deterministic intent patterns for system-control commands.

Natural-language turns should go to the model or the task router.  Static
intents are deliberately limited to operations where a canned reply prevents
the app from interrupting itself.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

IntentCheck = Callable[[str, str], bool]
IntentPattern = tuple[str, Optional[str], str, IntentCheck]


def is_gateway_restart_request(compact: str, norm: str) -> bool:
    gateway = "网关" in compact or "gateway" in norm
    restart = any(keyword in compact for keyword in ("重启", "重新启动", "restart", "reload"))
    return gateway and restart


STATIC_INTENT_TABLE: list[IntentPattern] = [
    ("gateway_restart", None, "用户要求重启 lengxiaobei 后端网关", is_gateway_restart_request),
]
