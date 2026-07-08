"""User-facing response formatting helpers for Commander."""

from __future__ import annotations

import json
import re
from typing import Any

from backend.core.task_interpreter import infer_task_contract
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


def format_llm_failure_reply(reason: str, message: str) -> str:
    if reason == "auth":
        return (
            "智能服务没接上：当前密钥认证没通过。"
            "这轮不能算完成；卡点在 `.env` 里的 `LLM_API_KEY` 或模型配置权限。"
        )
    if reason == "billing":
        return (
            "智能服务没接上：账号额度不可用。"
            "这轮不能算完成；卡点在额度或可用服务配置。"
        )
    if reason == "model_not_found":
        return (
            "智能服务没接上：这个模型配置不存在或没有权限。"
            "这轮不能算完成；卡点在模型名、base URL 或这个 key 的模型权限。"
        )
    if reason == "rate_limit":
        return (
            "智能服务没接上：请求被限流。"
            "这轮不能算完成；卡点在限流窗口或备用服务配置。"
        )
    if reason == "server_error":
        return (
            "智能服务没接上：上游服务这轮返回了临时故障。"
            "原请求我已经接住，但这轮没有形成可用结果。"
        )
    if reason == "timeout":
        return (
            "智能服务没接上：这轮响应超时。"
            "原请求我已经接住，但这轮没有形成可用结果。"
        )
    if reason == "context_overflow":
        return (
            "智能服务没接上：上下文太长。"
            "这轮不能算完成；卡点在输入规模超过上游限制。"
        )
    if reason == "content_policy":
        return (
            "智能服务没接上：这轮内容被上游安全策略拦住了。"
            "我不会把它当成已经完成；卡点在请求表述和上游策略冲突。"
        )
    return (
        "智能服务没接上：这轮没有拿到可用结果。"
        "我不会把它当成已经完成；卡点在当前智能服务没有返回内容。"
    )


def fallback_reply_from_tool_observations(
    observations: list[dict[str, Any]],
    reason: str | None = None,
) -> str:
    """Produce a user-facing reply when the model only emitted tool calls."""
    if not observations:
        return ""
    if reason is None:
        reason = (
            "我已经拿到一些执行结果，先把能确认的部分直接给你："
        )
    lines = [reason, ""]
    for item in observations[-5:]:
        tool = item.get("tool", "unknown")
        result = unwrap_tool_payload(item.get("result"))
        if isinstance(result, dict):
            if result.get("error"):
                summary = f"失败：{result.get('error')}"
            elif "stdout" in result or "stderr" in result:
                stdout = str(result.get("stdout") or "").strip()
                stderr = str(result.get("stderr") or "").strip()
                output = stdout or stderr or "无输出"
                summary = output[:240]
            else:
                summary = json.dumps(result, ensure_ascii=False, default=str)[:240]
        else:
            summary = str(result)[:240]
        lines.append(f"- {observation_label(tool)}：{summary}")
    return "\n".join(lines)


def observation_label(tool: str) -> str:
    if tool.startswith("shell_"):
        return "命令输出"
    if tool.startswith("filesystem_") or tool in {"list_files", "code_search"}:
        return "文件结果"
    if tool.startswith("browser") or tool.startswith("web_"):
        return "网页结果"
    return "执行结果"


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
            f"我查到了关于「{query}」的几条相关结果，先按重点列出来："
            if query else
            "我查到了几条相关结果，先按重点列出来："
        )
        lines = [heading, ""]
        for index, item in enumerate(web_items[:5], 1):
            lines.append(f"{index}. {item['title']}")
            if item.get("snippet"):
                lines.append(f"   {item['snippet']}")
            if item.get("url"):
                lines.append(f"   链接：{item['url']}")
        lines.append("")
        lines.append("我先根据搜索结果整理出这些线索；要继续判断，我会打开最关键的页面核对细节。")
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
    last = _strip_direct_reply_guide(conversation[-1]["content"] if conversation else "")
    if "<tool_result" in last:
        return (
            "已经有执行结果，但我还没把它整理成可靠结论。"
            "先别按完成算；可以重试一次，或把目标缩成一个更小的问题继续。"
        )
    if last.strip():
        return (
            "我先把请求接住："
            f"{last.strip()[:100]}"
        )
    return EMPTY_ASSISTANT_REPLY


def _strip_direct_reply_guide(text: str) -> str:
    return re.split(r"\n+【回应方式】", text or "", maxsplit=1)[0].strip()


def summarize_capability_result(result: dict[str, Any]) -> str:
    summary = str(result.get("summary") or "处理完了。")
    actions = [str(item) for item in (result.get("next_actions") or []) if item]
    if not actions:
        return summary
    return summary + "\n\n建议下一步：\n" + "\n".join(f"- {item}" for item in actions[:4])


def summarize_tool_result(text: str, observation: dict[str, Any]) -> str:
    """Turn tool observations into chat-safe, human-readable replies."""
    if not observation.get("ok"):
        error = str(observation.get("error") or "工具没有返回更多错误信息")
        return f"这步没执行成功。\n- 目标：{text}\n- 原因：{error}"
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
        return f"这步完成了：{text}\n\n结果：{result}"
    if isinstance(result, dict) and result:
        lines = [
            f"- {key}：{value}"
            for key, value in list(result.items())[:6]
            if not isinstance(value, list) or len(value) < 10
        ]
        if lines:
            return f"执行完成：\n" + "\n".join(lines)
    return f"这步完成了：{text}"


def sanitize_assistant_reply(reply: str, user_text: str) -> str:
    """Prevent raw internal scaffolding from leaking into the chat UI."""
    if not reply:
        return reply
    stripped = re.sub(r"<tool_call>.*?</tool_call>", "", reply, flags=re.DOTALL | re.IGNORECASE)
    stripped = re.sub(r"<function=[^>]+>.*?</function>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
    stripped = re.sub(r"<parameter=[^>]+>.*?</parameter>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
    stripped = strip_scaffold_sections(stripped)
    stripped = strip_ungrounded_local_state_claims(stripped, user_text)
    if stripped.strip() == reply.strip():
        return reply
    cleaned = stripped.strip()
    if cleaned:
        return cleaned
    return "我刚才生成了内部工具调用格式，但这个聊天界面不能直接执行那种标记。请直接说明要执行的动作，我会走可用的系统工具。"


_SCAFFOLD_HEADING_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\*\*)?\s*"
    r"(理解|计划|证据|原文|资料|已处理|执行记录|处理记录|任务闭环)"
    r"\s*(?:\*\*)?\s*[：:]\s*(.*)$"
)
_LOCAL_STATE_MARKERS_RE = re.compile(
    r"(?:未提交|当前分支|工作区|git\s*(?:status|diff)?|diff|commit|"
    r"TaskEvidencePanel|EvidencePanel|frontend/|backend/|\.tsx\b|\.py\b)",
    re.IGNORECASE,
)
_LOCAL_STATE_ACTION_RE = re.compile(
    r"(?:提交|改动|修改|删除|删|残留|分支|工作区|diff|commit|需要提交|应该提交)",
    re.IGNORECASE,
)
def strip_ungrounded_local_state_claims(text: str, user_text: str) -> str:
    """Remove local repo/file state claims from no-tool plain chat replies."""
    if not text.strip():
        return text
    try:
        contract = infer_task_contract(user_text)
    except Exception:
        return text
    if contract.requires_tools or contract.kind not in {"chat", "analysis"}:
        return text

    parts = re.split(r"(\n\s*\n)", text)
    kept: list[str] = []
    removed = False
    for part in parts:
        if not part.strip():
            kept.append(part)
            continue
        if _looks_like_ungrounded_local_state(part):
            removed = True
            continue
        kept.append(part)
    if not removed:
        return text
    cleaned = "".join(kept).strip()
    return cleaned or "这句我不该凭空判断本地状态；没有实际检查前，我只能谈回复方式本身。"


def _looks_like_ungrounded_local_state(text: str) -> bool:
    if not _LOCAL_STATE_MARKERS_RE.search(text or ""):
        return False
    return bool(_LOCAL_STATE_ACTION_RE.search(text or ""))


def strip_scaffold_sections(text: str) -> str:
    """Drop assistant scaffolding headings while preserving the actual answer."""
    lines = (text or "").splitlines()
    if not lines:
        return text
    kept: list[str] = []
    removed = False
    skipping_scaffold_body = False
    for line in lines:
        match = _SCAFFOLD_HEADING_RE.match(line)
        if not match and skipping_scaffold_body:
            if not line.strip():
                skipping_scaffold_body = False
                kept.append(line)
                continue
            if re.match(r"^\s*(?:[-*]\s+|\d+\.\s+|https?://|\[.+\]\()", line):
                removed = True
                continue
            skipping_scaffold_body = False
        if not match:
            kept.append(line)
            continue
        removed = True
        tail = match.group(2).strip()
        label = match.group(1)
        if label in {"证据", "原文", "资料", "执行记录", "处理记录", "任务闭环"}:
            skipping_scaffold_body = True
            continue
        if tail and label not in {"理解", "计划", "已处理"}:
            kept.append(tail)
    if not removed:
        return text
    cleaned = "\n".join(kept).strip()
    return cleaned or text
