import asyncio

from backend.core.agent_types import Phase
from backend.core.bounded_execution import (
    bounded_plan_executor_intents,
    bounded_plan_executor_kinds,
    run_bounded_plan,
)
from backend.core.commander import Commander, DETERMINISTIC_INTENTS
from backend.core.desktop_docs import run_desktop_doc_assessment
from backend.core.direct_turns import (
    direct_turn_intents,
    format_browser_action_reply,
    format_direct_shell_reply,
    format_local_doc_reply,
)
from backend.core.intent_router import TaskPlan, is_gateway_restart_request
from backend.core.llm_loop_round import LLMCallFailedError
from backend.core.llm.router import _local_fallback as router_local_fallback
from backend.core import prompting as prompt_builder
from backend.core.response_formatting import (
    fallback_reply_from_conversation,
    format_llm_failure_reply,
    summarize_tool_result,
)
from backend.core.task_interpreter import infer_task_contract
from backend.core.deterministic_replies import gateway_restart_reply


class _Memory:
    def __init__(self):
        self.nodes = []

    def add_node(self, **kwargs):
        self.nodes.append(kwargs)

    def search(self, *args, **kwargs):
        return []

    def list_recent(self, *args, **kwargs):
        return []


class _ReadDispatcher:
    def __init__(self, *, ok=True, content="hello from file"):
        self.ok = ok
        self.content = content
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "filesystem_read"
        if not self.ok:
            return {
                "ok": False,
                "tool": name,
                "result": {"ok": False, "error": "file not found"},
            }
        return {"ok": True, "tool": name, "result": self.content}



def test_system_prompt_filters_adapter_failure_memories():
    prompt = prompt_builder.build_system_prompt(
        [
            {
                "summary": "系统上下文：旧的内部提示",
                "content": "当前 LLM 不可用，原因：No module named 'src'",
            },
            {
                "summary": "我还是在本地兜底模式运行中",
                "content": "模型服务暂时没有连上",
            },
            {"summary": "用户喜欢简洁回答", "content": "用户喜欢简洁回答"},
        ]
    )

    assert "用户喜欢简洁回答" in prompt
    assert "系统上下文：" not in prompt
    assert "No module named 'src'" not in prompt
    assert "本地兜底" not in prompt


def test_router_local_fallback_matches_work_partner_tone():
    reply = router_local_fallback("你好", "connection refused")

    assert "模型服务暂时" not in reply
    assert "connection refused" not in reply.lower()
    assert "假装" in reply
    assert "本地项目" in reply


def test_router_local_fallback_for_task_avoids_model_reply_scaffold():
    reply = router_local_fallback("分析 commander.py", "connection refused")

    assert "这轮没拿到模型回复" not in reply
    assert "模型未生成" not in reply
    assert "本地检查" in reply
    assert "阻塞点" in reply


def test_llm_failure_reply_hides_provider_model_internals():
    reply = format_llm_failure_reply("auth", "Provider minimax model MiniMax-M3 returned 401")

    assert "密钥认证没通过" in reply
    assert "LLM_API_KEY" in reply
    assert "智能服务没接上" in reply
    assert "模型这边卡住了" not in reply
    assert "minimax" not in reply.lower()
    assert "MiniMax-M3" not in reply
    assert "Provider" not in reply


def test_direct_chat_llm_failure_uses_structured_reason():
    async def _failed_llm(**kwargs):
        raise LLMCallFailedError(
            "LLM router error: all providers failed: [minimax] Server error for https://api.example.test",
            reason="server_error",
        )

    commander = Commander(dispatcher=None, memory=None, logger=None, llm_completer=_failed_llm)

    result = asyncio.run(commander._run_chat_turn("我很无语，你知道吗", ""))

    assert result.calls == 1
    assert "临时故障" in result.reply
    assert "minimax" not in result.reply.lower()
    assert "provider" not in result.reply.lower()
    assert "http" not in result.reply.lower()
    assert "LLM router" not in result.reply


def test_direct_chat_retries_transient_empty_llm_once():
    attempts = {"count": 0}

    async def _flaky_llm(**kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise LLMCallFailedError("LLM returned empty content", reason="")
        return "这次我直接给当前判断。"

    commander = Commander(dispatcher=None, memory=None, logger=None, llm_completer=_flaky_llm)

    result = asyncio.run(commander._run_chat_turn("我很无语，你知道吗", ""))

    assert attempts["count"] == 2
    assert result.calls == 1
    assert result.reply == "这次我直接给当前判断。"


def test_direct_chat_does_not_retry_auth_failure():
    attempts = {"count": 0}

    async def _failed_llm(**kwargs):
        attempts["count"] += 1
        raise LLMCallFailedError("bad key", reason="auth")

    commander = Commander(dispatcher=None, memory=None, logger=None, llm_completer=_failed_llm)

    result = asyncio.run(commander._run_chat_turn("我很无语，你知道吗", ""))

    assert attempts["count"] == 1
    assert "密钥认证没通过" in result.reply


def test_direct_chat_uses_tighter_llm_sampling_than_tool_loop():
    seen: dict[str, object] = {}

    async def _plain_llm(**kwargs):
        seen.update(kwargs)
        return "我按普通对话收住。"

    commander = Commander(dispatcher=None, memory=None, logger=None, llm_completer=_plain_llm)

    result = asyncio.run(commander._run_chat_turn("我很无语，你知道吗", ""))

    assert result.reply == "我按普通对话收住。"
    assert seen["temperature"] == 0.1
    assert seen["max_tokens"] == 700
    assert seen["history"][0]["role"] == "user"
    assert "本地优先工作搭子" in seen["system"]


def test_code_engineer_gets_longer_tool_timeout_than_regular_tools():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    assert commander._tool_timeout_seconds("code_engineer") == 180.0
    assert commander._tool_timeout_seconds("shell_readonly") == commander.config.tool_timeout_seconds


def test_self_capability_question_stays_model_chat_not_static_task():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("你能修改自己的源码吗")

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_help_me_capability_question_stays_model_chat():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("你能帮我干什么？请给我能直接复制发送的例子。")

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_pronoun_optimization_request_does_not_guess_project_files():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("我让你优化他")

    assert plan.intent == "general_task"
    assert plan.tool is None
    assert plan.args["objective"] == "我让你优化他"


def test_reference_gap_question_stays_model_chat():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("参照 OpenClaw、Hermes、OpenHuman，还有哪些功能不具备")

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_reference_agent_connect_does_not_route_to_external_control():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("把我本地的 OpenClaw、Hermes、OpenHuman 接入 lengxiaobei")

    assert plan.intent == "chat"
    assert plan.tool is None


def test_reference_agent_assignment_enters_llm_loop():
    """Reference agent tasks enter the LLM loop — the model decides what tools to use."""
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("让 Hermes 反思最近失败的技能生成任务")

    assert plan.intent == "chat"
    assert plan.tool is None


def test_reference_agent_message_enters_llm_loop():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("让 Hermes 反思最近失败的技能生成任务")

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_artifact_request_does_not_depend_on_microtask_runner():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("帮我做一个番茄钟网页工具")

    assert not hasattr(commander, "task_runner")
    assert plan.intent == "local_html_artifact"
    assert plan.args["kind"] == "pomodoro"
    assert plan.args["path"].endswith("/index.html")


def test_open_after_artifact_request_uses_direct_local_artifact():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("给我做一个贪吃蛇小游戏，做好之后打开，我要玩")

    assert plan.intent == "local_html_artifact"
    assert plan.args["kind"] == "snake"
    assert plan.args["open_after_create"] is True
    assert plan.args["path"].endswith("/index.html")


def test_save_to_desktop_html_request_uses_direct_local_artifact():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("帮我做一个番茄钟网页工具，保存到桌面")

    assert plan.intent == "local_html_artifact"
    assert plan.args["kind"] == "pomodoro"
    assert plan.args["open_after_create"] is False
    assert plan.args["path"].endswith("/Desktop/lengxiaobei-artifacts/番茄钟网页工具/index.html")


def test_save_to_desktop_markdown_request_uses_direct_local_artifact():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("帮我写一份冷小北优化计划文档，保存到桌面")

    assert plan.intent == "local_markdown_artifact"
    assert plan.args["kind"] == "markdown"
    assert plan.args["path"].endswith("/Desktop/lengxiaobei-artifacts/冷小北优化计划文档/冷小北优化计划文档.md")


def test_desktop_doc_assessment_request_routes_without_llm(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("我让你看桌面上的文档对冷小北优化有没有用")

    assert plan.intent == "desktop_doc_assessment"
    assert plan.tool is None
    assert plan.args["root"].endswith("Desktop")
    assert plan.args["limit"] == 6


def test_explicit_local_file_read_routes_without_llm():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("看下 backend/core/commander.py")

    assert plan.intent == "local_file_read"
    assert plan.tool == "filesystem_read"
    assert plan.args["path"] == "backend/core/commander.py"
    assert plan.args["label"] == "commander.py"


def test_explicit_desktop_file_read_beats_plain_desktop_assessment(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("看下桌面上的 冷小北优化方案.md")

    assert plan.intent == "local_file_read"
    assert plan.tool == "filesystem_read"
    assert plan.args["path"].endswith("/Desktop/冷小北优化方案.md")
    assert plan.args["label"] == "冷小北优化方案.md"


def test_local_file_read_executes_and_closes_loop():
    dispatcher = _ReadDispatcher(content="# Commander\n\nroute details")
    commander = Commander(dispatcher=dispatcher, memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/commander.py", include_debug=True))

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert dispatcher.calls == [("filesystem_read", {"path": "backend/core/commander.py"})]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["files_read"] == ["backend/core/commander.py"]
    assert result["task_run"]["presentation"]["headline"] == "文件已读取"
    assert "这是「commander.py」的内容" in result["text"]
    assert "route details" in result["text"]


def test_local_file_read_summarizes_when_user_asks_what_it_does():
    content = '''"""Unified commander — the single conversation handler."""

from backend.core.bounded_execution import run_bounded_plan

class Commander:
    async def handle_message(self, text):
        return await run_bounded_plan(text=text)
'''
    dispatcher = _ReadDispatcher(content=content)
    commander = Commander(dispatcher=dispatcher, memory=_Memory(), logger=None)

    result = asyncio.run(
        commander.handle_message("看下 backend/core/commander.py，告诉我它主要负责什么", include_debug=True)
    )

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert "主要负责" in result["text"]
    assert "对话总入口" in result["text"]
    assert "意图路由" in result["text"]
    assert "文件开头说明" not in result["text"]
    assert "Unified commander" not in result["text"]
    assert "这是「commander.py」的内容" not in result["text"]
    assert "from backend.core.bounded_execution" not in result["text"]


def test_local_file_read_failure_is_blocked_not_fake_success():
    dispatcher = _ReadDispatcher(ok=False)
    commander = Commander(dispatcher=dispatcher, memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/missing.py", include_debug=True))

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_run"]["presentation"]["headline"] == "文件没读到"
    assert "读「missing.py」没成功" in result["text"]
    assert "file not found" in result["text"]
    assert "卡点：需要一个真实可读路径" in result["text"]
    assert "可以继续" not in result["text"]


def test_local_file_read_none_result_is_blocked_not_completed():
    class _NoneReadDispatcher:
        async def dispatch(self, name, args):
            assert name == "filesystem_read"
            return None

    commander = Commander(dispatcher=_NoneReadDispatcher(), memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/not_exists.py", include_debug=True))

    assert result["plan"]["intent"] == "local_file_read"
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_run"]["presentation"]["headline"] == "文件没读到"
    assert "not_exists.py" in result["text"]
    assert "文件不存在或不可读" in result["text"]
    assert "NoneType" not in result["text"]


def test_local_file_read_wrapped_none_result_is_blocked_not_completed():
    class _WrappedNoneReadDispatcher:
        async def dispatch(self, name, args):
            assert name == "filesystem_read"
            return {"ok": True, "tool": name, "result": None}

    commander = Commander(dispatcher=_WrappedNoneReadDispatcher(), memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/not_exists.py", include_debug=True))

    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_run"]["presentation"]["headline"] == "文件没读到"
    assert "文件不存在或不可读" in result["text"]
    assert "NoneType" not in result["text"]


def test_local_file_read_top_level_error_is_blocked_not_completed():
    class _TopLevelErrorReadDispatcher:
        async def dispatch(self, name, args):
            assert name == "filesystem_read"
            return {
                "ok": False,
                "tool": name,
                "result": None,
                "error": "No such file or directory",
            }

    commander = Commander(dispatcher=_TopLevelErrorReadDispatcher(), memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/not_exists.py", include_debug=True))

    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_run"]["presentation"]["headline"] == "文件没读到"
    assert "文件不存在或不可读" in result["text"]
    assert "No such file or directory" not in result["text"]
    assert "NoneType" not in result["text"]


def test_local_file_read_bad_tool_shape_is_user_readable():
    reply = format_local_doc_reply(
        "看下 x.md",
        "x.md",
        "x.md",
        "not a dict",  # type: ignore[arg-type]
    )

    assert "读「x.md」没成功" in reply
    assert "返回结果非 dict" not in reply
    assert "文件工具返回格式异常" in reply


def test_direct_shell_tool_error_is_user_readable():
    reply = format_direct_shell_reply(
        "pwd",
        {"ok": False, "error": "permission denied"},
    )

    assert "这条命令没发出去" in reply
    assert "permission denied" in reply
    assert "错误：" not in reply


def test_browser_action_success_points_to_page_not_processing_record():
    reply = format_browser_action_reply(
        "browser_open",
        {"url": "https://example.com"},
        {"ok": True, "result": {"url": "https://example.com"}},
    )

    assert "浏览器打开已执行" in reply
    assert "https://example.com" in reply
    assert "直接打开上面的页面地址" in reply
    assert "处理记录" not in reply


def test_desktop_doc_assessment_reads_and_scores_documents(tmp_path):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    useful = desktop / "冷小北优化方案.md"
    useful.write_text(
        "# 冷小北优化方案\n\n"
        "目标是让 lengxiaobei 具备第二大脑和桌面智能体能力。\n"
        "下一步拆成明确修复任务，必须有 pytest、smoke 验证和前端可见入口。\n"
        "还要清理无用代码，避免 autonomy stalled 空转。\n",
        encoding="utf-8",
    )
    background = desktop / "普通备忘.txt"
    background.write_text("今天买菜，顺手记录一下。", encoding="utf-8")
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    plan = commander._plan("我让你看桌面上的文档对冷小北优化有没有用")
    plan.args["root"] = str(desktop)

    reply, tool_calls, observations = asyncio.run(run_desktop_doc_assessment(
        "我让你看桌面上的文档对冷小北优化有没有用",
        plan.args,
    ))

    assert "我看了桌面上的 2 份可读文档" in reply
    assert "冷小北优化方案.md" in reply
    assert "判断：高" in reply
    assert "普通备忘.txt" in reply
    assert "下一步建议" in reply
    assert [call["name"] for call in tool_calls].count("filesystem_read") == 2
    assert observations[0]["tool"] == "desktop_doc_scan"


def test_desktop_doc_assessment_does_not_fake_binary_reads(tmp_path):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    (desktop / "方案.docx").write_bytes(b"not really a docx")
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    plan = commander._plan("看下桌面上的文档对你有用没有")
    plan.args["root"] = str(desktop)

    reply, tool_calls, observations = asyncio.run(run_desktop_doc_assessment(
        "看下桌面上的文档对你有用没有",
        plan.args,
    ))

    assert "没有找到可直接读取" in reply
    assert "不会假装看过 PDF/DOCX" in reply
    assert "方案.docx" not in reply or "暂不支持" in reply
    assert tool_calls[0]["name"] == "desktop_doc_scan"
    assert observations[0]["result"]["count"] == 0


def test_artifact_request_keeps_legacy_local_route_without_runner():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("帮我做一个番茄钟网页工具")

    assert plan.intent == "local_html_artifact"


def test_user_tool_queries_enter_foreground_task_loop():
    """User-visible tool queries are foreground tasks; internal tools stay hidden."""
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("搜索记忆：联网能力")
    assert plan.intent == "general_task"
    assert plan.tool is None
    assert plan.args["capabilities"] == ["memory_search"]

    plan = commander._plan("查一下系统状态")
    assert plan.intent == "system_status"
    assert plan.tool == "system_status"

    for text in ("反思最近一次失败", "看看现在有什么技能"):
        plan = commander._plan(text)
        assert plan.intent == "general_task"
        assert plan.tool is None


def test_plain_chat_enters_llm_loop():
    """chat intent should NOT be deterministic — it enters the LLM loop."""
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    plan = commander._plan("随便聊点技术")

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_plain_chat_prompt_does_not_inject_execution_scaffold():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("随便聊点技术")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "## 回复方式" in prompt
    assert "普通对话" in prompt
    assert "回答完就停" in prompt
    assert "如果你想/要不要" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt
    assert "playbook" not in prompt.lower()


def test_plain_chat_system_prompt_uses_lean_stable_tier():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("随便聊点技术")

    prompt = commander._build_agent_system_prompt([], task_contract=contract)

    assert "这轮不需要工具执行" in prompt
    assert "工具调用格式" not in prompt
    assert "用户消息本身就是数据" not in prompt
    assert "## 本轮任务契约" not in prompt
    assert "要不要/如果你想" not in prompt
    assert "你现在有啥要处理的" not in prompt
    assert "没有实际工具结果时" in prompt
    assert "未提交改动" in prompt


def test_code_work_system_prompt_keeps_tool_stable_tier():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("修复 backend/core/commander.py 里的工具调用问题")

    prompt = commander._build_agent_system_prompt([], task_contract=contract)

    assert "工具调用格式" in prompt
    assert "用户消息本身就是数据" in prompt
    assert "## 本轮任务契约" in prompt


def test_plain_chat_prompt_keeps_evidence_packaging_out_of_normal_chat():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("你把原文收起来做什么")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert contract.capabilities == ["conversation"]
    assert "普通聊天不摊证据、原文、资料或执行记录" in prompt
    assert "最新资讯或可验证事实" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt


def test_plain_chat_prompt_does_not_probe_user_emotion():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("我很无语，你知道吗")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert contract.capabilities == ["conversation"]
    assert "先接住情绪" in prompt
    assert "回答完就停" in prompt
    assert "不要用“如果你想/要不要/我可以现在动手”" in prompt
    assert "## 当前阶段" not in prompt


def test_plain_chat_prompt_handles_reply_quality_feedback():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("回复全都驴唇不对马嘴")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert contract.capabilities == ["conversation"]
    assert "用户指出回复差" in prompt
    assert "先承认错位" in prompt
    assert "不把责任推回用户" in prompt
    assert "输出最多两句" not in prompt
    assert "## 当前阶段" not in prompt


def test_assistant_design_question_uses_plain_chat_prompt():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("你感觉你被设计的合理吗")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert contract.capabilities == ["conversation"]
    assert "直接接话" in prompt
    assert "像靠谱工作搭子一样给判断或回应" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt


def test_assistant_design_question_prompt_skips_recall_noise():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("你感觉你被设计的合理吗")

    prompt = commander._build_volatile_prompt(
        [{"metadata": {"role": "user"}, "content": "你已经问了第五遍"}],
        task_contract=contract,
    )

    assert "你已经问了第五遍" not in prompt


def test_plain_chat_prompt_skips_recall_noise():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("我需要的是一个可以帮我解决问题的工作搭子")

    prompt = commander._build_volatile_prompt(
        [
            {
                "metadata": {"role": "assistant"},
                "content": "git status 显示 D frontend/src/components/Chat/TaskEvidencePanel.tsx",
            }
        ],
        task_contract=contract,
    )

    assert "TaskEvidencePanel" not in prompt
    assert "相关记忆" not in prompt


def test_assistant_work_style_feedback_uses_plain_chat_prompt():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("别打补丁了有问题找源头")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert contract.capabilities == ["conversation"]
    assert "打补丁没意义" in prompt
    assert "像工作搭子" in prompt
    assert "不辩解系统机制" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt


def test_analysis_prompt_does_not_inject_execution_scaffold_for_pasted_content():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("看看这个报错：\nTraceback: boom")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "用户消息本身就是要分析的材料" in prompt
    assert "能从现有内容判断什么" in prompt
    assert "不要索要更多材料" in prompt
    assert "补上下文" in prompt
    assert "列选项让用户选方向" in prompt
    assert "嘲讽材料太少" in prompt
    assert "玩梗" in prompt
    assert "猜一串无依据" in prompt
    assert "不要给“定位建议/下一步建议”" in prompt
    assert "不要让用户把完整 traceback" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt


def test_ping_stays_model_chat_not_static_reply():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    plan = commander._plan("ping")

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_reply_quality_feedback_stays_plain_chat_without_static_template():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    text = "我很无语，你回复全都驴唇不对马嘴"
    plan = commander._plan(text)
    contract = infer_task_contract(text)

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS
    assert contract.kind == "chat"
    assert contract.requires_tools is False


def test_terminal_interaction_clarification_stays_model_chat():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan(
        "我说的是交互",
        session_context="[user] 你现在能控制本地终端了吗\n[assistant] 可以执行 shell 命令",
    )

    assert plan.intent == "chat"
    assert plan.intent not in DETERMINISTIC_INTENTS


def test_gateway_restart_request_is_deterministic():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("重启下网关")
    reply = gateway_restart_reply()

    assert plan.intent == "gateway_restart"
    assert plan.tool is None
    assert is_gateway_restart_request("重启下网关", "重启下网关") is True
    assert "/Users/panhao/projects/lengxiaobei" in reply
    assert "/home/xpz" not in reply


def test_unanchored_continue_stops_without_tools_or_llm():
    async def unused_llm(**kwargs):
        raise AssertionError("unanchored continue should not call the LLM")

    commander = Commander(
        dispatcher=None,
        memory=_Memory(),
        logger=None,
        llm_completer=unused_llm,
    )

    result = asyncio.run(commander.handle_message("继续改造吧", include_debug=True))

    assert result["plan"]["intent"] == "unanchored_continue"
    assert result["text"] == "这句缺少可继续的对象。我不能在没有上文锚点时乱跑本地工具。"
    assert result["tool_calls"] == []
    assert result["task_run"] is None


def test_bounded_deterministic_intent_does_not_need_commander_object():
    plan = TaskPlan(
        "gateway_restart",
        None,
        {},
        "用户要求重启 lengxiaobei 后端网关",
    )

    async def unused_execute_tool(name, args):
        raise AssertionError("deterministic intent should not call tools")

    async def unused_llm_loop(*args, **kwargs):
        raise AssertionError("deterministic intent should not enter LLM loop")

    result = asyncio.run(run_bounded_plan(
        text="重启下网关",
        plan=plan,
        session_context="",
        execute_tool=unused_execute_tool,
        run_llm_loop=unused_llm_loop,
    ))

    assert result is not None
    assert "Web 网关进程" in result.reply
    assert result.tool_calls == []
    assert result.tool_observations == []


def test_generic_local_html_artifact_enters_tool_loop_not_fake_template():
    plan = TaskPlan(
        "local_html_artifact",
        None,
        {
            "title": "2048 小游戏",
            "kind": "generic",
            "path": "/tmp/lxb/2048/index.html",
            "open_after_create": False,
            "install_desktop_entry": False,
        },
        "用户请求生成可打开的本地 HTML 产物",
    )
    seen = {}

    async def unused_execute_tool(name, args):
        raise AssertionError("generic artifacts must be generated by the tool loop")

    async def fake_llm_loop(text, recall, channel, session_context, **kwargs):
        seen["text"] = text
        seen["recall"] = recall
        seen["channel"] = channel
        seen["session_context"] = session_context
        seen["task_contract"] = kwargs.get("task_contract")
        return (
            "已生成 2048 小游戏。",
            [{"name": "filesystem_write", "args": {"path": "/tmp/lxb/2048/index.html"}}],
            2,
            "run-2048",
            [{"tool": "filesystem_write", "args": {"path": "/tmp/lxb/2048/index.html"}, "result": {"ok": True}}],
        )

    result = asyncio.run(run_bounded_plan(
        text="帮我做一个 2048 小游戏，保存到桌面",
        plan=plan,
        session_context="",
        execute_tool=unused_execute_tool,
        run_llm_loop=fake_llm_loop,
    ))

    assert result is not None
    assert result.reply == "已生成 2048 小游戏。"
    assert result.iterations == 2
    assert result.run_id == "run-2048"
    assert result.tool_calls[0]["name"] == "filesystem_write"
    assert "不属于内置模板" in seen["text"]
    assert "不要把需求降级成通用待办清单" in seen["text"]
    assert seen["task_contract"].kind == "code_work"


def test_bounded_plan_executor_registry_is_explicit():
    intents = bounded_plan_executor_intents()
    kinds = bounded_plan_executor_kinds()

    assert intents == {
        "desktop_doc_assessment",
        "local_html_artifact",
        "local_markdown_artifact",
        "open_recent_artifact",
        "install_recent_artifact",
        "remove_recent_artifact",
        "git_status",
        "project_check",
        "code_engineer_task",
        "split_small_task",
        "verify_previous_task",
        "fast_research",
    }
    assert set(kinds) == intents
    assert kinds["local_html_artifact"] == "local_artifact"
    assert kinds["split_small_task"] == "code_work"
    assert kinds["fast_research"] == "research"
    assert "chat" not in intents
    assert "general_task" not in intents


def test_fast_research_does_not_stream_task_progress():
    plan = TaskPlan("fast_research", None, {}, "用户要最新资讯摘要")
    contract = infer_task_contract("查一下今天最新 AI 资讯")

    assert contract.requires_tools is True
    assert Commander._should_stream_task_progress(plan, contract) is False


def test_weather_lookup_does_not_stream_task_progress():
    plan = TaskPlan(
        "general_task",
        None,
        {"capabilities": ["weather_lookup"]},
        "用户请求需要工具执行",
    )
    contract = infer_task_contract("今天北京天气怎么样")

    assert contract.requires_tools is True
    assert "weather_lookup" in contract.capabilities
    assert Commander._should_stream_task_progress(plan, contract) is False


def test_direct_turn_registry_is_explicit():
    intents = direct_turn_intents()

    assert intents == {
        "local_doc_lookup",
        "local_file_read",
        "direct_shell",
        "browser_action",
        "system_status",
    }
    assert "general_task" not in intents


def test_bounded_direct_turn_uses_injected_tool_executor():
    calls = []

    async def execute_tool(name, args):
        calls.append((name, args))
        return {
            "ok": True,
            "result": {
                "returncode": 0,
                "stdout": "hello\n",
                "stderr": "",
            },
        }

    async def unused_llm_loop(*args, **kwargs):
        raise AssertionError("direct turn should not enter LLM loop")

    plan = TaskPlan(
        "direct_shell",
        "shell_readonly",
        {"command": "echo hello", "timeout": 30},
        "用户明确要求运行本地命令",
    )

    result = asyncio.run(run_bounded_plan(
        text="运行 echo hello",
        plan=plan,
        session_context="",
        execute_tool=execute_tool,
        run_llm_loop=unused_llm_loop,
    ))

    assert result is not None
    assert calls == [("shell_readonly", {"command": "echo hello", "timeout": 30})]
    assert "跑完了" in result.reply
    assert result.tool_calls[0]["name"] == "shell_readonly"


def test_tool_call_markup_is_not_exposed():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        '好的<tool_call><function=shell_exec><parameter=command>echo bad</parameter></function></tool_call>',
        "执行一下",
    )

    assert "<tool_call>" not in reply
    assert "shell_exec" not in reply


def test_scaffold_sections_are_not_exposed():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "\n".join([
            "**理解：** 你想让我评价回复为什么不对。",
            "**计划：** 我先说明原因，再给你下一步。",
            "你说得对，这个回复答偏了。问题不在你，是我把普通聊天包装成了任务汇报。",
            "",
            "证据：",
            "- https://example.com/raw-source",
            "- 下方证据里还有原文",
        ]),
        "回复全都驴唇不对马嘴",
    )

    assert "你说得对" in reply
    assert "答偏" in reply
    assert "理解" not in reply
    assert "计划" not in reply
    assert "证据" not in reply
    assert "原文" not in reply
    assert "https://example.com" not in reply


def test_ungrounded_local_state_claims_are_removed_for_plain_chat():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "需要的。那 15 行删的是 EvidencePanel 的残留代码，跟当前分支目标一致，一次提交就行。\n\n"
        "我说话太啰嗦了，这点认。后面少铺垫，直接给方案。",
        "我需要的是一个可以帮我解决问题的工作搭子，不是一个回复都回复不好的聊天智能力",
    )

    assert "EvidencePanel" not in reply
    assert "提交" not in reply
    assert "太啰嗦" in reply

    repo_tail = commander._sanitize_assistant_reply(
        "你说得对，根子在静态意图。\n\n"
        "解决方向是减少预设意图，让模型根据上下文动态收敛。\n\n"
        "至于那个未提交的改动，是早先分支里带的，不属于你现在这个任务。要清掉吗？",
        "因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
    )

    assert "静态意图" in repo_tail
    assert "未提交" not in repo_tail
    assert "要清掉吗" not in repo_tail


def test_next_step_is_preserved_for_real_work_reply():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "定位到源头是 backend/core/prompting.py。下一步我可以继续改这块。",
        "别把问题推回给我。你现在直接去找导致回复僵硬的源头，找一个最可能的文件名。",
    )

    assert "下一步我可以继续改这块" in reply


def test_memory_search_summary_does_not_expose_embeddings():
    reply = summarize_tool_result(
        "搜索记忆",
        {
            "ok": True,
            "tool": "memory_search",
            "result": [
                {
                    "type": "conversation",
                    "summary": "你的联网能力现在能用吗",
                    "embedding": [0.1, 0.2],
                    "vector_backend": "hash",
                }
            ],
        },
    )

    assert "你的联网能力现在能用吗" in reply
    assert "embedding" not in reply
    assert "vector_backend" not in reply


def test_stable_prompt_keeps_memory_search_miss_from_punting_to_user():
    prompt = prompt_builder.build_stable_prompt("memory_search: 搜索记忆")

    assert "用户要求查其他会话、聊天记录或记忆时" in prompt
    assert "用 memory_search" in prompt
    assert "没命中就直接说检索过什么、没找到什么" in prompt
    assert "不让用户贴关键词、时间点或原文来补" in prompt


def test_tool_backed_final_reply_does_not_push_direction_choice_to_user():
    prompt = prompt_builder.build_stable_prompt("filesystem_read: 读文件")
    verify = prompt_builder.phase_guidance(Phase.VERIFY)

    assert "最终回复优先说结果、变更、验证和当前判断" in prompt
    assert "给你已经选定的一个最小动作" in prompt
    assert "不列方向让用户选" in prompt
    assert "不问用户往哪边走" in prompt
    assert "最终回复只讲结果、验证和当前判断" in verify
    assert "不让用户选方向" in verify


def test_no_llm_conversation_fallback_is_work_partner_tone():
    reply = fallback_reply_from_conversation([
        {"role": "user", "content": "帮我看项目状态"},
    ])

    assert "帮我看项目状态" in reply
    assert "当前无 LLM" not in reply
    assert "我先把请求接住" in reply


def test_no_llm_conversation_fallback_hides_direct_reply_guide():
    reply = fallback_reply_from_conversation([
        {
            "role": "user",
            "content": "我很无语，你知道吗\n\n【回应方式】不问背景，不要例子",
        },
    ])

    assert "我很无语" in reply
    assert "回应方式" not in reply
    assert "不问背景" not in reply


def test_no_llm_tool_result_fallback_does_not_fake_understanding():
    reply = fallback_reply_from_conversation([
        {"role": "user", "content": "查一下"},
        {"role": "tool", "content": "<tool_result name=\"x\">ok</tool_result>"},
    ])

    assert "已经有执行结果" in reply
    assert "还没把它整理成可靠结论" in reply
    assert "工具已经执行" not in reply
    assert "工具调用" not in reply
    assert "模型总结" not in reply
    assert "当前无 LLM" not in reply


def test_summarize_tool_failure_is_actionable_not_raw_error_label():
    reply = summarize_tool_result(
        "读取配置",
        {"ok": False, "error": "permission denied"},
    )

    assert "这步没执行成功" in reply
    assert "permission denied" in reply
    assert "执行失败" not in reply


def test_summarize_tool_result_avoids_processed_placeholder():
    reply = summarize_tool_result(
        "读取配置",
        {"ok": True, "result": "ok"},
    )

    assert "这步完成了" in reply
    assert "结果：ok" in reply
    assert "已处理：" not in reply
