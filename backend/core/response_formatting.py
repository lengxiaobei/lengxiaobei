"""User-facing response formatting helpers for Commander."""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import Any

from backend.config import get_settings


def format_llm_failure_reply(reason: str, message: str) -> str:
    settings = get_settings()
    provider = settings.llm_provider
    model = settings.llm_model
    if reason == "auth":
        return (
            f"模型认证失败：当前配置 `{provider}/{model}` 的 API key 无效或已过期。"
            "请更新 `.env` 里的 `LLM_API_KEY`，或者切换到已经实测可用的模型配置。"
        )
    if reason == "billing":
        return (
            f"模型账户不可用：`{provider}/{model}` 可能余额不足、套餐过期或额度耗尽。"
            "请检查服务商后台后再重试。"
        )
    if reason == "model_not_found":
        return (
            f"模型不存在或无权限访问：当前配置是 `{provider}/{model}`。"
            "请确认模型名和 base URL 是否匹配。"
        )
    if reason == "rate_limit":
        return f"模型服务限流：`{provider}/{model}` 当前请求过多，请稍后重试。"
    if reason == "context_overflow":
        return "上下文太长，模型拒绝了这次请求。可以缩短输入或新建会话后再试。"
    detail = f"（{message[:160]}）" if message else ""
    return f"模型调用失败：`{provider}/{model}` 暂时不可用{detail}"


def fallback_reply_from_tool_observations(
    observations: list[dict[str, Any]],
    reason: str | None = None,
) -> str:
    """Produce a user-facing reply when the model only emitted tool calls."""
    if not observations:
        return ""
    if reason is None:
        reason = (
            "我调用了若干工具收集信息，但模型没有把结果综合成最终答案。"
            "以下是工具结果的简要摘要——你可以基于此继续追问，或换个更具体的问法。"
        )
    lines = [reason, ""]
    for item in observations[-5:]:
        tool = item.get("tool", "unknown")
        result = item.get("result")
        if isinstance(result, dict):
            if result.get("error"):
                summary = f"失败：{result.get('error')}"
            elif "stdout" in result or "stderr" in result:
                stdout = str(result.get("stdout") or "").strip()
                stderr = str(result.get("stderr") or "").strip()
                returncode = result.get("returncode")
                output = stdout or stderr or "无输出"
                summary = f"returncode={returncode}，{output[:240]}"
            else:
                summary = json.dumps(result, ensure_ascii=False, default=str)[:240]
        else:
            summary = str(result)[:240]
        lines.append(f"- {tool}: {summary}")
    return "\n".join(lines)


def final_reply_from_observations_or_diagnostic(
    observations: list[dict[str, Any]],
    diagnostic: str,
) -> str:
    """Prefer user-facing synthesis over internal loop diagnostics."""
    synthesized = synthesize_answer_from_tool_observations(observations)
    if synthesized:
        return synthesized
    fallback = fallback_reply_from_tool_observations(observations)
    return f"{diagnostic}\n{fallback}".strip() if fallback else diagnostic


def synthesize_answer_from_tool_observations(
    observations: list[dict[str, Any]],
) -> str:
    """Turn useful tool evidence into a readable answer without LLM help."""
    web_items = extract_web_search_items(observations)
    if web_items:
        query = first_web_query(observations)
        heading = (
            f"我查到了关于「{query}」的几条可用结果，先给你整理成这样："
            if query else
            "我查到了几条可用结果，先给你整理成这样："
        )
        lines = [heading, ""]
        for index, item in enumerate(web_items[:5], 1):
            lines.append(f"{index}. {item['title']}")
            if item.get("snippet"):
                lines.append(f"   {item['snippet']}")
            if item.get("url"):
                lines.append(f"   来源：{item['url']}")
        lines.append("")
        lines.append("这些是基于搜索结果的快照；如果要做正式判断，下一步应该点开关键来源继续核对。")
        return "\n".join(lines)
    return ""


def extract_web_search_items(observations: list[dict[str, Any]]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for obs in observations or []:
        if obs.get("tool") != "web_search":
            continue
        payload = unwrap_tool_payload(obs.get("result"))
        candidates: list[str] = []
        if isinstance(payload, dict):
            if isinstance(payload.get("results"), str):
                candidates.extend(payload["results"].splitlines())
            preview = payload.get("results_preview")
            if isinstance(preview, list):
                candidates.extend(str(item) for item in preview)
        elif isinstance(payload, str):
            candidates.extend(payload.splitlines())
        for raw in candidates:
            parsed = parse_web_result_line(raw)
            if not parsed:
                continue
            key = parsed.get("url") or parsed["title"]
            if key in seen:
                continue
            seen.add(key)
            items.append(parsed)
    return items


def unwrap_tool_payload(result: Any) -> Any:
    if isinstance(result, dict) and "result" in result and (
        "tool" in result or "elapsed_ms" in result or "ok" in result
    ):
        return result.get("result")
    return result


def parse_web_result_line(raw: str) -> dict[str, str] | None:
    text = re.sub(r"^\s*\d+\.\s*", "", (raw or "").strip())
    if not text:
        return None

    url = ""
    sep = text.rfind(" | ")
    if sep != -1:
        url = text[sep + 3:].strip()
        text = text[:sep].strip()
    else:
        match = re.search(r"https?://\S+", text)
        if match:
            url = match.group(0).rstrip(").,，。")
            text = text.replace(match.group(0), "").strip()

    title = text
    snippet = ""
    for delimiter in (" — ", " - ", "：", ": "):
        if delimiter in text:
            title, snippet = [part.strip() for part in text.split(delimiter, 1)]
            break

    title = title.strip(" -—|")
    snippet = snippet.strip(" -—|")
    if not title:
        return None
    return {"title": title[:160], "snippet": snippet[:260], "url": url}


def first_web_query(observations: list[dict[str, Any]]) -> str:
    for obs in observations or []:
        if obs.get("tool") == "web_search":
            args = obs.get("args") if isinstance(obs.get("args"), dict) else {}
            query = str(args.get("query") or "").strip()
            if query:
                return query[:120]
    return ""


def fallback_reply_from_conversation(conversation: list[dict[str, str]]) -> str:
    """Generate a basic reply when no LLM is available."""
    last = conversation[-1]["content"] if conversation else ""
    if "<tool_result" in last:
        return "工具已执行，但当前无 LLM 后端来解读结果。"
    return f"收到：{last[:100]}...（当前无 LLM 后端）"


def summarize_capability_result(result: dict[str, Any]) -> str:
    summary = str(result.get("summary") or "任务已处理。")
    actions = [str(item) for item in (result.get("next_actions") or []) if item]
    if not actions:
        return summary
    return summary + "\n\n建议下一步：\n" + "\n".join(f"- {item}" for item in actions[:4])


def summarize_tool_result(text: str, observation: dict[str, Any]) -> str:
    """Turn tool observations into chat-safe, human-readable replies."""
    if not observation.get("ok"):
        return f"执行失败：{observation.get('error', 'unknown error')}"
    if observation.get("tool") == "local_agent_list":
        agents = observation.get("result") or []
        if not agents:
            return (
                "我已经打开本地 agent 接入层，但还没在默认目录里发现 agent。"
                "可以通过 LOCAL_AGENT_ROOTS 或 data/local_agents.json 显式配置。"
            )
        lines = []
        for agent in agents[:12]:
            callable_label = "可直接调用" if agent.get("callable") else "已发现，待配置命令"
            markers = ", ".join(agent.get("markers") or [])
            lines.append(f"- {agent.get('name')} [{agent.get('id')}]：{callable_label}；{markers}")
        suffix = "" if len(agents) <= 12 else f"\n另有 {len(agents) - 12} 个未展开。"
        return "已接入本地 agent 发现层，当前发现：\n" + "\n".join(lines) + suffix
    if observation.get("tool") == "memory_search":
        results = observation.get("result") or []
        if not results:
            return "我查了长期记忆，没有找到相关内容。"
        lines = []
        for item in results[:5]:
            summary = item.get("summary") or item.get("content") or ""
            node_type = item.get("type") or item.get("node_type") or "memory"
            lines.append(f"- [{node_type}] {str(summary).strip()[:180]}")
        return "我查到这些相关记忆：\n" + "\n".join(lines)
    if observation.get("tool") == "system_status":
        result = observation.get("result") or {}
        tools = result.get("tools") or []
        tool_desc: dict[str, tuple[str, str]] = {
            "filesystem_read": ("文件操作", "读"),
            "filesystem_write": ("文件操作", "写"),
            "filesystem_append": ("文件操作", "追加"),
            "filesystem_edit": ("文件操作", "编辑"),
            "filesystem_delete": ("文件操作", "删除"),
            "list_files": ("文件操作", "列表"),
            "code_search": ("代码工具", "搜索"),
            "code_engineer": ("代码工具", "工程师（自动修改）"),
            "shell_readonly": ("终端命令", "只读执行"),
            "shell_exec": ("终端命令", "完整执行"),
            "browser": ("浏览器", "页面操作"),
            "browser_fetch_text": ("浏览器", "文本提取"),
            "browser_screenshot": ("浏览器", "截图"),
            "memory_search": ("记忆系统", "搜索"),
            "system_status": ("反思/状态", "系统状态"),
            "web_fetch": ("联网", "网页抓取"),
            "web_search": ("联网", "网页搜索"),
        }
        category_order = [
            "文件操作", "代码工具", "终端命令", "浏览器",
            "记忆系统", "反思/状态", "联网",
        ]
        grouped: dict[str, list[str]] = {}
        for tool_name in tools:
            desc = tool_desc.get(tool_name)
            if desc:
                cat, label = desc
                grouped.setdefault(cat, []).append(label)
        lines = [f"系统正常运行中。", f"- 项目目录：{result.get('project_root', '未知')}"]
        for cat in category_order:
            if cat in grouped:
                lines.append(f"- {cat}：{'、'.join(grouped[cat])}")
        return "\n".join(lines)
    result = observation.get("result")
    if isinstance(result, str) and result.strip():
        return f"已处理：{text}\n\n结果：{result}"
    if isinstance(result, dict) and result:
        lines = [
            f"- {key}：{value}"
            for key, value in list(result.items())[:6]
            if not isinstance(value, list) or len(value) < 10
        ]
        if lines:
            return f"执行完成：\n" + "\n".join(lines)
    return f"已处理：{text}"


def sanitize_assistant_reply(
    reply: str,
    user_text: str,
    *,
    is_gateway_restart_request: Callable[[str, str], bool],
    gateway_restart_reply: Callable[[], str],
) -> str:
    """Prevent raw tool-call markup from leaking into the chat UI."""
    if not reply:
        return reply
    stripped = re.sub(r"<tool_call>.*?</tool_call>", "", reply, flags=re.DOTALL | re.IGNORECASE)
    stripped = re.sub(r"<function=[^>]+>.*?</function>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
    stripped = re.sub(r"<parameter=[^>]+>.*?</parameter>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
    if stripped.strip() == reply.strip():
        return reply
    cleaned = stripped.strip()
    if cleaned:
        return cleaned
    norm = user_text.lower()
    compact = "".join(norm.split())
    if is_gateway_restart_request(compact, norm):
        return gateway_restart_reply()
    return "我刚才生成了内部工具调用格式，但这个聊天界面不能直接执行那种标记。请直接说明要执行的动作，我会走可用的系统工具。"
