"""Deterministic direct-turn execution helpers.

These intents are already decided before the LLM loop.  Keeping their tool
execution in a small module makes ``Commander.handle_message`` read like an
orchestrator instead of a growing list of one-off branches.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]


@dataclass
class DirectTurnResult:
    reply: str
    observation: Any
    tool_calls: list[dict[str, Any]]
    iterations: int = 0
    run_id: str = ""


DirectTurnExecutor = Callable[[Any, str, ToolExecutor], Awaitable[DirectTurnResult]]


async def run_direct_turn(
    *,
    plan: Any,
    user_text: str,
    execute_tool: ToolExecutor,
) -> DirectTurnResult:
    """Execute a direct deterministic turn and return commander-shaped data."""
    executor = _DIRECT_TURN_EXECUTORS.get(plan.intent)
    if executor is None:
        raise ValueError(f"unsupported direct turn intent: {plan.intent}")
    return await executor(plan, user_text, execute_tool)


def direct_turn_intents() -> frozenset[str]:
    """Return deterministic direct-turn intents handled before the LLM loop."""

    return DIRECT_TURN_INTENTS


async def _local_doc_lookup_turn(
    plan: Any,
    user_text: str,
    execute_tool: ToolExecutor,
) -> DirectTurnResult:
    doc_label = plan.reason or "本地文档"
    doc_path = str(plan.args.get("path") or "")
    observation = await execute_tool(plan.tool, plan.args)
    observation = normalize_file_read_observation(observation, path=doc_path)
    reply = format_local_doc_reply(user_text, doc_label, doc_path, observation)
    return _result(reply, plan.tool, plan.args, observation)


async def _local_file_read_turn(
    plan: Any,
    user_text: str,
    execute_tool: ToolExecutor,
) -> DirectTurnResult:
    tool_args = dict(plan.args)
    doc_label = str(
        tool_args.pop("label", "")
        or Path(str(tool_args.get("path") or "")).name
        or "本地文件"
    )
    doc_path = str(tool_args.get("path") or "")
    observation = await execute_tool(plan.tool, tool_args)
    observation = normalize_file_read_observation(observation, path=doc_path)
    reply = format_local_doc_reply(user_text, doc_label, doc_path, observation)
    return _result(reply, plan.tool, tool_args, observation)


async def _direct_shell_turn(
    plan: Any,
    user_text: str,
    execute_tool: ToolExecutor,
) -> DirectTurnResult:
    del user_text
    observation = await execute_tool(plan.tool, plan.args)
    reply = format_direct_shell_reply(str(plan.args.get("command") or ""), observation)
    return _result(reply, plan.tool, plan.args, observation)


async def _browser_action_turn(
    plan: Any,
    user_text: str,
    execute_tool: ToolExecutor,
) -> DirectTurnResult:
    del user_text
    observation = await execute_tool(plan.tool, plan.args)
    reply = format_browser_action_reply(plan.tool or "", plan.args, observation)
    return _result(reply, plan.tool, plan.args, observation)


async def _system_status_turn(
    plan: Any,
    user_text: str,
    execute_tool: ToolExecutor,
) -> DirectTurnResult:
    observation = await execute_tool(plan.tool, plan.args)
    reply = format_system_status_reply(user_text, observation)
    return _result(reply, plan.tool, plan.args, observation)


_DIRECT_TURN_EXECUTORS: dict[str, DirectTurnExecutor] = {
    "local_doc_lookup": _local_doc_lookup_turn,
    "local_file_read": _local_file_read_turn,
    "direct_shell": _direct_shell_turn,
    "browser_action": _browser_action_turn,
    "system_status": _system_status_turn,
}

DIRECT_TURN_INTENTS = frozenset(_DIRECT_TURN_EXECUTORS)


def _result(reply: str, tool: str, args: dict[str, Any], observation: Any) -> DirectTurnResult:
    return DirectTurnResult(
        reply=reply,
        observation=observation,
        tool_calls=[{"name": tool, "args": args, "result": observation}],
    )


def normalize_file_read_observation(observation: Any, *, path: str) -> Any:
    if _file_read_observation_has_top_level_error(observation):
        error = clean_file_read_error(str(observation.get("error") or "文件不存在或不可读"))
        return {
            "ok": False,
            "result": {
                "ok": False,
                "path": path,
                "error": error,
            },
        }
    if not _file_read_observation_is_empty(observation):
        return observation
    return {
        "ok": False,
        "result": {
            "ok": False,
            "path": path,
            "error": "文件不存在或不可读",
        },
    }


def clean_file_read_error(error: str) -> str:
    lowered = (error or "").lower()
    if "no such file or directory" in lowered or "file not found" in lowered:
        return "文件不存在或不可读"
    return error.strip() or "文件不存在或不可读"


def _file_read_observation_has_top_level_error(observation: Any) -> bool:
    return (
        isinstance(observation, dict)
        and observation.get("ok") is False
        and bool(observation.get("error"))
        and observation.get("result") is None
    )


def _file_read_observation_is_empty(observation: Any) -> bool:
    if observation is None:
        return True
    if not isinstance(observation, dict):
        return False
    if observation.get("error") or observation.get("ok") is False:
        return False
    if "content" in observation:
        return False
    return "result" in observation and observation.get("result") is None


def format_system_status_reply(user_text: str, observation: Any) -> str:
    payload = _tool_payload(observation)
    if not isinstance(payload, dict):
        return "本地状态没读成功：状态工具返回格式异常。"

    model = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    tools = payload.get("tools") if isinstance(payload.get("tools"), list) else []
    model_names = [str(item) for item in (model.get("models") or []) if str(item).strip()]
    primary_model = model_names[0] if model_names else "未配置"
    checked = bool(model.get("checked"))
    usable = bool(model.get("usable"))
    healthy = bool(model.get("healthy"))
    asks_model = "模型" in user_text or "model" in user_text.lower() or "llm" in user_text.lower()

    if asks_model:
        if checked and usable:
            model_line = f"模型服务可用，当前主模型是 {primary_model}。"
        elif checked and not usable:
            model_line = f"模型服务刚才没有通过健康检查，当前主模型是 {primary_model}。"
        elif healthy or usable:
            model_line = f"模型服务最近有成功记录，当前主模型是 {primary_model}。"
        else:
            model_line = f"模型服务还没有完成健康检查，当前主模型是 {primary_model}。"
        return (
            f"{model_line}\n"
            f"本地执行层可用，已加载 {len(tools)} 项本地能力；这轮没有查外网。"
        )

    status = "正常" if tools else "未确认"
    return (
        f"本地工作台状态：{status}。\n"
        f"已加载 {len(tools)} 项本地能力；当前主模型是 {primary_model}。"
    )


def _tool_payload(observation: Any) -> Any:
    if not isinstance(observation, dict):
        return observation
    result = observation.get("result")
    if isinstance(result, dict) and "result" in result and "ok" in result:
        return result.get("result")
    return result if result is not None else observation


def format_local_doc_reply(
    user_text: str,
    label: str,
    path: str,
    observation: dict[str, Any],
) -> str:
    """Render a local document/file read observation for the chat UI.

    The filesystem_read tool has a few historical result shapes.  This helper
    keeps that compatibility near the direct-turn reader instead of leaking it
    into Commander.
    """
    _ = user_text
    if not isinstance(observation, dict):
        return (
            f"读「{label}」没成功。\n"
            f"- 路径：{path}\n"
            f"- 原因：文件工具返回格式异常（{type(observation).__name__}）"
        )

    payload: Any = observation.get("result", observation)

    if isinstance(payload, str):
        if not payload:
            return f"「{label}」({path}) 是空文件。"
        if should_summarize_local_doc(user_text):
            return render_local_doc_summary(label, path, payload)
        return render_local_doc_body(label, path, payload)

    if isinstance(payload, dict):
        if payload.get("error"):
            return (
                f"读「{label}」没成功。\n"
                f"- 路径：{path}\n"
                f"- 原因：{payload['error']}\n"
                "卡点：需要一个真实可读路径。"
            )
        content = payload.get("content", "")
        if not content:
            return f"「{label}」({path}) 是空文件。"
        if should_summarize_local_doc(user_text):
            return render_local_doc_summary(label, path, str(content))
        return render_local_doc_body(label, path, content)

    return (
        f"读「{label}」没成功。\n"
        f"- 路径：{path}\n"
        f"- 原因：文件工具返回了无法解析的内容类型（{type(payload).__name__}）"
    )


def render_local_doc_body(label: str, path: str, content: str) -> str:
    size = len(content)
    return (
        f"这是「{label}」的内容（{path}，约 {size} 字符；"
        "如果实际比显示的长,filesystem_read 工具默认截到 12000 字）:\n\n"
        f"---\n\n{content}\n\n---\n\n"
        "内容在上面。"
    )


def should_summarize_local_doc(user_text: str) -> bool:
    text = (user_text or "").lower()
    compact = re.sub(r"\s+", "", text)
    markers = (
        "告诉我", "总结", "摘要", "概括", "主要负责", "负责什么", "干什么",
        "做什么", "作用", "分析", "讲清楚", "讲讲", "说明",
        "summarize", "summary", "what does", "explain", "analyze",
    )
    return any(marker in compact or marker in text for marker in markers)


def render_local_doc_summary(label: str, path: str, content: str) -> str:
    text = content or ""
    size = len(text)
    structure = summarize_code_structure(text)
    if structure:
        lines = [
            f"我看了「{label}」（{path}，约 {size} 字符）。",
            "",
            f"主要负责：{structure}",
        ]
        return "\n".join(lines)

    excerpt = summarize_plain_text(text)
    if excerpt:
        return (
            f"我看了「{label}」（{path}，约 {size} 字符）。\n\n"
            f"主要内容：{excerpt}"
        )
    return f"我看了「{label}」（{path}），但内容太少，没法提炼出明确摘要。"


def summarize_code_structure(content: str) -> str:
    classes = re.findall(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)", content or "", flags=re.MULTILINE)
    functions = re.findall(
        r"^\s*(?:async\s+def|def)\s+([A-Za-z_][A-Za-z0-9_]*)",
        content or "",
        flags=re.MULTILINE,
    )
    public_functions = [name for name in functions if not name.startswith("_")]
    if "class Commander" in (content or "") and "handle_message" in (content or ""):
        return (
            "它是冷小北的对话总入口，负责接收用户消息、做意图路由，"
            "再把请求交给确定性任务执行或 LLM 工具循环，最后整理任务结果、写入记忆并返回给前端。"
        )
    parts: list[str] = []
    if classes:
        parts.append("核心类：" + "、".join(classes[:5]))
    if public_functions:
        parts.append("主要函数：" + "、".join(public_functions[:6]))
    if parts:
        return "这是一个代码文件，" + "；".join(parts) + "。"
    return ""


def summarize_plain_text(content: str) -> str:
    clean = clean_summary_text(content)
    if not clean:
        return ""
    headings = re.findall(r"^\s{0,3}#{1,3}\s+(.+)$", content or "", flags=re.MULTILINE)
    if headings:
        return "文档围绕这些部分展开：" + "、".join(heading.strip() for heading in headings[:6]) + "。"
    return truncate_summary(clean, 220)


def clean_summary_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def truncate_summary(value: str, limit: int) -> str:
    text = clean_summary_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def format_direct_shell_reply(command: str, observation: dict[str, Any]) -> str:
    """Render a direct shell observation for the chat UI."""
    if not isinstance(observation, dict):
        return f"命令已发起，但返回结果类型异常：{type(observation).__name__}。"

    if observation.get("ok") is False and observation.get("error"):
        return (
            "这条命令没发出去。\n"
            f"- 命令：`{command}`\n"
            f"- 原因：{observation['error']}"
        )

    payload: Any = observation.get("result", observation)
    if not isinstance(payload, dict):
        return (
            f"跑完了：`{command}`\n\n"
            f"结果：{payload}"
        )

    returncode = payload.get("returncode")
    stdout = str(payload.get("stdout") or "")
    stderr = str(payload.get("stderr") or "")
    output = (stdout or stderr).strip()

    if returncode in (0, None):
        python_version = extract_python_version(command, output)
        if python_version:
            return f"跑完了，你这边当前 Python 版本是：{python_version}。"
        if output:
            return (
                "跑完了，命令执行成功。\n\n"
                f"{render_shell_output_for_user(output)}"
            )
        return "跑完了，命令执行成功。这条命令没有输出内容。"

    parts = [
        "这条命令没跑成功。",
        f"我运行的是：`{command}`",
    ]
    if returncode is not None:
        parts.append(f"系统返回代码：{returncode}")
    if stderr.strip():
        parts.append("错误信息：\n```text\n" + truncate_shell_output(stderr) + "\n```")
    elif stdout.strip():
        parts.append("输出信息：\n```text\n" + truncate_shell_output(stdout) + "\n```")
    else:
        parts.append("系统没有返回更多错误信息。")
    return "\n\n".join(parts)


def format_browser_action_reply(
    tool: str,
    args: dict[str, Any],
    observation: dict[str, Any],
) -> str:
    """Render deterministic browser open/search actions."""
    label = "浏览器搜索" if tool == "browser_search" else "浏览器打开"
    target = str(args.get("query") or args.get("url") or "").strip()
    payload: Any = observation.get("result", observation) if isinstance(observation, dict) else observation
    ok = True
    if isinstance(observation, dict) and observation.get("ok") is False:
        ok = False
    if isinstance(payload, dict) and payload.get("ok") is False:
        ok = False

    if ok:
        url = ""
        if isinstance(payload, dict):
            url = str(payload.get("url") or "")
        if not url:
            url = str(args.get("url") or "")
        lines = [f"{label}已执行。"]
        if target:
            lines.append(f"- 目标：{target}")
        if url:
            lines.append(f"- 页面：{url}")
        lines.append("如果浏览器没有自动显示，可以直接打开上面的页面地址。")
        return "\n".join(lines)

    error = ""
    if isinstance(payload, dict):
        error = str(payload.get("error") or payload.get("status") or "")
    if not error and isinstance(observation, dict):
        error = str(observation.get("error") or "")
    return (
        f"{label}没执行成功。\n"
        f"- 目标：{target or '未识别'}\n"
        f"- 原因：{error or '浏览器工具没有返回更多信息'}"
    )


def extract_python_version(command: str, output: str) -> str:
    if not output:
        return ""
    if not re.search(r"\bpython3?\b", command) or "--version" not in command:
        return ""
    first_line = output.splitlines()[0].strip()
    return first_line if first_line.lower().startswith("python ") else ""


def render_shell_output_for_user(output: str) -> str:
    output = output.strip()
    if "\n" not in output and len(output) <= 180:
        return f"结果：{output}"
    return f"输出结果：\n```text\n{truncate_shell_output(output)}\n```"


def truncate_shell_output(text: str, limit: int = 6000) -> str:
    text = text.rstrip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n...（已截断，原始输出 {len(text)} 字符）"
