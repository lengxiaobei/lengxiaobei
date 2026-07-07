"""Public turn-result helpers shared by CLI, HTTP, and future desktop shells."""

from __future__ import annotations

from typing import Any


EMPTY_ASSISTANT_REPLY = (
    "我这次没拿到可用回复。"
    "可以直接重试；如果还不行，就把目标缩成一个更小的动作。"
)

_PUBLIC_STRING_LIMIT = 240
_PUBLIC_LIST_LIMIT = 20
_LARGE_ARG_KEYS = {
    "content",
    "contents",
    "body",
    "html",
    "markdown",
    "text",
    "data",
    "payload",
}


def public_turn_result(
    result: dict[str, Any],
    *,
    default_text: str = EMPTY_ASSISTANT_REPLY,
) -> dict[str, Any]:
    """Return the stable adapter-facing subset of a Commander result.

    Adapters should not each invent their own response contract.  Ordinary chat
    should stay plain, while foreground work can still expose structured task
    metadata when Commander intentionally made it public.
    """
    hide_task_surface = _is_inline_answer_result(result)
    return {
        "text": result.get("text") or default_text,
        "plan": result.get("plan"),
        "task_contract": None if hide_task_surface else result.get("task_contract"),
        "task_assessment": None if hide_task_surface else result.get("task_assessment"),
        "task_run": None if hide_task_surface else result.get("task_run"),
        "tool_calls": [] if hide_task_surface else public_tool_calls(result.get("tool_calls") or []),
        "iterations": result.get("iterations", 0),
        "elapsed_ms": result.get("elapsed_ms", 0),
        "run_id": result.get("run_id", ""),
    }


def _is_inline_answer_result(result: dict[str, Any]) -> bool:
    plan = result.get("plan")
    if not isinstance(plan, dict):
        return False
    if str(plan.get("intent") or "") == "fast_research":
        return True
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}
    capabilities = args.get("capabilities") if isinstance(args, dict) else None
    return isinstance(capabilities, list) and "weather_lookup" in capabilities


def public_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
    """Return tool calls without raw fetched pages, file bodies, or large payloads."""
    if not isinstance(tool_calls, list):
        return []
    public: list[dict[str, Any]] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        item: dict[str, Any] = {
            "name": str(call.get("name") or ""),
            "args": _compact_args(call.get("args")),
        }
        if "result" in call:
            item["result"] = _compact_tool_result(call.get("result"))
        public.append(item)
    return public


def _compact_args(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in args.items():
        key_text = str(key)
        if key_text.lower() in _LARGE_ARG_KEYS:
            out[key_text] = _preview(value)
        else:
            out[key_text] = _compact_public_value(value)
    return out


def _compact_tool_result(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        payload = result.get("result") if "result" in result else result
        compact: dict[str, Any] = {
            "ok": result.get("ok") if "ok" in result else not bool(result.get("error")),
            "preview": _preview(payload),
        }
        for key in ("tool", "error", "elapsed_ms", "returncode"):
            if key in result:
                compact[key] = _compact_public_value(result.get(key))
        return compact
    return {
        "ok": True,
        "preview": _preview(result),
    }


def _compact_public_value(value: Any) -> Any:
    if isinstance(value, str):
        return _truncate(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_compact_public_value(item) for item in value[:_PUBLIC_LIST_LIMIT]]
    if isinstance(value, dict):
        return {
            str(key): _compact_public_value(item)
            for key, item in list(value.items())[:_PUBLIC_LIST_LIMIT]
        }
    return _truncate(str(value))


def _preview(value: Any) -> str:
    if isinstance(value, str):
        return _truncate(" ".join(value.split()))
    if isinstance(value, dict):
        for key in ("preview", "summary", "message", "error", "path", "url"):
            item = value.get(key)
            if item:
                return _truncate(str(item))
    return _truncate(str(value))


def _truncate(value: str) -> str:
    text = str(value or "")
    if len(text) <= _PUBLIC_STRING_LIMIT:
        return text
    return text[: _PUBLIC_STRING_LIMIT - 1].rstrip() + "…"


def task_metadata_is_hidden(result: dict[str, Any]) -> bool:
    """True when no product task metadata is exposed for this turn."""
    return (
        result.get("task_contract") is None
        and result.get("task_assessment") is None
        and result.get("task_run") is None
    )
