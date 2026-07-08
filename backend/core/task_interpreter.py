"""Infer task contracts from user messages.

This module owns the current deterministic interpretation heuristics.  The
contract model stays in ``task_contract``; this file is the only place that may
accumulate wording markers while the interpreter is being redesigned into
capability-family rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from backend.core.local_action_planning import extract_project_check_request
from backend.core.task_contract import TaskContract


_ACTION_WORDS_CN = (
    "帮我", "看一下", "看下", "看看", "查一下", "搜一下", "找一下",
    "跑一下", "执行", "运行", "打开", "关闭",
    "优化", "改进", "改造", "删除", "整理", "生成", "创建", "做一个",
    "做个", "安装", "配置", "提交", "打包", "保存", "放到桌面",
)
_ACTION_WORDS_CN_RE = re.compile(
    r"(?:"
    r"(?:帮我|请|去|直接|现在|把|将|给我|你来)?"
    r"(?:改|修|写)"
    r"(?:一下|下|掉|成|为|入|到|个|一个|代码|文件|这个|这段|"
    r"backend|frontend|src|/|\.(?:py|ts|tsx|js|jsx|css|html|md)\b)"
    r"|"
    r"(?:帮我|请|去|直接|现在|开始|跑|执行|进行|做|给我)?"
    r"(?:测试|验证)"
    r"(?:一下|下|这个|这段|前端|后端|项目|代码|文件|结果|是否|能否)"
    r")"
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
    "更改", "添加", "增加", "删除", "删掉", "接入", "配置", "升级",
    "优化", "改进", "补上", "补一个", "写代码", "改代码",
)
_CODE_MUTATION_MARKERS_EN_RE = re.compile(
    r"\b(?:fix|patch|edit|modify|change|refactor|implement|add|remove|"
    r"delete|wire|configure|upgrade|optimize)\b",
    re.IGNORECASE,
)
_DELETE_ARTIFACT_MARKERS = (
    "删除", "删掉", "删了", "移除", "卸载", "清理掉", "不要了",
    "delete", "remove", "uninstall", "clean up",
)


def _normal_forms(text: str) -> tuple[str, str]:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return lowered, compact


def _has_any_marker(text: str, markers: tuple[str, ...]) -> bool:
    lowered, compact = _normal_forms(text)
    return any(marker in compact or marker in lowered for marker in markers)


def _has_compact_marker(text: str, markers: tuple[str, ...]) -> bool:
    _lowered, compact = _normal_forms(text)
    return any(marker in compact for marker in markers)


def _has_lowered_marker(text: str, markers: tuple[str, ...]) -> bool:
    lowered, _compact = _normal_forms(text)
    return any(marker in lowered for marker in markers)


@dataclass(frozen=True)
class SignalMarkerRule:
    """Declarative marker source for simple task signals."""

    signal: str
    markers: tuple[str, ...]

    def matches(self, text: str) -> bool:
        return _has_any_marker(text, self.markers)


_SIGNAL_MARKER_RULES = (
    SignalMarkerRule("wants_weather", _WEATHER_MARKERS),
    SignalMarkerRule("wants_browser", _BROWSER_MARKERS),
    SignalMarkerRule("wants_memory_search", _MEMORY_SEARCH_MARKERS),
    SignalMarkerRule("wants_system_status", _SYSTEM_STATUS_MARKERS),
    SignalMarkerRule("wants_artifact", _ARTIFACT_MARKERS),
    SignalMarkerRule("wants_delete_artifact", _DELETE_ARTIFACT_MARKERS),
    SignalMarkerRule("wants_local_file", _LOCAL_FILE_MARKERS),
)


@dataclass(frozen=True)
class TaskSignals:
    """Capability-family signals extracted from the user message."""

    raw: str
    objective: str
    has_action: bool
    has_pasted_data: bool
    wants_research: bool
    wants_weather: bool
    wants_browser: bool
    wants_memory_search: bool
    wants_system_status: bool
    wants_failure_reflection: bool
    wants_artifact: bool
    wants_delete_artifact: bool
    wants_local_file: bool
    wants_explicit_local_read: bool
    wants_project_check: bool
    wants_code: bool
    wants_code_mutation: bool


@dataclass
class TaskContractDraft:
    """Mutable contract assembly state for execution-capable requests."""

    kind: str = "chat"
    capabilities: list[str] = field(default_factory=list)
    preferred_tools: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    reason: str = "ordinary conversational turn"
    requires_tools: bool = False
    verification_required: bool = False

    def set_kind(self, kind: str) -> None:
        self.kind = kind

    def promote_kind(self, kind: str) -> None:
        if self.kind == "chat":
            self.kind = kind

    def add_capability(
        self,
        capability: str,
        *,
        tools: list[str] | None = None,
        checks: list[str] | None = None,
        requires_tools: bool = False,
        verification_required: bool = False,
        reason: str | None = None,
    ) -> None:
        self.capabilities.append(capability)
        self.preferred_tools.extend(tools or [])
        self.checks.extend(checks or [])
        self.requires_tools = self.requires_tools or requires_tools
        self.verification_required = self.verification_required or verification_required
        if reason:
            self.reason = reason

    def is_empty(self) -> bool:
        return not self.capabilities


@dataclass(frozen=True)
class CapabilityRule:
    """Declarative mapping from a signal to a draft capability."""

    signal: str
    kind: str
    capability: str
    reason: str
    tools: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    verification_required: bool = False
    kind_mode: str = "promote"

    def apply(self, draft: TaskContractDraft) -> None:
        if self.kind_mode == "set":
            draft.set_kind(self.kind)
        else:
            draft.promote_kind(self.kind)
        draft.add_capability(
            self.capability,
            tools=list(self.tools),
            checks=list(self.checks),
            requires_tools=True,
            verification_required=self.verification_required,
            reason=self.reason,
        )


_CAPABILITY_SIGNAL_RULES = (
    CapabilityRule(
        "wants_research",
        "research",
        "web_research",
        "current or external information requires tool-backed research",
        tools=("web_search", "web_fetch", "browser_fetch_text"),
        checks=(
            "至少完成一次真实搜索或抓取",
            "正文基于工具结果给结论，不输出证据/原文等审计脚手架",
        ),
        verification_required=True,
        kind_mode="set",
    ),
    CapabilityRule(
        "wants_weather",
        "local_work",
        "weather_lookup",
        "weather requires current tool-backed lookup",
        tools=("shell_readonly",),
        checks=("天气必须基于真实查询结果回答",),
    ),
    CapabilityRule(
        "wants_browser",
        "browser_work",
        "browser_work",
        "user requested visible browser interaction",
        tools=("browser_search", "browser_open", "browser_fetch_text"),
        checks=("如果用户要求打开浏览器，必须产生真实浏览器动作",),
    ),
    CapabilityRule(
        "wants_memory_search",
        "local_work",
        "memory_search",
        "user requested memory lookup",
        tools=("memory_search",),
        checks=("必须基于真实 memory_search 结果回答",),
    ),
    CapabilityRule(
        "wants_system_status",
        "local_work",
        "system_status",
        "user requested system status",
        tools=("system_status", "shell_readonly"),
        checks=("必须基于真实系统状态或命令结果回答",),
    ),
    CapabilityRule(
        "wants_failure_reflection",
        "local_work",
        "failure_reflection",
        "user requested reflection on recent failure",
        tools=("memory_search", "shell_readonly"),
        checks=("必须基于真实失败记录或上下文回答",),
    ),
)


def _contract(
    signals: TaskSignals,
    *,
    kind: str,
    capabilities: list[str],
    reason: str,
    requires_tools: bool = False,
    artifact_expected: bool = False,
    verification_required: bool = False,
    browser_expected: bool = False,
    acceptance_checks: list[str] | None = None,
    preferred_tools: list[str] | None = None,
) -> TaskContract:
    return TaskContract(
        objective=signals.objective,
        kind=kind,
        capabilities=_dedupe(capabilities),
        requires_tools=requires_tools,
        artifact_expected=artifact_expected,
        verification_required=verification_required,
        browser_expected=browser_expected,
        acceptance_checks=_dedupe(acceptance_checks or []),
        preferred_tools=_dedupe(preferred_tools or []),
        reason=reason,
    )


def _contract_from_draft(signals: TaskSignals, draft: TaskContractDraft) -> TaskContract:
    return _contract(
        signals,
        kind=draft.kind,
        capabilities=draft.capabilities,
        requires_tools=draft.requires_tools,
        artifact_expected=(
            signals.wants_artifact or signals.wants_code_mutation
        ) and not signals.wants_delete_artifact,
        verification_required=draft.verification_required,
        browser_expected=signals.wants_browser,
        acceptance_checks=draft.checks,
        preferred_tools=draft.preferred_tools,
        reason=draft.reason,
    )


def _apply_signal_rules(signals: TaskSignals, draft: TaskContractDraft) -> None:
    for rule in _CAPABILITY_SIGNAL_RULES:
        if getattr(signals, rule.signal):
            rule.apply(draft)


def _apply_code_work(draft: TaskContractDraft, signals: TaskSignals) -> None:
    draft.set_kind("code_work")
    draft.add_capability("code_work")
    if signals.wants_project_check:
        draft.preferred_tools.extend(["shell_exec", "shell_readonly"])
        draft.checks.extend(["运行匹配的项目检查或测试", "回复中给出通过/失败摘要"])
    else:
        draft.preferred_tools.extend([
            "code_search", "filesystem_read", "filesystem_edit",
            "filesystem_write", "shell_readonly", "shell_exec", "code_engineer",
        ])
        draft.checks.extend(["修改前定位相关文件", "修改后运行匹配的检查或说明无法检查的原因"])
    if signals.wants_code_mutation:
        draft.checks.append("代码修改必须产生真实源码文件变更")
    draft.requires_tools = True
    draft.verification_required = True
    draft.reason = "code/project work requires local tools and verification"


def _apply_local_work(draft: TaskContractDraft, signals: TaskSignals) -> None:
    draft.promote_kind("local_work")
    draft.add_capability(
        "local_work",
        tools=["filesystem_write", "filesystem_edit", "shell_exec", "filesystem_read"],
        requires_tools=True,
        reason="user expects local file or artifact work",
    )
    if signals.wants_artifact:
        draft.checks.append("产物必须落到真实路径")
        draft.checks.append("必须读回或检查产物可用")
        draft.verification_required = True
        if draft.kind == "code_work":
            draft.checks.append("回复中给出产物路径和验证方式")
        else:
            draft.checks.append("回复中用用户能懂的话说明产物放在哪里")
    elif signals.wants_explicit_local_read:
        draft.checks.append("读取明确路径或文件名，并把内容/摘要直接返回给用户")
    else:
        draft.checks.append("文件/目录操作必须基于真实 filesystem 工具结果")


def _apply_generic_action(draft: TaskContractDraft) -> None:
    draft.set_kind("local_work")
    draft.add_capability(
        "local_work",
        tools=["filesystem_read", "shell_readonly", "web_search"],
        checks=["如果能直接执行就调用工具；不能执行时说明缺少什么"],
        requires_tools=True,
        reason="action verb implies the user wants work done, not a pure chat answer",
    )


def _apply_conversation(draft: TaskContractDraft) -> None:
    draft.add_capability("conversation", checks=["直接回答用户问题"])


def _collect_marker_signals(text: str) -> dict[str, bool]:
    return {rule.signal: rule.matches(text) for rule in _SIGNAL_MARKER_RULES}


def _collect_task_signals(text: str) -> TaskSignals:
    raw = text or ""
    marker_signals = _collect_marker_signals(raw)
    wants_delete_artifact = marker_signals["wants_delete_artifact"]
    wants_explicit_local_read = _asks_to_read_local_file(raw)
    wants_project_check = _asks_for_project_check(raw)
    wants_memory_search = (
        marker_signals["wants_memory_search"]
        or _asks_to_search_conversation_history(raw)
    )
    wants_static_intent_cleanup = _asks_to_clean_static_intents(raw)
    code_target_hit = _has_project_code_target(raw) or _looks_like_chat_surface_code_target(raw)
    has_action = _has_action(raw)
    wants_code = wants_static_intent_cleanup or ((code_target_hit or wants_project_check) and (
        has_action
        or _asks_to_mutate_code(raw)
        or wants_explicit_local_read
        or wants_project_check
        or _asks_to_locate_reply_source(raw)
    ))
    wants_code_mutation = wants_static_intent_cleanup or (wants_code and _asks_to_mutate_code(raw))
    if wants_delete_artifact and not _LOCAL_FILE_PATH_RE.search(raw):
        wants_code = False
        wants_code_mutation = False

    return TaskSignals(
        raw=raw,
        objective=raw.strip()[:240] or "用户请求",
        has_action=has_action,
        has_pasted_data=_has_pasted_data(raw),
        wants_research=_wants_tool_backed_research(raw),
        wants_weather=marker_signals["wants_weather"],
        wants_browser=marker_signals["wants_browser"],
        wants_memory_search=wants_memory_search,
        wants_system_status=marker_signals["wants_system_status"],
        wants_failure_reflection=_asks_for_failure_reflection(raw),
        wants_artifact=marker_signals["wants_artifact"],
        wants_delete_artifact=wants_delete_artifact,
        wants_local_file=marker_signals["wants_local_file"],
        wants_explicit_local_read=wants_explicit_local_read,
        wants_project_check=wants_project_check,
        wants_code=wants_code,
        wants_code_mutation=wants_code_mutation,
    )


def infer_task_contract(text: str) -> TaskContract:
    """Infer a general execution contract from user text.

    The function intentionally detects capability families, not specific
    demos.  A request for a snake game and a request for a timer both
    become "code/local work with an artifact and verification".
    """

    signals = _collect_task_signals(text)
    raw = signals.raw

    if _looks_like_capability_question(raw):
        return _contract(
            signals,
            kind="chat",
            capabilities=["conversation", "capability_boundary"],
            acceptance_checks=["直接回答用户问题"],
            reason="user is asking about capability, not requesting execution",
        )

    if _looks_like_reference_agent_request(raw):
        return _contract(
            signals,
            kind="chat",
            capabilities=["conversation", "reference_agent_boundary"],
            acceptance_checks=["直接回答或说明边界，不默认控制外部 Agent"],
            reason="user is referencing another agent, not a bounded local task",
        )

    if _looks_like_product_architecture_opinion(raw):
        return _contract(
            signals,
            kind="chat",
            capabilities=["conversation"],
            acceptance_checks=["直接给产品/架构判断，不先读写本地文件"],
            reason="user is discussing product architecture, not requesting execution",
        )

    if _looks_like_thread_coordination_notice(raw):
        return _contract(
            signals,
            kind="chat",
            capabilities=["conversation"],
            acceptance_checks=["确认协作边界，不把会话名称误当成本地任务"],
            reason="user is giving thread coordination context, not requesting execution",
        )

    if _looks_like_planning_or_advice_only(raw) and not signals.wants_project_check:
        return _contract(
            signals,
            kind="chat",
            capabilities=["conversation"],
            acceptance_checks=["先给方案、边界或判断，不进入代码执行"],
            reason="user is asking for a plan/advice/design stage before implementation",
        )

    if _looks_like_git_status_or_commit_advice(raw):
        return _contract(
            signals,
            kind="local_work",
            capabilities=["git_status"],
            requires_tools=True,
            acceptance_checks=["读取真实 git status/diff 后回答", "不自动提交未确认改动"],
            preferred_tools=["shell_readonly"],
            reason="user is asking for repository status or commit-scope advice",
        )

    if (
        _looks_like_assistant_feedback(raw)
        and not _asks_to_locate_reply_source(raw)
        and not signals.wants_research
        and not signals.wants_weather
        and not signals.wants_browser
        and not signals.wants_memory_search
        and not signals.wants_system_status
        and not signals.wants_code_mutation
        and not signals.wants_explicit_local_read
        and not signals.wants_project_check
        and not _LOCAL_FILE_PATH_RE.search(raw)
    ):
        return _contract(
            signals,
            kind="chat",
            capabilities=["conversation"],
            acceptance_checks=["直接回应用户对助手回复、体验或工作方式的反馈"],
            reason="user is giving feedback about assistant behavior, not requesting execution",
        )

    draft = TaskContractDraft()

    # Pasted logs/code/content can often be answered directly.  This
    # prevents "the user gave me the data, I still searched the repo"
    # loops.  Explicit edit/run/open requests below can still override.
    if signals.has_pasted_data and not _asks_to_mutate_or_open(raw):
        return _contract(
            signals,
            kind="analysis",
            capabilities=["analyze_provided_context"],
            acceptance_checks=["直接基于用户粘贴内容回答，不先调用工具"],
            reason="user supplied analyzable data in the message",
        )

    _apply_signal_rules(signals, draft)

    if signals.wants_code and not signals.wants_explicit_local_read:
        _apply_code_work(draft, signals)

    if signals.wants_artifact or signals.wants_local_file or signals.wants_explicit_local_read:
        _apply_local_work(draft, signals)

    if signals.has_action and draft.kind == "chat" and not _looks_like_temporal_small_talk(raw):
        _apply_generic_action(draft)

    if draft.is_empty():
        _apply_conversation(draft)

    return _contract_from_draft(signals, draft)


def _has_action(text: str) -> bool:
    if any(word in text for word in _ACTION_WORDS_CN):
        return True
    if _ACTION_WORDS_CN_RE.search(text or ""):
        return True
    return _ACTION_WORDS_EN_RE.search(text or "") is not None


def _looks_like_capability_question(text: str) -> bool:
    raw = text or ""
    return _has_compact_marker(raw, (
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
    )) or _has_lowered_marker(raw, (
        "what can you do",
        "your capabilities",
        "what can you help me",
        "can you modify your own source",
        "can you self modify",
    ))


def _looks_like_reference_agent_request(text: str) -> bool:
    if not _has_lowered_marker(text, _REFERENCE_AGENT_MARKERS):
        return False
    if _LOCAL_FILE_PATH_RE.search(text or ""):
        return False
    return True


def _looks_like_product_architecture_opinion(text: str) -> bool:
    raw = text or ""
    if _LOCAL_FILE_PATH_RE.search(raw):
        return False
    if _asks_to_mutate_code(raw) or _has_action(raw):
        return False
    product_surface = _has_any_marker(raw, (
        "前端", "后端", "cli", "本地工作助手", "桌面程序",
        "程序", "产品形态", "架构", "入口", "adapter", "desktop",
    ))
    opinion_shape = _has_any_marker(raw, (
        "应该", "对吧", "是不是", "我感觉", "我觉得", "考虑",
        "方向", "形态", "更方便", "更合理",
    ))
    return product_surface and opinion_shape


def _looks_like_thread_coordination_notice(text: str) -> bool:
    raw = text or ""
    if _LOCAL_FILE_PATH_RE.search(raw):
        return False
    if _asks_for_project_check(raw) or _asks_to_mutate_code(raw):
        name_notice = _has_any_marker(raw, (
            "会话名称", "线程名称", "名称是", "名字是", "叫",
        ))
        if not name_notice:
            return False
    coordination_surface = _has_any_marker(raw, (
        "另一个会话", "那个会话", "并行会话", "同时在工作",
        "会话名称", "线程名称", "thread", "codex_delegation",
    ))
    coordination_shape = _has_any_marker(raw, (
        "名称是", "叫", "在做", "正在", "沟通", "不妨沟通",
        "边界", "冲突", "避开", "负责",
    ))
    return coordination_surface and coordination_shape


def _looks_like_assistant_feedback(text: str) -> bool:
    raw = text or ""
    assistant_surface = _has_any_marker(raw, (
        "你这回复", "你刚才回复", "你的回复", "你回复", "这回复", "这个回复",
        "回复全都", "答非所问", "驴唇不对马嘴", "普通聊天", "聊天都",
        "工作搭子", "工作达子", "你被设计", "你的设计", "你这个设计",
        "让你处理", "结果你", "你越修",
        "your reply", "your answer", "your design", "assistant", "agent",
    ))
    feedback_shape = _has_any_marker(raw, (
        "不对", "正常吗", "离谱", "奇怪", "弱智", "不好", "无语", "烦", "问题",
        "合理吗", "合不合理", "解决问题", "不像", "不是一个", "打补丁",
        "小补丁", "找源头", "乱改", "项目膨胀", "越修越大", "证据", "原文", "收起来", "wrong",
        "bad", "weird", "reasonable",
    ))
    return assistant_surface and feedback_shape


def _looks_like_planning_or_advice_only(text: str) -> bool:
    raw = text or ""
    explicit_no_code = _has_any_marker(raw, (
        "先别写代码", "先不要写代码", "暂时别写代码", "暂时不要写代码",
        "先不写代码", "不要直接写代码", "别直接写代码",
        "先定方案", "先定设计", "先设计方案", "确认方案后",
        "do not write code yet", "don't write code yet",
    ))
    planning_surface = _has_any_marker(raw, (
        "方案", "建议", "执行建议", "设计方案", "整体设计", "完整设计",
        "架构方案", "边界审计", "保留/删除/重构清单", "下一步怎么",
        "下一步到底", "整体分析", "系统架构师", "怎么优化",
        "如何优化", "有必要吗", "继续的必要", "plan", "proposal",
        "advice", "design", "architecture plan",
    ))
    asks_for_implementation = _has_any_marker(raw, (
        "直接改", "开始改", "现在改", "执行清理", "执行改造", "动手改",
        "提交", "生成到桌面", "保存到桌面", "写入文件", "保存成",
        "implement now", "apply the change", "make the change",
    ))
    wants_file_artifact = (
        not explicit_no_code
        and (_has_any_marker(raw, ("桌面", "保存", "生成", "写入", "导出"))
             or bool(_LOCAL_FILE_PATH_RE.search(raw)))
    )
    if asks_for_implementation or wants_file_artifact:
        return False
    return explicit_no_code or planning_surface


def _looks_like_git_status_or_commit_advice(text: str) -> bool:
    return _has_any_marker(text, (
        "git状态", "gitstatus", "代码状态", "当前代码状态", "现在代码状态",
        "仓库状态", "工作区状态", "看下git", "看看git", "看一下git",
        "看下代码状态", "看看代码状态", "看一下代码状态",
        "是否需要提交", "需不需要提交", "需要提交吗", "要不要提交",
        "该提交吗", "可以提交吗", "代码是否需要提交",
        "提交一次", "提交当前改动", "提交当前修改", "提交这些改动",
        "帮我提交一次", "帮我提交", "做一次提交",
    ))


def _has_project_code_target(text: str) -> bool:
    raw = text or ""
    if bool(_CODE_TARGET_RE.search(raw)):
        return True
    return _has_compact_marker(raw, (
        "代码", "源码", "代码库", "项目", "仓库", "前端", "后端", "接口",
        "组件", "页面", "路由", "测试", "单测", "构建", "修复", "重构",
        "实现", "网页", "界面", "小游戏", "脚本", "应用", "工具", "app", "ui",
        "静态意图",
    ))


def _wants_tool_backed_research(text: str) -> bool:
    raw = text or ""
    if _has_any_marker(raw, _RESEARCH_MARKERS):
        return True
    has_time = _has_any_marker(raw, _CURRENT_TIME_MARKERS)
    has_external_fact = _has_any_marker(raw, _EXTERNAL_FACT_MARKERS)
    return has_time and has_external_fact


def _looks_like_temporal_small_talk(text: str) -> bool:
    has_time = _has_any_marker(text, _CURRENT_TIME_MARKERS)
    has_soft_question = _has_any_marker(text, (
        "怎么样", "如何", "状态怎么样", "还好吗", "咋样", "how are", "how is it going",
    ))
    has_concrete_target = (
        _collect_marker_signals(text)["wants_weather"]
        or _wants_tool_backed_research(text)
        or _has_project_code_target(text)
        or bool(_LOCAL_FILE_PATH_RE.search(text or ""))
    )
    return has_time and has_soft_question and not has_concrete_target


def _looks_like_chat_surface_code_target(text: str) -> bool:
    raw = text or ""
    surface_hit = _has_any_marker(raw, (
        "聊天", "对话", "回复", "工作搭子", "工作达子", "chat", "message",
    ))
    if not surface_hit:
        return False
    mutation_or_project_hit = _has_any_marker(raw, (
        "优化", "改进", "改造", "更改", "修改", "修复", "调整", "重构",
        "清理", "删掉", "删除", "收紧", "代码", "源码", "项目", "前端",
        "后端", "界面", "页面", "ui", "webui", "web ui", "源头", "定位",
        "文件名", "哪个文件", "导致", "僵硬", "生硬", "答非所问",
    ))
    return mutation_or_project_hit


def _has_pasted_data(text: str) -> bool:
    if not text:
        return False
    if _has_lowered_marker(text, _PASTED_DATA_MARKERS):
        return True
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) >= 6 and len(text) > 500:
        return True
    return False


def _asks_to_mutate_or_open(text: str) -> bool:
    return _has_compact_marker(text, (
        "修改", "修复", "写入", "保存", "删除", "运行", "执行",
        "打开", "安装", "配置", "提交", "生成", "创建", "改一下",
    ))


def _asks_to_mutate_code(text: str) -> bool:
    if _asks_for_project_check(text):
        # Pure verification/check requests should not require a source diff.
        return False
    if _has_compact_marker(text, _CODE_MUTATION_MARKERS_CN):
        return True
    return _CODE_MUTATION_MARKERS_EN_RE.search(text or "") is not None


def _asks_to_clean_static_intents(text: str) -> bool:
    raw = text or ""
    static_intent = _has_any_marker(raw, (
        "静态意图", "意图路由", "static intent", "deterministic intent",
    ))
    cleanup = _has_any_marker(raw, (
        "清理", "收敛", "删除", "删掉", "减少", "去掉", "移除",
        "cleanup", "prune", "remove",
    ))
    return static_intent and cleanup


def _asks_for_project_check(text: str) -> bool:
    return extract_project_check_request(text) is not None


def _asks_to_locate_reply_source(text: str) -> bool:
    reply_surface = _has_any_marker(text, (
        "回复", "对话", "聊天", "答复", "答非所问", "工作搭子", "工作达子",
        "reply", "chat", "message",
    ))
    source_request = _has_any_marker(text, (
        "源头", "定位", "导致", "找导致", "找一下导致", "最可能的文件",
        "文件名", "哪个文件", "root cause", "source file",
    ))
    return reply_surface and source_request


def _asks_for_failure_reflection(text: str) -> bool:
    reflection = _has_any_marker(text, (
        "反思", "复盘", "总结失败", "reflect", "retrospect", "postmortem",
    ))
    failure = _has_any_marker(text, (
        "失败", "错", "问题", "最近一次", "上一次", "last failure", "recent failure",
    ))
    return reflection and failure


def _asks_to_search_conversation_history(text: str) -> bool:
    raw = text or ""
    if _has_any_marker(raw, ("我让你", "不是让你", "了吗", "吗？", "吗?")):
        return False
    history_surface = _has_any_marker(raw, (
        "其他会话", "之前会话", "历史会话", "上个会话", "另一个会话",
        "聊天记录", "对话记录", "会话里面", "会话里", "记录里",
        "past conversation", "chat history", "previous session",
    ))
    search_shape = _has_any_marker(raw, (
        "找", "找找", "查", "搜索", "翻", "翻一下", "看下", "看看",
        "提到", "说过", "记得", "search", "find", "look up",
    ))
    return history_surface and search_shape


def _asks_to_read_local_file(text: str) -> bool:
    raw = text or ""
    read_marker = _has_any_marker(raw, (
        "看下", "看看", "看一下", "读取", "读一下", "阅读", "总结", "分析",
        "read", "show", "inspect", "explain", "summarize",
    ))
    if not read_marker or not _LOCAL_FILE_PATH_RE.search(raw):
        return False
    return not _asks_to_mutate_code(raw)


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
