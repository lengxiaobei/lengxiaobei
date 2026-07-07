"""Deterministic replies for system-control intents only."""

from __future__ import annotations

from backend.config import PROJECT_ROOT


DETERMINISTIC_INTENTS = frozenset({
    "gateway_restart",
})


def reply_for_intent(intent: str) -> str:
    if intent == "gateway_restart":
        return gateway_restart_reply()
    return ""


def gateway_restart_reply() -> str:
    return (
        "我不能从正在运行的 Web 网关进程里直接杀掉并重启自己，否则这次请求会被中断。"
        f"正确的本地项目路径是 {PROJECT_ROOT}；"
        "需要由外部终端执行 `./scripts/start_backend.sh` 重启后端网关。"
    )
