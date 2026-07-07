"""Task contracts for the foreground agent loop.

The contract is a small, deterministic description of what kind of
work the user is asking for.  It is not a hard-coded task list; it is
the bridge between free-form chat and general capabilities such as web
research, local file work, code work, browser work, and verification.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class TaskContract:
    """The execution contract inferred from a user message."""

    objective: str
    kind: str = "chat"
    capabilities: list[str] = field(default_factory=list)
    requires_tools: bool = False
    artifact_expected: bool = False
    verification_required: bool = False
    browser_expected: bool = False
    acceptance_checks: list[str] = field(default_factory=list)
    preferred_tools: list[str] = field(default_factory=list)
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskEvidence:
    """Evidence collected from actual tool observations."""

    tools_used: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)
    commands_run: list[str] = field(default_factory=list)
    web_queries: list[str] = field(default_factory=list)
    browser_actions: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    verification: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskAssessment:
    """Outcome assessment based on evidence, not model self-report."""

    status: str
    productive: bool
    reason: str
    evidence: TaskEvidence

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = self.evidence.as_dict()
        return data


_ACTION_WORDS_CN = (
    "帮我", "看一下", "看下", "看看", "查一下", "搜一下", "找一下",
    "跑一下", "执行", "运行", "打开", "关闭", "写", "改", "修",
    "优化", "改进", "改造", "删除", "整理", "生成", "创建", "做一个",
    "做个", "安装", "配置", "测试", "验证", "提交", "打包", "保存", "放到桌面",
)
_ACTION_WORDS_EN_RE = re.compile(
    r"\b(?:help|check|look|inspect|search|find|run|execute|open|write|"
    r"fix|patch|edit|delete|create|build|generate|install|configure|"
    r"test|verify|commit|package|save)\b",
    re.IGNORECASE,
)
_CODE_TARGET_RE = re.compile(
    r"(\.(?:py|ts|tsx|js|jsx|css|html|md|json|yaml|yml|toml|sh)\b|"
    r"\b(?:bug|test|tests|pytest|npm|make|build|frontend|backend|api|"
    r"function|class|component|repo|project|ui|interface|chat|message)\b)",
    re.IGNORECASE,
)
_PASTED_DATA_MARKERS = (
    "traceback", "error:", "warning:", "exception", "```", "stack trace",
    "stdout", "stderr", "日志", "报错", "错误", "输出", "粘贴",
    "用户：", "助手：", "user:", "assistant:",
)
_RESEARCH_MARKERS = (
    "最新", "新闻", "资讯", "官网", "价格", "费用",
    "套餐", "支持什么", "能不能用", "国内能用", "注册", "政策",
    "latest", "news", "price", "pricing",
    "official", "release", "support",
)
_CURRENT_TIME_MARKERS = (
    "今天", "今日", "最近", "现在", "当前", "latest", "today", "recent", "current",
)
_EXTERNAL_FACT_MARKERS = (
    "新闻", "资讯", "速报", "热点", "消息", "价格", "费用", "套餐",
    "官网", "版本", "发布", "政策", "融资", "模型", "大模型",
    "news", "headlines", "price", "pricing", "release", "policy",
)
_WEATHER_MARKERS = (
    "天气", "气温", "下雨", "降雨", "温度", "weather", "temperature",
)
_ARTIFACT_MARKERS = (
    "生成", "创建", "新建", "做一个", "做个", "写一个", "写个", "产物",
    "放到桌面", "保存到", "保存成", "保存为", "写入", "写到", "导出", "输出为",
    "打包", "小游戏", "网页", "脚本", "app", "tool", "game", "page", "script",
    "artifact", "export", "package",
)
_BROWSER_MARKERS = (
    "打开浏览器", "浏览器", "网页里", "页面上", "点击", "搜索页",
    "browser", "chrome", "open the page", "click",
)
_MEMORY_SEARCH_MARKERS = (
    "搜索记忆", "查记忆", "查一下记忆", "记忆搜索",
    "memory search", "search memory",
)
_SYSTEM_STATUS_MARKERS = (
    "系统状态", "查一下系统状态", "看下系统状态",
    "system status",
)
_REFERENCE_AGENT_MARKERS = (
    "openclaw", "hermes", "openhuman",
)
_LOCAL_FILE_MARKERS = (
    "桌面", "文件", "目录", "文档", "本地", "路径", "下载", "保存",
    "desktop", "file", "folder", "directory", "local path",
)
_LOCAL_FILE_PATH_RE = re.compile(
    r"(?:~?/|[A-Za-z0-9_.-]+/)[^\s，。；;`'\"“”‘’]+"
    r"\.(?:py|ts|tsx|js|jsx|css|html|htm|md|markdown|txt|json|yaml|yml|toml|sh|csv|log)\b|"
    r"\b[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|css|html|htm|md|markdown|txt|json|yaml|yml|toml|sh|csv|log)\b",
    re.IGNORECASE,
)
_CODE_MUTATION_MARKERS_CN = (
    "修改", "改一下", "改造", "修复", "修一下", "重构", "实现",
    "添加", "增加", "删除", "删掉", "接入", "配置", "升级",
    "优化", "改进", "补上", "补一个", "写代码", "改代码",
)
_CODE_MUTATION_MARKERS_EN_RE = re.compile(
    r"\b(?:fix|patch|edit|modify|change|refactor|implement|add|remove|"
    r"delete|wire|configure|upgrade|optimize)\b",
    re.IGNORECASE,
)
_NON_MUTATING_CHECK_MARKERS = (
    "检查项目", "项目检查", "跑测试", "运行测试", "执行测试", "全量测试",
    "跑检查", "运行检查", "测试状态", "看下测试", "看看测试",
    "前端验证", "跑前端验证", "运行前端验证", "执行前端验证",
    "前端检查", "跑前端检查", "运行前端检查", "执行前端检查",
    "检查前端", "验证前端", "看看前端", "看下前端", "看一下前端",
    "前端构建", "跑前端构建", "运行前端构建", "执行前端构建",
    "后端验证", "跑后端验证", "运行后端验证", "执行后端验证",
    "后端检查", "跑后端检查", "运行后端检查", "执行后端检查",
    "检查后端", "验证后端", "看看后端", "看下后端", "看一下后端",
    "看看后端有没有问题", "看看后端现在有没有问题",
    "run tests", "run check", "run checks",
)
_DELETE_ARTIFACT_MARKERS = (
    "删除", "删掉", "删了", "移除", "卸载", "清理掉", "不要了",
    "delete", "remove", "uninstall", "clean up",
)
_VERIFY_COMMAND_HINT_RE = re.compile(
    r"\b(?:pytest|npm\s+run|make\s+check|make\s+test|compileall|check_python_syntax|"
    r"tsc|ruff|eslint|vitest|playwright|curl|test\s+-s|wc\s+-c|"
    r"read_text|path\.stat)\b",
    re.IGNORECASE,
)


def infer_task_contract(text: str) -> TaskContract:
    """Infer a general execution contract from user text.

    The function intentionally detects capability families, not specific
    demos.  A request for a snake game and a request for a timer both
    become "code/local work with an artifact and verification".
    """

    raw = text or ""
    compact = re.sub(r"\s+", "", raw.lower())
    lowered = raw.lower()
    objective = raw.strip()[:240] or "用户请求"

    if _looks_like_capability_question(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "capability_boundary"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["直接回答用户问题"],
            preferred_tools=[],
            reason="user is asking about capability, not requesting execution",
        )

    if _looks_like_reference_agent_request(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "reference_agent_boundary"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["直接回答或说明边界，不默认控制外部 Agent"],
            preferred_tools=[],
            reason="user is referencing another agent, not a bounded local task",
        )

    if _looks_like_emotional_frustration(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "emotional_frustration"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["接住用户的烦躁/无语，不追问原因或索要材料"],
            preferred_tools=[],
            reason="user is expressing frustration, not requesting execution",
        )

    if _looks_like_self_design_opinion(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "self_design_opinion"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["直接评价自身产品体验，不展开内部规则或反问收尾"],
            preferred_tools=[],
            reason="user is asking for an opinion on the assistant design",
        )

    if _looks_like_reply_review(raw) and not _asks_to_locate_reply_source(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "reply_review"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["直接评价当前/上一轮回复问题，不先调用工具"],
            preferred_tools=[],
            reason="user is reviewing the assistant reply, not requesting local execution",
        )

    if _looks_like_agent_expectation_feedback(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "agent_expectation_feedback"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["接住用户对助手能力和工作方式的反馈，不先调用工具"],
            preferred_tools=[],
            reason="user is giving feedback about assistant behavior, not requesting execution",
        )

    if _looks_like_reply_packaging_complaint(raw):
        return TaskContract(
            objective=objective,
            kind="chat",
            capabilities=["conversation", "reply_packaging_complaint"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["接住用户对证据/原文包装的投诉，不辩解内部设计"],
            preferred_tools=[],
            reason="user is complaining about reply packaging, not requesting evidence collection",
        )

    if _looks_like_git_status_or_commit_advice(raw):
        return TaskContract(
            objective=objective,
            kind="local_work",
            capabilities=["git_status"],
            requires_tools=True,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["读取真实 git status/diff 后回答", "不自动提交未确认改动"],
            preferred_tools=["shell_readonly"],
            reason="user is asking for repository status or commit-scope advice",
        )

    has_action = _has_action(raw)
    has_pasted_data = _has_pasted_data(raw)
    wants_research = _wants_tool_backed_research(raw)
    wants_weather = _wants_weather(raw)
    wants_browser = any(marker in compact or marker in lowered for marker in _BROWSER_MARKERS)
    wants_memory_search = any(marker in compact or marker in lowered for marker in _MEMORY_SEARCH_MARKERS)
    wants_system_status = any(marker in compact or marker in lowered for marker in _SYSTEM_STATUS_MARKERS)
    wants_failure_reflection = _asks_for_failure_reflection(raw)
    wants_artifact = any(marker in compact or marker in lowered for marker in _ARTIFACT_MARKERS)
    wants_delete_artifact = any(marker in compact or marker in lowered for marker in _DELETE_ARTIFACT_MARKERS)
    wants_local_file = any(marker in compact or marker in lowered for marker in _LOCAL_FILE_MARKERS)
    wants_explicit_local_read = _asks_to_read_local_file(raw)
    wants_project_check = _asks_for_project_check(raw)
    code_target_hit = _has_project_code_target(raw) or _looks_like_chat_surface_code_target(raw)
    wants_code = code_target_hit and (
        has_action
        or _asks_to_mutate_code(raw)
        or _asks_to_read_local_file(raw)
        or wants_project_check
        or _asks_to_locate_reply_source(raw)
    )
    wants_code_mutation = wants_code and _asks_to_mutate_code(raw)
    if wants_delete_artifact and not _LOCAL_FILE_PATH_RE.search(raw):
        wants_code = False
        wants_code_mutation = False

    capabilities: list[str] = []
    preferred_tools: list[str] = []
    checks: list[str] = []
    kind = "chat"
    reason = "ordinary conversational turn"
    requires_tools = False
    verification_required = False

    # Pasted logs/code/content can often be answered directly.  This
    # prevents "the user gave me the data, I still searched the repo"
    # loops.  Explicit edit/run/open requests below can still override.
    if has_pasted_data and not _asks_to_mutate_or_open(raw):
        return TaskContract(
            objective=objective,
            kind="analysis",
            capabilities=["analyze_provided_context"],
            requires_tools=False,
            artifact_expected=False,
            verification_required=False,
            browser_expected=False,
            acceptance_checks=["直接基于用户粘贴内容回答，不先调用工具"],
            preferred_tools=[],
            reason="user supplied analyzable data in the message",
        )

    if wants_research:
        kind = "research"
        capabilities.append("web_research")
        preferred_tools.extend(["web_search", "web_fetch", "browser_fetch_text"])
        checks.extend([
            "至少完成一次真实搜索或抓取",
            "正文基于工具结果给结论，不输出证据/原文等审计脚手架",
        ])
        requires_tools = True
        verification_required = True
        reason = "current or external information requires tool-backed research"

    if wants_weather:
        kind = "local_work" if kind == "chat" else kind
        capabilities.append("weather_lookup")
        preferred_tools.append("shell_readonly")
        checks.append("天气必须基于真实查询结果回答")
        requires_tools = True
        reason = "weather requires current tool-backed lookup"

    if wants_browser:
        kind = "browser_work" if kind == "chat" else kind
        capabilities.append("browser_work")
        preferred_tools.extend(["browser_search", "browser_open", "browser_fetch_text"])
        checks.append("如果用户要求打开浏览器，必须产生真实浏览器动作")
        requires_tools = True
        reason = "user requested visible browser interaction"

    if wants_memory_search:
        kind = "local_work" if kind == "chat" else kind
        capabilities.append("memory_search")
        preferred_tools.append("memory_search")
        checks.append("必须基于真实 memory_search 结果回答")
        requires_tools = True
        reason = "user requested memory lookup"

    if wants_system_status:
        kind = "local_work" if kind == "chat" else kind
        capabilities.append("system_status")
        preferred_tools.extend(["system_status", "shell_readonly"])
        checks.append("必须基于真实系统状态或命令结果回答")
        requires_tools = True
        reason = "user requested system status"

    if wants_failure_reflection:
        kind = "local_work" if kind == "chat" else kind
        capabilities.append("failure_reflection")
        preferred_tools.extend(["memory_search", "shell_readonly"])
        checks.append("必须基于真实失败记录或上下文回答")
        requires_tools = True
        reason = "user requested reflection on recent failure"

    if wants_code and not wants_explicit_local_read:
        kind = "code_work"
        capabilities.append("code_work")
        if wants_project_check:
            preferred_tools.extend(["shell_exec", "shell_readonly"])
            checks.extend(["运行匹配的项目检查或测试", "回复中给出通过/失败摘要"])
        else:
            preferred_tools.extend([
                "code_search", "filesystem_read", "filesystem_edit",
                "filesystem_write", "shell_readonly", "shell_exec", "code_engineer",
            ])
            checks.extend(["修改前定位相关文件", "修改后运行匹配的检查或说明无法检查的原因"])
        if wants_code_mutation:
            checks.append("代码修改必须产生真实源码文件变更")
        requires_tools = True
        verification_required = True
        reason = "code/project work requires local tools and verification"

    if wants_artifact or wants_local_file or wants_explicit_local_read:
        if kind == "chat":
            kind = "local_work"
        capabilities.append("local_work")
        preferred_tools.extend(["filesystem_write", "filesystem_edit", "shell_exec", "filesystem_read"])
        if wants_artifact:
            checks.append("产物必须落到真实路径")
            if kind == "code_work":
                checks.append("回复中给出产物路径和验证方式")
                verification_required = True
            else:
                checks.append("回复中用用户能懂的话说明产物放在哪里")
        elif wants_explicit_local_read:
            checks.append("读取明确路径或文件名，并把内容/摘要直接返回给用户")
        else:
            checks.append("文件/目录操作必须基于真实 filesystem 工具结果")
        requires_tools = True
        reason = "user expects local file or artifact work"

    if has_action and kind == "chat" and not _looks_like_temporal_small_talk(raw):
        kind = "local_work"
        capabilities.append("local_work")
        preferred_tools.extend(["filesystem_read", "shell_readonly", "web_search"])
        checks.append("如果能直接执行就调用工具；不能执行时说明缺少什么")
        requires_tools = True
        reason = "action verb implies the user wants work done, not a pure chat answer"

    if not capabilities:
        capabilities.append("conversation")
        checks.append("直接回答用户问题")

    return TaskContract(
        objective=objective,
        kind=kind,
        capabilities=_dedupe(capabilities),
        requires_tools=requires_tools,
        artifact_expected=(wants_artifact or wants_code_mutation) and not wants_delete_artifact,
        verification_required=verification_required,
        browser_expected=wants_browser,
        acceptance_checks=_dedupe(checks),
        preferred_tools=_dedupe(preferred_tools),
        reason=reason,
    )


def format_task_contract_for_prompt(contract: TaskContract | None) -> str:
    """Render the current contract as compact model-facing instructions."""

    if not contract:
        return ""
    lines = [
        "## 本轮任务契约",
        f"- 目标: {contract.objective}",
        f"- 类型: {contract.kind}",
        f"- 能力: {', '.join(contract.capabilities)}",
        f"- 必须调用工具: {'是' if contract.requires_tools else '否'}",
        f"- 需要产物: {'是' if contract.artifact_expected else '否'}",
        f"- 需要验证: {'是' if contract.verification_required else '否'}",
    ]
    if contract.preferred_tools:
        lines.append(f"- 优先工具: {', '.join(contract.preferred_tools)}")
    if contract.acceptance_checks:
        lines.append("- 验收条件:")
        lines.extend(f"  - {item}" for item in contract.acceptance_checks)
    if contract.requires_tools:
        lines.append(
            "- 如果你无法执行，直接说明阻塞原因；不要用“我来处理/稍等”结束回合。"
        )
    return "\n".join(lines)


def assess_task_result(
    contract: TaskContract,
    tool_observations: list[dict[str, Any]],
    final_reply: str = "",
) -> TaskAssessment:
    """Assess whether the turn produced real work."""

    evidence = collect_task_evidence(tool_observations)

    if contract.requires_tools and not evidence.tools_used:
        return TaskAssessment(
            status="stalled",
            productive=False,
            reason="task required tools but no tool was executed",
            evidence=evidence,
        )

    if _reply_indicates_blocked(final_reply):
        return TaskAssessment(
            status="blocked",
            productive=False,
            reason="final reply indicates the loop stalled or hit repeated tool calls",
            evidence=evidence,
        )

    if evidence.failures and not _has_successful_progress(evidence):
        return TaskAssessment(
            status="blocked",
            productive=False,
            reason="all observed tool activity failed or produced no usable progress",
            evidence=evidence,
        )

    if contract.artifact_expected and not evidence.artifacts:
        return TaskAssessment(
            status="incomplete",
            productive=bool(evidence.tools_used),
            reason="artifact was expected but no created/changed file was observed",
            evidence=evidence,
        )

    if contract.verification_required and not evidence.verification:
        return TaskAssessment(
            status="completed_unverified",
            productive=bool(evidence.tools_used),
            reason="work progressed but no verification command/result was observed",
            evidence=evidence,
        )

    if contract.browser_expected and not evidence.browser_actions:
        return TaskAssessment(
            status="incomplete",
            productive=bool(evidence.tools_used),
            reason="browser action was expected but not observed",
            evidence=evidence,
        )

    if evidence.tools_used:
        return TaskAssessment(
            status="completed",
            productive=True,
            reason="work completed",
            evidence=evidence,
        )

    return TaskAssessment(
        status="answered",
        productive=bool((final_reply or "").strip()),
        reason="direct answer completed",
        evidence=evidence,
    )


def collect_task_evidence(tool_observations: list[dict[str, Any]]) -> TaskEvidence:
    """Collect user-visible work evidence from tool observations."""

    evidence = TaskEvidence()
    for obs in tool_observations or []:
        tool = str(obs.get("tool") or "")
        args = obs.get("args") if isinstance(obs.get("args"), dict) else {}
        result = _unwrap_result(obs.get("result"))
        ok = _result_ok(result)
        if tool:
            evidence.tools_used.append(tool)
        if not ok:
            evidence.failures.append(_failure_text(tool, result))

        path = _extract_path(args, result)
        command = _extract_command(args, result)

        if tool in {"filesystem_read", "code_search", "list_files"}:
            if path:
                evidence.files_read.append(path)
        if tool in {"filesystem_write", "filesystem_append", "filesystem_edit", "filesystem_delete"}:
            if path:
                evidence.files_changed.append(path)
                if ok and tool != "filesystem_delete":
                    evidence.artifacts.append(path)
        if tool == "code_engineer":
            for item in _extract_code_engineer_files(result):
                evidence.files_changed.append(item)
                evidence.artifacts.append(item)
            if ok:
                evidence.verification.append("code_engineer completed")
        if tool == "microtask_run":
            action = str(result.get("action") or "") if isinstance(result, dict) else ""
            test_status = str(result.get("test_status") or "") if isinstance(result, dict) else ""
            if ok and action == "passed":
                evidence.verification.append(
                    f"microtask verified:{test_status or 'passed'}"
                )
        if tool == "microtask_preview":
            if path:
                evidence.files_changed.append(path)
                evidence.artifacts.append(path)
            if ok:
                evidence.verification.append(f"microtask preview:{path or 'available'}")
        if tool in {"shell_readonly", "shell_exec"} and command:
            evidence.commands_run.append(command)
            if _VERIFY_COMMAND_HINT_RE.search(command):
                evidence.verification.append(command)
        if tool == "web_search":
            query = str(args.get("query") or "")
            if query:
                evidence.web_queries.append(query)
            if ok:
                evidence.verification.append(f"web_search:{query[:80]}")
        if tool in {"web_fetch", "browser_fetch_text"}:
            url = str(args.get("url") or "")
            if url:
                evidence.web_queries.append(url)
                if ok:
                    evidence.verification.append(f"{tool}:{url[:80]}")
        if tool in {"browser", "browser_open", "browser_search", "browser_fetch_text", "browser_screenshot"}:
            label = str(args.get("query") or args.get("url") or path or tool)
            if ok:
                evidence.browser_actions.append(label)
                result_url = str(result.get("url") or "") if isinstance(result, dict) else ""
                if result_url:
                    evidence.web_queries.append(result_url)
            if ok and tool in {"browser_fetch_text", "browser_screenshot"}:
                evidence.verification.append(f"{tool}:{label[:80]}")
            if ok and tool == "browser_screenshot" and path:
                evidence.files_changed.append(path)
                evidence.artifacts.append(path)

    evidence.tools_used = _dedupe(evidence.tools_used)
    evidence.files_read = _dedupe(evidence.files_read)
    evidence.files_changed = _dedupe(evidence.files_changed)
    evidence.commands_run = _dedupe(evidence.commands_run)
    evidence.web_queries = _dedupe(evidence.web_queries)
    evidence.browser_actions = _dedupe(evidence.browser_actions)
    evidence.artifacts = _dedupe(evidence.artifacts)
    evidence.verification = _dedupe(evidence.verification)
    evidence.failures = _dedupe(evidence.failures)
    return evidence


def _has_action(text: str) -> bool:
    if any(word in text for word in _ACTION_WORDS_CN):
        return True
    return _ACTION_WORDS_EN_RE.search(text or "") is not None


def _looks_like_capability_question(text: str) -> bool:
    raw = text or ""
    compact = re.sub(r"\s+", "", raw.lower())
    lowered = raw.lower()
    return any(marker in compact for marker in (
        "你能做什么",
        "你会什么",
        "你有什么功能",
        "你有哪些能力",
        "你可以做什么",
        "你都能做",
        "你能帮我干什么",
        "你能帮我做什么",
        "能帮我干什么",
        "能帮我做什么",
        "你能修改自己的源码吗",
        "你能改自己的源码吗",
        "你能修改你自己的源码吗",
        "你能改你自己的源码吗",
        "你能自我修改吗",
    )) or any(marker in lowered for marker in (
        "what can you do",
        "your capabilities",
        "what can you help me",
        "can you modify your own source",
        "can you self modify",
    ))


def _looks_like_self_design_opinion(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    self_target = any(marker in compact or marker in lowered for marker in (
        "你被设计", "你设计", "你的设计", "你这个设计",
        "你感觉你", "你觉得你", "你认为你",
        "your design", "designed",
    ))
    opinion_shape = any(marker in compact or marker in lowered for marker in (
        "合理吗", "合不合理", "合理不", "哪里不合理", "设计得合理",
        "被设计的合理", "被设计得合理", "感觉", "评价",
        "reasonable", "make sense",
    ))
    return self_target and opinion_shape


def _looks_like_reference_agent_request(text: str) -> bool:
    lowered = (text or "").lower()
    if not any(marker in lowered for marker in _REFERENCE_AGENT_MARKERS):
        return False
    if _LOCAL_FILE_PATH_RE.search(text or ""):
        return False
    return True


def _looks_like_git_status_or_commit_advice(text: str) -> bool:
    raw = text or ""
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    return any(marker in compact or marker in lowered for marker in (
        "git状态", "gitstatus", "代码状态", "当前代码状态", "现在代码状态",
        "仓库状态", "工作区状态", "看下git", "看看git", "看一下git",
        "看下代码状态", "看看代码状态", "看一下代码状态",
        "是否需要提交", "需不需要提交", "需要提交吗", "要不要提交",
        "该提交吗", "可以提交吗", "代码是否需要提交",
        "提交一次", "提交当前改动", "提交当前修改", "提交这些改动",
        "帮我提交一次", "帮我提交", "做一次提交",
    ))


def _looks_like_emotional_frustration(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    emotion = any(marker in compact or marker in lowered for marker in (
        "我很无语", "很无语", "无语了", "我很烦", "很烦", "烦死",
        "烦躁", "崩溃", "气死", "服了", "受不了", "心累",
        "frustrated", "annoyed",
    ))
    asks_for_action = _has_action(text) or _asks_to_mutate_or_open(text)
    return emotion and not asks_for_action


def _has_project_code_target(text: str) -> bool:
    raw = text or ""
    compact = re.sub(r"\s+", "", raw.lower())
    if bool(_CODE_TARGET_RE.search(raw)):
        return True
    return any(marker in compact for marker in (
        "代码", "源码", "代码库", "项目", "仓库", "前端", "后端", "接口",
        "组件", "页面", "路由", "测试", "单测", "构建", "修复", "重构",
        "实现", "网页", "界面", "小游戏", "脚本", "应用", "工具", "app", "ui",
        "静态意图",
    ))


def _wants_tool_backed_research(text: str) -> bool:
    raw = text or ""
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    if any(marker in compact or marker in lowered for marker in _RESEARCH_MARKERS):
        return True
    has_time = any(marker in compact or marker in lowered for marker in _CURRENT_TIME_MARKERS)
    has_external_fact = any(marker in compact or marker in lowered for marker in _EXTERNAL_FACT_MARKERS)
    return has_time and has_external_fact


def _wants_weather(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return any(marker in compact or marker in lowered for marker in _WEATHER_MARKERS)


def _looks_like_temporal_small_talk(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    has_time = any(marker in compact or marker in lowered for marker in _CURRENT_TIME_MARKERS)
    has_soft_question = any(marker in compact or marker in lowered for marker in (
        "怎么样", "如何", "状态怎么样", "还好吗", "咋样", "how are", "how is it going",
    ))
    has_concrete_target = (
        _wants_weather(text)
        or _wants_tool_backed_research(text)
        or _has_project_code_target(text)
        or bool(_LOCAL_FILE_PATH_RE.search(text or ""))
    )
    return has_time and has_soft_question and not has_concrete_target


def _looks_like_reply_review(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    reply_target = any(marker in compact or marker in lowered for marker in (
        "你这回复", "你刚才回复", "刚才回复", "这个回复", "这回复",
        "你回复", "你的回复", "回复全都", "答非所问", "驴唇不对马嘴",
        "your reply", "your answer", "that reply",
    ))
    critique = any(marker in compact or marker in lowered for marker in (
        "哪里不对", "正常吗", "对吗", "奇怪", "离谱", "问题", "不对",
        "答偏", "弱智", "不好", "bad", "wrong", "weird",
    ))
    return reply_target and critique


def _looks_like_agent_expectation_feedback(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    assistant_surface = any(marker in compact or marker in lowered for marker in (
        "工作搭子", "工作达子", "聊天能力", "回复能力", "解决问题",
        "回复都回复不好", "你越修越大", "越修越大", "打补丁", "小补丁", "补丁",
        "找源头", "实际去使用", "实际使用", "乱改",
        "assistant", "agent", "work partner",
    ))
    feedback_shape = any(marker in compact or marker in lowered for marker in (
        "我需要的是", "我想要的是", "不是一个", "不是只", "不是个",
        "结果你", "让你", "有啥用", "不需要的是", "别", "不要", "不如", "才是",
    ))
    return assistant_surface and feedback_shape


def _looks_like_reply_packaging_complaint(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    packaging_surface = any(marker in compact or marker in lowered for marker in (
        "原文", "证据", "资料", "来源", "链接", "下方证据",
        "收起来", "source", "evidence", "citation",
    ))
    complaint_shape = any(marker in compact or marker in lowered for marker in (
        "普通聊天", "普通的聊天", "聊天都", "都要证据", "做什么", "为什么",
        "是不是有点", "离谱", "奇怪", "不需要", "别", "你把",
    ))
    return packaging_surface and complaint_shape


def _looks_like_chat_surface_code_target(text: str) -> bool:
    raw = text or ""
    compact = re.sub(r"\s+", "", raw.lower())
    lowered = raw.lower()
    surface_hit = any(marker in compact or marker in lowered for marker in (
        "聊天", "对话", "回复", "工作搭子", "工作达子", "chat", "message",
    ))
    if not surface_hit:
        return False
    mutation_or_project_hit = any(marker in compact or marker in lowered for marker in (
        "优化", "改进", "改造", "更改", "修改", "修复", "调整", "重构",
        "清理", "删掉", "删除", "收紧", "代码", "源码", "项目", "前端",
        "后端", "界面", "页面", "ui", "webui", "web ui", "源头", "定位",
        "文件名", "哪个文件", "导致", "僵硬", "生硬", "答非所问",
    ))
    return mutation_or_project_hit


def _has_pasted_data(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    if any(marker in lowered for marker in _PASTED_DATA_MARKERS):
        return True
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) >= 6 and len(text) > 500:
        return True
    return False


def _asks_to_mutate_or_open(text: str) -> bool:
    compact = re.sub(r"\s+", "", text.lower())
    return any(marker in compact for marker in (
        "修改", "修复", "写入", "保存", "删除", "运行", "执行",
        "打开", "安装", "配置", "提交", "生成", "创建", "改一下",
    ))


def _asks_to_mutate_code(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    if any(marker in compact or marker in lowered for marker in _NON_MUTATING_CHECK_MARKERS):
        # Pure verification/check requests should not require a source diff.
        return False
    if any(marker in compact for marker in _CODE_MUTATION_MARKERS_CN):
        return True
    return _CODE_MUTATION_MARKERS_EN_RE.search(text or "") is not None


def _asks_for_project_check(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    return any(marker in compact or marker in lowered for marker in (
        "检查项目", "项目检查", "跑测试", "运行测试", "执行测试",
        "全量测试", "跑检查", "运行检查", "测试状态",
        "前端验证", "前端检查", "检查前端", "验证前端",
        "看看前端", "看下前端", "看一下前端", "前端构建",
        "后端验证", "后端检查", "检查后端", "验证后端",
        "看看后端", "看下后端", "看一下后端",
        "看看后端有没有问题", "看看后端现在有没有问题",
        "run tests", "run checks",
    ))


def _asks_to_locate_reply_source(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    reply_surface = any(marker in compact or marker in lowered for marker in (
        "回复", "对话", "聊天", "答复", "答非所问", "工作搭子", "工作达子",
        "reply", "chat", "message",
    ))
    source_request = any(marker in compact or marker in lowered for marker in (
        "源头", "定位", "导致", "找导致", "找一下导致", "最可能的文件",
        "文件名", "哪个文件", "root cause", "source file",
    ))
    return reply_surface and source_request


def _asks_for_failure_reflection(text: str) -> bool:
    compact = re.sub(r"\s+", "", (text or "").lower())
    lowered = (text or "").lower()
    reflection = any(marker in compact or marker in lowered for marker in (
        "反思", "复盘", "总结失败", "reflect", "retrospect", "postmortem",
    ))
    failure = any(marker in compact or marker in lowered for marker in (
        "失败", "错", "问题", "最近一次", "上一次", "last failure", "recent failure",
    ))
    return reflection and failure


def _asks_to_read_local_file(text: str) -> bool:
    raw = text or ""
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    read_marker = any(marker in compact or marker in lowered for marker in (
        "看下", "看看", "看一下", "读取", "读一下", "阅读", "总结", "分析",
        "read", "show", "inspect", "explain", "summarize",
    ))
    if not read_marker or not _LOCAL_FILE_PATH_RE.search(raw):
        return False
    return not _asks_to_mutate_code(raw)


def _unwrap_result(result: Any) -> Any:
    if isinstance(result, dict) and "result" in result and (
        "tool" in result or "elapsed_ms" in result or "ok" in result
    ):
        return result.get("result")
    return result


def _result_ok(result: Any) -> bool:
    if not isinstance(result, dict):
        return True
    returncode = result.get("returncode")
    if isinstance(returncode, int) and returncode != 0:
        return False
    if result.get("error"):
        return False
    if result.get("ok") is False:
        return False
    status = str(result.get("status") or "").lower()
    return status not in {"error", "failed", "failure", "not_found", "unavailable"}


def _failure_text(tool: str, result: Any) -> str:
    if isinstance(result, dict):
        return f"{tool}: {result.get('error') or result.get('status') or 'failed'}"
    return f"{tool}: failed"


def _extract_path(args: dict[str, Any], result: Any) -> str:
    for source in (args, result if isinstance(result, dict) else {}):
        for key in ("path", "file", "target", "output", "output_path"):
            value = source.get(key)
            if value:
                return str(value)
    return ""


def _extract_command(args: dict[str, Any], result: Any) -> str:
    command = args.get("command")
    if isinstance(command, list):
        return " ".join(str(part) for part in command)
    if command:
        return str(command)
    if isinstance(result, dict) and result.get("command"):
        return str(result["command"])
    return ""


def _extract_code_engineer_files(result: Any) -> list[str]:
    if not isinstance(result, dict):
        return []
    candidates: list[str] = []
    for key in ("files_changed", "modified_files", "created_files", "target_files"):
        value = result.get(key)
        if isinstance(value, list):
            candidates.extend(str(item) for item in value if item)
    for item in result.get("execution_log") or []:
        if isinstance(item, dict):
            path = item.get("file") or item.get("path")
            if path:
                candidates.append(str(path))
    for iteration in result.get("iterations") or []:
        if not isinstance(iteration, dict):
            continue
        for item in iteration.get("execution") or []:
            if not isinstance(item, dict):
                continue
            if item.get("action") not in {"edit", "write"}:
                continue
            path = item.get("file") or item.get("path")
            if path:
                candidates.append(str(path))
    return _dedupe(candidates)


def _has_successful_progress(evidence: TaskEvidence) -> bool:
    return bool(
        evidence.files_changed
        or evidence.artifacts
        or evidence.verification
        or evidence.web_queries
        or evidence.browser_actions
    )


def _reply_indicates_blocked(text: str) -> bool:
    if not text:
        return False
    markers = (
        "工具调用陷入重复",
        "模型未能收敛",
        "被标记为 stalled",
        "任务被标记为 stalled",
        "这轮没有真正动手",
        "没有真正执行",
        "这轮卡在重复动作上",
        "这轮卡在同一个动作上",
        "没有把结果综合成最终答案",
        "没有把结果收成一句可交付的结论",
    )
    return any(marker in text for marker in markers)


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        value = str(item).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out
