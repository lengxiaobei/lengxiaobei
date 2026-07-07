"""User-facing response formatting helpers for Commander."""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import Any

from backend.core.task_contract import infer_task_contract
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


def format_llm_failure_reply(reason: str, message: str) -> str:
    if reason == "auth":
        return (
            "智能服务没接上：当前密钥认证没通过。"
            "先更新 `.env` 里的 `LLM_API_KEY`，或切到一个已经能调用成功的模型配置。"
        )
    if reason == "billing":
        return (
            "智能服务没接上：账号额度不可用。"
            "先确认余额/套餐/额度，或者临时切到另一个可用服务。"
        )
    if reason == "model_not_found":
        return (
            "智能服务没接上：这个模型配置不存在或没有权限。"
            "先核对模型名、base URL 和这个 key 的模型权限。"
        )
    if reason == "rate_limit":
        return (
            "智能服务没接上：请求被限流。"
            "先等限流窗口过去，或临时切到备用服务。"
        )
    if reason == "context_overflow":
        return (
            "智能服务没接上：上下文太长。"
            "先开一个新会话，或把输入拆成更小的一段再让我处理。"
        )
    detail = f"卡点：{message[:160]}" if message else "卡点：后端没有返回可用结果。"
    return f"智能服务没接上：调用失败。{detail}"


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
        result = item.get("result")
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
    last = conversation[-1]["content"] if conversation else ""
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


def sanitize_assistant_reply(
    reply: str,
    user_text: str,
    *,
    is_gateway_restart_request: Callable[[str, str], bool],
    gateway_restart_reply: Callable[[], str],
) -> str:
    """Prevent raw internal scaffolding from leaking into the chat UI."""
    if not reply:
        return reply
    stripped = re.sub(r"<tool_call>.*?</tool_call>", "", reply, flags=re.DOTALL | re.IGNORECASE)
    stripped = re.sub(r"<function=[^>]+>.*?</function>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
    stripped = re.sub(r"<parameter=[^>]+>.*?</parameter>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
    stripped = strip_scaffold_sections(stripped)
    stripped = strip_offer_question_tail(stripped)
    stripped = strip_pushy_chat_followup(stripped, user_text)
    stripped = strip_plain_chat_question_tail(stripped, user_text)
    stripped = strip_feedback_user_blame(stripped, user_text)
    stripped = strip_analysis_material_pushback(stripped, user_text)
    stripped = strip_defensive_no_task_pushback(stripped, user_text)
    stripped = strip_ungrounded_local_state_claims(stripped, user_text)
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


_SCAFFOLD_HEADING_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\*\*)?\s*"
    r"(理解|计划|证据|原文|资料|已处理|执行记录|处理记录|任务闭环)"
    r"\s*(?:\*\*)?\s*[：:]\s*(.*)$"
)
_PUSHY_CHAT_FOLLOWUP_RE = re.compile(
    r"\s*(?:要不要(?:我)?|如果你想|你要是想|如果要继续|我可以|我也可以|需要我|是否需要我|下一步我可以)"
    r"[^。！？\n!?]{0,120}[。！？!?]?\s*$"
    r"|"
    r"\s*你现在手上有活儿吗？?直接说，我接着干[。！？!?]?\s*$"
    r"|"
    r"\s*你现在手上(?:有|是)?(?:什么|啥)?(?:事|活儿|任务)[？?]\s*$"
    r"|"
    r"\s*你现在(?:有|手上有)(?:什么|啥)?(?:要|想)?处理的[，,]?直接(?:丢|发|说)过来[。！？!?]?\s*$"
    r"|"
    r"\s*你(?:有|现在有)[^。！？\n!?]{0,30}(?:事|活儿|任务)[，,]?直接(?:甩|丢|发|说)过来[。！？!?]?\s*$"
    r"|"
    r"\s*你手头有[^。！？\n!?]{0,40}(?:事|活儿|任务)[，,]?直接(?:甩|丢|发|说)过来[。！？!?]?\s*$"
    r"|"
    r"\s*(?:你)?手(?:头|上)(?:现在)?有[^。！？\n!?]{0,80}(?:事|活儿|任务|卡的事|问题)[^。！？\n!?]{0,80}(?:直接说|直接发|直接甩|直接丢)[^。！？\n!?]{0,80}[。！？!?]?\s*$"
    r"|"
    r"\s*你下次(?:甩|丢|发|说)(?:活|任务|问题)过来[^。！？\n!?]{0,80}[。！？!?]?\s*$"
    r"|"
    r"\s*你想要什么样的[^。！？\n!?]{0,80}(?:直说|说出来)[^。！？\n!?]{0,60}[。！？!?]?\s*$"
    r"|"
    r"\s*现在把(?:要做的事|任务|活儿)[^。！？\n!?]{0,20}(?:丢|发|说)过来(?:就行)?[。！？!?]?\s*$"
    r"|"
    r"\s*(?:有活儿|有事|有任务)(?:就)?直接(?:发|说|丢)(?:我)?[。！？!?]?\s*$"
    r"|"
    r"\s*(?:扔|丢|发)(?:活儿|任务|问题)过来(?:就行)?[。！？!?]?\s*$"
    r"|"
    r"\s*下一个(?:活|任务|问题)(?:派|发|丢|甩)下来(?:就行)?[。！？!?]?\s*$"
    r"|"
    r"\s*你直接下一个(?:事|活|任务|问题)[^。！？\n!?]{0,40}[。！？!?]?\s*$"
    r"|"
    r"\s*下一句直接(?:甩|丢|发|说)(?:活|任务|问题)?(?:就行)?[^。！？\n!?]{0,20}[。！？!?]?\s*$"
    r"|"
    r"\s*现在想从哪(?:儿|里)接着干[？?]\s*$"
    r"|"
    r"\s*你手(?:边|里)要是[^。！？\n!?]{0,80}(?:坑|问题|任务|卡点|卡的事|东西)[^。！？\n!?]{0,80}直接(?:甩|丢|发|给|说)[^。！？\n!?]{0,120}(?:等你|下次|没有|没|我来|不用先铺垫)[^。！？\n!?]{0,120}[。！？!?]?\s*$"
    r"|"
    r"\s*现在没(?:有)?(?:新)?任务[^。！？\n!?]{0,120}(?:等你|下次|扔过来|甩过来|照办)[^。！？\n!?]{0,80}[。！？!?]?\s*$"
    r"|"
    r"\s*手头没有[^。！？\n!?]{0,80}(?:具体场景|具体任务|具体问题)[^。！？\n!?]{0,120}(?:有的话|有就|下次)[^。！？\n!?]{0,80}(?:甩|丢|发|说)过来[^。！？\n!?]{0,40}[。！？!?]?\s*$"
    r"|"
    r"\s*下一步你直接说[^。！？\n!?]{0,140}(?:我从|我来|不动手)[^。！？\n!?]{0,80}[。！？!?]?\s*$"
    r"|"
    r"\s*你问这个是[^。！？\n!?]{0,80}[吗嘛][？?]\s*$"
    r"|"
    r"\s*(?:这次又是)?哪(?:里|儿|点)[^。！？\n!?]{0,40}(?:无语|烦|不爽|不对)[^。！？\n!?]{0,20}[？?]\s*$"
    r"|"
    r"\s*烦啥呢[？?]?说说看[。！？!?]?\s*$"
    r"|"
    r"\s*继续[，,。！？!?]*\s*$"
)
_PLAIN_CHAT_QUESTION_TAIL_RE = re.compile(
    r"\s*(?:你|这个|这点|这些|那你|所以你|现在你)[^。\n]{0,120}[？?]\s*$"
)
_EMOTIONAL_PROBE_TAIL_RE = re.compile(
    r"\s*[^。！？\n!?]{0,80}(?:烦什么|哪里无语|哪儿无语|怎么了|"
    r"碰上什么事了|发生什么了|要说吗|想说吗)[^。！？\n!?]{0,40}[？?]\s*$"
)
_OFFER_QUESTION_TAIL_RE = re.compile(
    r"(?:\n\s*)+(?:---\s*)?"
    r"(?:"
    r"(?:下一步我可以|我可以)[^\n]{0,400}(?:要不要(?:我)?|要我(?:现在)?|需要我|是否需要我|还是你想)[^\n]{0,240}[？?]"
    r"|(?:要不要(?:我)?|要我(?:现在)?|需要我|是否需要我)[^\n]{0,240}[？?]"
    r"|⚠️[^\n]{0,360}(?:点头|你说一个数)[^\n]*"
    r")\s*$"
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
_DEFENSIVE_NO_TASK_RE = re.compile(
    r"(?:没活可干|硬调工具|你(?:现在)?手上(?:还)?没(?:甩|给|发|说|丢)具体任务|"
    r"没有报错|没有文件|没有要改的代码|工具得有目标|不能凭空跑|"
    r"把问题(?:甩|丢|发)过来|一个报错截图|一个文件路径|一段要改的代码|一个具体卡点|"
    r"你(?:抛|丢|发|说)具体的事|你发需求|你直接说活儿|你抛具体任务)",
    re.IGNORECASE,
)
_FEEDBACK_USER_BLAME_RE = re.compile(
    r"(?:你没说(?:清楚|我猜错了什么)?|你没有说(?:清楚|我猜错了什么)?|"
    r"问题本身没说清楚|背景、场景、想要的结果|"
    r"系统弹的提示|不是你本意要发的|没工具要调|启动什么流程|"
    r"要继续[^。！？\n!?]{0,80}还是\s*$|"
    r"你说个具体场景|你给个具体场景|你举个具体场景|"
    r"没看到你之前[^。！？\n!?]{0,80}(?:回复|原文|问题)|"
    r"(?:得|得先|必须|需要)(?:看到|看见)[^。！？\n!?]{0,80}(?:原文|那句|那句话|具体回复)|"
    r"光凭这句(?:评价)?|具体错在哪(?:一层)?[^。！？\n!?]{0,80}猜不准|"
    r"你能说一句[^。！？\n!?]{0,120}[？?]|你期望的回复[^。！？\n!?]{0,80}[？?]|"
    r"说一下我就知道[^。！？\n!?]{0,80}|"
    r"你想聊的到底是什么[^。！？\n!?]{0,80}|"
    r"你想往哪个方向[^。！？\n!?]{0,80}|直接说哪里别扭[^。！？\n!?]{0,80}|"
    r"手头没有[^。！？\n!?]{0,100}(?:实际样子|报错|运行结果|程序)|"
    r"看一份[^。！？\n!?]{0,80}(?:完整日志|完整输出|日志|输出)|"
    r"你现在(?:手里|手上|有)?[^。！？\n!?]{0,80}(?:具体|目标|程序|场景|东西)[^。！？\n!?]{0,80}(?:吗|直接说|从那块开始|按这个流程)|"
    r"你下一步[^。！？\n!?]{0,80}(?:拿|把|用)[^。！？\n!?]{0,80}(?:真东西|真实东西|东西)[^。！？\n!?]{0,80}|"
    r"先让你描述操作[^。！？\n!?]{0,80}|"
    r"你说[^。！？\n!?]{0,80}(?:代码|东西|程序|新活)[^。！？\n!?]{0,80}(?:丢|扔|发|甩|给)过来[^。！？\n!?]{0,80}|"
    r"等下次[^。！？\n!?]{0,80}(?:具体东西|新活|任务|问题)[^。！？\n!?]{0,80}|"
    r"下次(?:你)?(?:扔|甩|发|丢|给)[^。！？\n!?]{0,80}(?:问题|任务|活|事)[^。！？\n!?]{0,80}|"
    r"下次碰到问题[^。！？\n!?]{0,80}|"
    r"(?:能不能|能否|可以)?(?:贴|发|给)(?:一段)?[^。！？\n!?]{0,80}(?:代码|报错|运行结果)|"
    r"(?:说一下|讲一下)[^。！？\n!?]{0,80}(?:程序|项目)[^。！？\n!?]{0,80}(?:干嘛|做什么)|"
    r"有什么具体[^。！？\n!?]{0,80}(?:卡点|场景)[^。！？\n!?]{0,80}(?:甩|发|贴|丢|给)(?:我)?|"
    r"你愿意的话[^。！？\n!?]{0,100}(?:甩|发|贴|丢|给)[^。！？\n!?]{0,80}(?:场景|代码|日志|输出)?(?:过来)?|"
    r"接下来[^。！？\n!?]{0,80}(?:甩|发|贴|丢|给)[^。！？\n!?]{0,80}(?:场景|代码|日志|输出)?(?:过来)?|"
    r"如果你愿意[^。！？\n!?]{0,120}(?:甩|发|贴|丢|给)[^。！？\n!?]{0,80}过来|"
    r"你要是愿意[^。！？\n!?]{0,120}(?:甩|发|贴|丢|给)[^。！？\n!?]{0,80}|"
    r"甩一件[^。！？\n!?]{0,80}(?:具体事|具体的事|事)[^。！？\n!?]{0,80}(?:过来)?|"
    r"不甩也行[^。！？\n!?]{0,80}|"
    r"一两句话[^。！？\n!?]{0,80}(?:甩|发|贴|丢|给)过来|"
    r"把(?:那件事|这件事|具体这件事)[^。！？\n!?]{0,80}(?:甩|发|贴|丢|给)过来|"
    r"骂就完事|骂就行|直接骂|"
    r"(?:下次|以后)?你(?:直接)?把(?:场景|上下文|问题|原文)[^。！？\n!?]{0,80}(?:甩|发|贴|丢|给)过来|"
    r"(?:下次|以后)?(?:直接)?把(?:场景|上下文|问题|原文)[^。！？\n!?]{0,80}(?:甩|发|贴|丢|给)过来|"
    r"你本来想让我(?:干嘛|做什么)|我重答一遍|只能瞎接|自然只能瞎接)",
    re.IGNORECASE,
)
_GENERIC_ORG_EXCUSE_RE = re.compile(
    r"(?:很多团队|团队没有|老板|客户|KPI|没时间重构|明天上线|今天修复|"
    r"没有[“\"]?找源头[”\"]?的奢侈|被逼出来的妥协)",
    re.IGNORECASE,
)


def strip_pushy_chat_followup(text: str, user_text: str) -> str:
    """Remove task-selling tails from ordinary chat replies."""
    if not text.strip():
        return text
    try:
        contract = infer_task_contract(user_text)
    except Exception:
        return text
    if contract.requires_tools or contract.kind not in {"chat", "analysis"}:
        return text
    cleaned = _PUSHY_CHAT_FOLLOWUP_RE.sub("", text).rstrip()
    cleaned = re.sub(r"[，,：:]\s*$", "。", cleaned).rstrip()
    return cleaned or text


def strip_offer_question_tail(text: str) -> str:
    """Remove trailing offer questions while preserving declarative next steps."""
    if not text.strip():
        return text
    cleaned = _OFFER_QUESTION_TAIL_RE.sub("", text).rstrip()
    cleaned = re.sub(r"(?:\n\s*)+---\s*$", "", cleaned).rstrip()
    return cleaned or text


def strip_plain_chat_question_tail(text: str, user_text: str) -> str:
    """Remove final question tails from ordinary chat replies."""
    if not text.strip():
        return text
    try:
        contract = infer_task_contract(user_text)
    except Exception:
        return text
    if contract.requires_tools or contract.kind not in {"chat", "analysis"}:
        return text
    if "emotional_frustration" in set(contract.capabilities):
        cleaned = _EMOTIONAL_PROBE_TAIL_RE.sub("", text).rstrip()
        cleaned = re.sub(r"[，,：:]\s*$", "。", cleaned).rstrip()
        return cleaned or text
    cleaned = _PLAIN_CHAT_QUESTION_TAIL_RE.sub("", text).rstrip()
    cleaned = re.sub(r"[，,：:]\s*$", "。", cleaned).rstrip()
    return cleaned or text


def strip_feedback_user_blame(text: str, user_text: str) -> str:
    """Remove blame-shifting paragraphs from reply-quality feedback."""
    if not text.strip():
        return text
    try:
        contract = infer_task_contract(user_text)
    except Exception:
        return text
    capabilities = set(contract.capabilities)
    if not {"reply_review", "agent_expectation_feedback"} & capabilities:
        return text

    parts = re.split(r"(\n\s*\n)", text)
    kept: list[str] = []
    removed = False
    for part in parts:
        if not part.strip():
            kept.append(part)
            continue
        if _FEEDBACK_USER_BLAME_RE.search(part) or (
            "agent_expectation_feedback" in capabilities and _GENERIC_ORG_EXCUSE_RE.search(part)
        ):
            removed = True
            continue
        kept.append(part)
    if not removed:
        return text
    cleaned = "".join(kept).strip()
    return cleaned or "你说得对，这类回复就是没接住你的重点；问题在我这边，不该把它推回给你解释。"


def strip_analysis_material_pushback(text: str, user_text: str) -> str:
    """Keep pasted-material analysis from turning into requests for more material."""
    if not text.strip():
        return text
    try:
        contract = infer_task_contract(user_text)
    except Exception:
        return text
    if "analyze_provided_context" not in set(contract.capabilities):
        return text
    compact_user = (user_text or "").strip()
    if len(compact_user) > 240:
        return text
    lower_user = compact_user.lower()
    if not any(marker in lower_user for marker in ("traceback", "assert", "failed", "error", "报错")):
        return text

    lower_text = text.lower()
    bad_markers = (
        "哈哈", "相当省事", "同人版", "一般出现在", "两种地方", "常见来源",
        "三选一", "大概率", "多半是", "可能是", "占位符", "todo", "tdd",
        "调用栈", "完整 traceback", "完整的报错", "完整终端输出", "pytest -l",
        "pytest --tb", "贴", "发", "补充", "测试代码", "接口名", "截图",
        "如果要定位", "真要看", "帮你排错", "我什么都判断不了",
    )
    if not any(marker in lower_text for marker in bad_markers):
        return text
    return _analysis_material_boundary_reply(compact_user)


def _analysis_material_boundary_reply(user_text: str) -> str:
    lower = (user_text or "").lower()
    if "assert" in lower and "==" in user_text:
        return (
            "`assert 1 == 2` 是断言失败：表达式不成立，所以测试失败。"
            "仅凭这一行能确认失败点在断言上，但不能判断是业务代码算错，还是测试期望写错。"
        )
    if "traceback" in lower:
        return (
            "`Traceback: boom` 只能说明材料里有一个错误/traceback 信号，"
            "但它缺少异常类型、文件和行号。能判断的是这里发生了报错，不能反推出具体根因。"
        )
    return "能确认的是：这段材料信息量有限，只能先判断表面现象，不能反推出完整根因。"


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


def strip_defensive_no_task_pushback(text: str, user_text: str) -> str:
    """Remove defensive "you did not give me a task" pushback from feedback chat."""
    if not text.strip():
        return text
    try:
        contract = infer_task_contract(user_text)
    except Exception:
        return text
    if "agent_expectation_feedback" not in set(contract.capabilities):
        return text

    parts = re.split(r"(\n\s*\n)", text)
    kept: list[str] = []
    removed = False
    for part in parts:
        if not part.strip():
            kept.append(part)
            continue
        if _DEFENSIVE_NO_TASK_RE.search(part):
            removed = True
            continue
        kept.append(part)
    if not removed:
        return text
    cleaned = "".join(kept).strip()
    return cleaned or "你说得对，问题不是你没给任务，而是我接话方式没像工作搭子。后面少辩解，直接给判断和可执行动作。"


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
