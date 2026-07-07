"""Compatibility shim for the old ``backend.core.llm.ollama`` entrypoint.

The active implementation lives in ``backend.core.llm.router``.  Keep this
module small so older imports still work without carrying a second provider
stack.
"""

from __future__ import annotations


def local_fallback(prompt: str, reason: str | None = None) -> str:
    """Human-facing fallback used when the configured model is unavailable."""
    compact = "".join(prompt.split())
    if compact in {"你好", "您好", "hello", "hi"}:
        return "在。现在模型后端没接上，我不能假装已经思考过；你可以先让我检查本地项目、读文件或跑命令。"
    if reason:
        return (
            "这轮没拿到模型回复，所以我不能可靠地展开判断。"
            f"我收到的请求是：{prompt}"
        )
    return f"我收到：{prompt}"


async def chat(prompt: str, system: str | None = None, **kwargs) -> str:
    """Call the unified provider router through the legacy import path."""
    try:
        from backend.core.llm.router import chat as router_chat

        return await router_chat(prompt, system=system, **kwargs)
    except Exception as exc:  # noqa: BLE001 - legacy callers expect a text fallback
        return local_fallback(prompt, reason=str(exc))


async def close_client() -> None:
    """Close the shared router HTTP client, if it has been opened."""
    from backend.core.llm.router import get_router

    await get_router().close()
