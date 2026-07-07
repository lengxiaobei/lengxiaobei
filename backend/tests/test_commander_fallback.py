import asyncio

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
from backend.core.intent_router import TaskPlan
from backend.core.llm.router import _local_fallback as router_local_fallback
from backend.core import prompting as prompt_builder
from backend.core.response_formatting import (
    fallback_reply_from_conversation,
    format_llm_failure_reply,
    summarize_tool_result,
)
from backend.core.static_intents import is_gateway_restart_request
from backend.core.task_contract import infer_task_contract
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


def test_ui_optimization_request_resolves_project_files():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("我让你优化他")

    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert len(plan.args["target_files"]) <= 6
    assert "frontend/src/pages/ChatPage.tsx" in plan.args["target_files"]
    assert "frontend/src/components/Chat/MessageList.tsx" in plan.args["target_files"]
    assert "用户原话：我让你优化他" in plan.args["task"]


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

    result = asyncio.run(commander.handle_message("看下 backend/core/commander.py"))

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert dispatcher.calls == [("filesystem_read", {"path": "backend/core/commander.py"})]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["files_read"] == ["backend/core/commander.py"]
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
        commander.handle_message("看下 backend/core/commander.py，告诉我它主要负责什么")
    )

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert "主要负责" in result["text"]
    assert "对话总入口" in result["text"]
    assert "意图路由" in result["text"]
    assert "Unified commander" in result["text"]
    assert "这是「commander.py」的内容" not in result["text"]
    assert "from backend.core.bounded_execution" not in result["text"]


def test_local_file_read_failure_is_blocked_not_fake_success():
    dispatcher = _ReadDispatcher(ok=False)
    commander = Commander(dispatcher=dispatcher, memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/missing.py"))

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "blocked"
    assert "读「missing.py」没成功" in result["text"]
    assert "file not found" in result["text"]
    assert "可以继续" in result["text"]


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
        "下一步拆成 MicroTask，必须有 pytest、smoke 验证和前端可见入口。\n"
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
    assert plan.intent == "general_task"
    assert plan.tool is None
    assert plan.args["capabilities"] == ["system_status"]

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


def test_reply_packaging_complaint_prompt_rejects_defensive_evidence_talk():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("你把原文收起来做什么")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "普通聊天不该摊证据或收起原文" in prompt
    assert "不要解释" in prompt
    assert "为了避免编造" in prompt
    assert "不要承诺" in prompt
    assert "以后默认摊开/收起" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt


def test_emotional_frustration_prompt_does_not_probe_user():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("我很无语，你知道吗")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "先接住" in prompt
    assert "不追问" in prompt
    assert "不索要材料" in prompt
    assert "烦什么" in prompt
    assert "哪里无语" in prompt
    assert "碰上什么事" in prompt
    assert "不用任何问句收尾" in prompt
    assert "语气要稳" in prompt
    assert "想骂就骂" in prompt
    assert "怂恿发泄" in prompt
    assert "## 当前阶段" not in prompt


def test_reply_review_prompt_does_not_only_ask_for_material():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("回复全都驴唇不对马嘴")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "先承认" in prompt
    assert "方向性判断" in prompt
    assert "普通投诉不要索要原文" in prompt
    assert "只有用户明确要逐句判断" in prompt
    assert "不要只回" in prompt
    assert "哪句/贴出来" in prompt
    assert "不要反问收尾" in prompt
    assert "你没说清楚" in prompt
    assert "没看到原文所以猜不准" in prompt
    assert "你期望什么样" in prompt
    assert "下次把场景或上下文甩过来" in prompt
    assert "得看到原文" in prompt
    assert "一两句话甩过来" in prompt
    assert "你想聊的到底是什么" in prompt
    assert "你想往哪个方向调" in prompt
    assert "直接说哪里别扭" in prompt
    assert "甩一件具体事" in prompt
    assert "把那件事甩过来" in prompt
    assert "骂就完事了" in prompt
    assert "责任推回用户" in prompt
    assert "不要提系统提示" in prompt
    assert "## 当前阶段" not in prompt


def test_self_design_opinion_prompt_keeps_product_review_short():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("你感觉你被设计的合理吗")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "像产品体验评审一样回答" in prompt
    assert "不要展开系统提示" in prompt
    assert "不要引用或复述任何规则句" in prompt
    assert "不要反问收尾" in prompt
    assert "不超过三段" in prompt
    assert "## 当前阶段" not in prompt
    assert "## 本轮任务契约" not in prompt


def test_self_design_opinion_prompt_skips_recall_noise():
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


def test_agent_expectation_feedback_prompt_rejects_no_task_defense():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    contract = infer_task_contract("别打补丁了有问题找源头")

    prompt = commander._build_volatile_prompt([], task_contract=contract)

    assert "用户在反馈你不像能解决问题的工作搭子" in prompt
    assert "不要自我辩护" in prompt
    assert "不要说“你没给具体任务/文件/报错”" in prompt
    assert "工具得有目标才能用" in prompt
    assert "先复现/观察真实输出/定位根因" in prompt
    assert "不要泛化成团队管理" in prompt
    assert "不要让用户贴代码" in prompt
    assert "手里有具体场景" in prompt
    assert "下次你扔个问题过来" in prompt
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


def test_fast_research_does_not_stream_task_metadata():
    plan = TaskPlan("fast_research", None, {}, "用户要最新资讯摘要")
    contract = infer_task_contract("查一下今天最新 AI 资讯")

    assert contract.requires_tools is True
    assert Commander._should_stream_task_metadata(plan, contract) is False


def test_weather_lookup_does_not_stream_task_metadata():
    plan = TaskPlan(
        "general_task",
        None,
        {"capabilities": ["weather_lookup"]},
        "用户请求需要工具执行",
    )
    contract = infer_task_contract("今天北京天气怎么样")

    assert contract.requires_tools is True
    assert "weather_lookup" in contract.capabilities
    assert Commander._should_stream_task_metadata(plan, contract) is False


def test_direct_turn_registry_is_explicit():
    intents = direct_turn_intents()

    assert intents == {
        "local_doc_lookup",
        "local_file_read",
        "direct_shell",
        "browser_action",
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


def test_sparse_analysis_reply_does_not_push_for_more_material():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    traceback_reply = commander._sanitize_assistant_reply(
        "\n\n".join([
            "这不叫 traceback，叫 \"boom\"。",
            "真要 traceback 至少得有文件名、行号、异常类型。",
            "如果你想要我帮你排错：把完整的报错贴出来，最好连触发它的代码也一起。",
            "如果你就是在吐槽：收到，今天也是 boom 的一天。",
        ]),
        "看看这个报错：\nTraceback: boom",
    )

    assert "Traceback: boom" in traceback_reply
    assert "错误/traceback 信号" in traceback_reply
    assert "完整的报错" not in traceback_reply
    assert "贴出来" not in traceback_reply
    assert "吐槽" not in traceback_reply

    pytest_reply = commander._sanitize_assistant_reply(
        "\n\n".join([
            "`assert 1 == 2` 是断言失败，实际值 1 和期望值 2 不相等。",
            "真实 pytest 失败至少会有测试文件路径和行号。",
            "如果要定位问题，还需要 pytest 的完整 traceback 或 `-v` 输出。",
        ]),
        "理解一下这段命令输出：\npytest failed: assert 1 == 2",
    )

    assert "assert 1 == 2" in pytest_reply
    assert "断言失败" in pytest_reply
    assert "真实 pytest" not in pytest_reply
    assert "完整 traceback" not in pytest_reply
    assert "-v" not in pytest_reply


def test_pushy_followup_is_removed_for_plain_chat():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "这个判断是对的，静态意图会把模型已经理解的东西重新格式化一遍。要不要挑个具体场景往下拆？",
        "智能体的设计上我感觉静态意图是最大的问题，模型已经考虑清楚很多东西了",
    )

    assert "静态意图" in reply
    assert "要不要" not in reply
    assert reply.endswith("一遍。")


def test_work_partner_pitch_tail_is_removed_for_plain_chat():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "收到。你要的是有人接住问题、直接干。\n\n- 能动手就直接干\n- 闲聊给闲聊的分量\n\n你现在手上有活儿吗？直接说，我接着干。",
        "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
    )

    assert "直接干" in reply
    assert "你现在手上有活儿吗" not in reply
    assert "接着干" not in reply

    emotion_probe = commander._sanitize_assistant_reply(
        "知道。\n\n这次又是哪儿让你无语了？",
        "我很无语，你知道吗",
    )

    assert emotion_probe == "知道。"
    assert "哪儿让你无语" not in emotion_probe

    frustration_probe = commander._sanitize_assistant_reply(
        "嗯，先缓一下。\n\n烦啥呢？说说看。",
        "我很烦",
    )

    assert frustration_probe == "嗯，先缓一下。"
    assert "烦啥" not in frustration_probe

    generic_emotion_probe = commander._sanitize_assistant_reply(
        "嗯，听到了。\n\n碰上什么事了？",
        "真的服了",
    )

    assert generic_emotion_probe == "嗯，听到了。"
    assert "碰上什么事了" not in generic_emotion_probe

    direct_pitch = commander._sanitize_assistant_reply(
        "行，知道毛病了。\n\n接下来的回复我照这个改：闲聊接一句就收。\n\n你现在有啥要处理的，直接丢过来。",
        "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
    )

    assert "闲聊接一句就收" in direct_pitch
    assert "你现在有啥要处理的" not in direct_pitch
    assert "直接丢过来" not in direct_pitch

    short_pitch = commander._sanitize_assistant_reply(
        "毛病在这，停在这。\n\n有活儿直接发。",
        "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
    )

    assert short_pitch == "毛病在这，停在这。"
    assert "有活儿直接发" not in short_pitch

    throw_pitch = commander._sanitize_assistant_reply(
        "从这轮开始：有事说事，能动手就动手。\n\n现在把要做的事丢过来就行。",
        "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
    )

    assert "能动手就动手" in throw_pitch
    assert "要做的事丢过来" not in throw_pitch

    throw_work_tail = commander._sanitize_assistant_reply(
        "以后就这么用，扔活儿过来。",
        "我需要的是一个可以帮我解决问题的工作搭子",
    )

    assert throw_work_tail == "以后就这么用。"
    assert "扔活儿过来" not in throw_work_tail

    handoff_tail = commander._sanitize_assistant_reply(
        "明白，之前 main 项目不能用这个前提我记下了。现在想从哪儿接着干？",
        "main项目之前都不能用，明白吗",
    )

    assert "main 项目不能用" in handoff_tail
    assert "从哪儿接着干" not in handoff_tail

    conditional_handoff = commander._sanitize_assistant_reply(
        "这轮起先复现，再下手。\n\n你手边要是已经踩到坑了，直接甩给我；没有就先这样，等你下次碰到再说。",
        "别打补丁了有问题找源头",
    )

    assert "先复现" in conditional_handoff
    assert "直接甩给我" not in conditional_handoff
    assert "等你下次" not in conditional_handoff

    active_problem_tail = commander._sanitize_assistant_reply(
        "这轮起先复现，再下手。\n\n你手里要是正在卡的事，直接说现象，我来追源头。",
        "别打补丁了有问题找源头",
    )

    assert "先复现" in active_problem_tail
    assert "直接说现象" not in active_problem_tail
    assert "我来追源头" not in active_problem_tail

    no_new_task_tail = commander._sanitize_assistant_reply(
        "收到，这次不再散着改。\n\n现在没新任务我不追问，按这个路子等你下次扔过来就照办。",
        "让你处理项目膨胀，结果你越修越大",
    )

    assert "不再散着改" in no_new_task_tail
    assert "没新任务" not in no_new_task_tail
    assert "等你下次" not in no_new_task_tail

    next_step_tail = commander._sanitize_assistant_reply(
        "先量清楚膨胀在哪一层。\n\n下一步你直接说要处理的那个项目或那块膨胀的部分，我从量开始，不动手。",
        "让你处理项目膨胀，结果你越修越大",
    )

    assert "先量清楚" in next_step_tail
    assert "下一步你直接说" not in next_step_tail
    assert "我从量开始" not in next_step_tail

    continue_tail = commander._sanitize_assistant_reply(
        "你说得对，普通聊天确实不该摊证据。\n\n查资料时才需要来源。\n\n继续，",
        "普通的聊天都要证据是不是有点离谱了",
    )

    assert "查资料时才需要来源" in continue_tail
    assert not continue_tail.endswith("继续，")

    question_tail = commander._sanitize_assistant_reply(
        "整体一半合理一半不合理。\n\n合理的是能动手，不合理的是太容易把聊天包装成流程。\n\n你问这个是有什么具体觉得不对劲的地方吗？",
        "你感觉你被设计的合理吗",
    )

    assert "整体一半合理一半不合理" in question_tail
    assert "你问这个是" not in question_tail

    handoff_question_tail = commander._sanitize_assistant_reply(
        "改法很简单：少绕弯，直接给判断。\n\n你现在手上是什么事？",
        "我需要的是一个可以帮我解决问题的工作搭子",
    )

    assert "直接给判断" in handoff_question_tail
    assert "你现在手上是什么事" not in handoff_question_tail

    calibration_tail = commander._sanitize_assistant_reply(
        "行，是我的问题。\n\n整个接话方式就让你不爽。\n\n你想要什么样的，往后直说，我照着调。",
        "这回复真的很弱智",
    )

    assert "接话方式" in calibration_tail
    assert "你想要什么样的" not in calibration_tail
    assert "照着调" not in calibration_tail


def test_reply_review_does_not_blame_user_for_bad_reply():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "\n\n".join([
            "确实可能没对上。这种情况大概率是这么几个原因之一：",
            "- **你没说我猜错了什么**——我只看到一句“不对”，不知道你真正想问的是啥，自然只能瞎接。",
            "- **问题本身没说清楚**——背景、场景、想要的结果，缺一块我就会往最常见的意思去靠。",
            "- **我自作多情了**——有时候你只是随口一句，我非给你整个分析框架，那肯定错位。",
            "不过没看到你之前那些“不对”的回复原文，光凭这句评价，我猜不准具体错在哪一层。",
            "你能说一句当时是什么场景、你期望的回复长什么样吗？说一下我就知道往哪调。",
            "你说个具体场景，比如刚才那句话你本来想让我干嘛，我重答一遍。",
            "下次你直接把场景或上下文甩过来，哪怕一两句话就行，我照着接。",
            "如果是前一种，把那件事甩过来，我对着说，不空讲道理。",
            "想真校准，还是得看到让你皱眉的那句原文，不然我现在也只能继续猜。一两句话甩过来就行，不急。",
            "这次我换个思路：你想聊的到底是什么，直接说，不用铺垫背景，我试着接住。",
            "如果你愿意，可以甩一件最近觉得“最不对”的具体事过来，我对着那条重新回一版。",
            "你要是愿意甩一件最近具体聊岔的事，我直接看看错在哪；不甩也行，反正下次我少绕弯子。",
            "你想往哪个方向调都行，不用给我原文，直接说哪里别扭。",
            "下次不用给上下文也行，骂就完事了，我认。",
        ]),
        "回复全都驴唇不对马嘴",
    )

    assert "确实可能没对上" in reply
    assert "我自作多情" in reply
    assert "你没说" not in reply
    assert "问题本身没说清楚" not in reply
    assert "背景、场景" not in reply
    assert "你说个具体场景" not in reply
    assert "没看到你之前" not in reply
    assert "光凭这句" not in reply
    assert "你能说一句" not in reply
    assert "你期望的回复" not in reply
    assert "场景或上下文甩过来" not in reply
    assert "得看到" not in reply
    assert "一两句话甩过来" not in reply
    assert "你想聊的到底是什么" not in reply
    assert "你想往哪个方向" not in reply
    assert "直接说哪里别扭" not in reply
    assert "甩一件" not in reply
    assert "把那件事甩过来" not in reply
    assert "骂就完事" not in reply
    assert "我重答一遍" not in reply

    internal_misread = commander._sanitize_assistant_reply(
        "\n\n".join([
            "这看着像系统弹的提示，不是你本意要发的。",
            "我这边没工具要调，刚才那段就是回应你那句“驴唇不对马嘴”的话，不是要启动什么流程。",
            "要继续刚才的方向，还是",
        ]),
        "回复全都驴唇不对马嘴",
    )

    assert internal_misread == "你说得对，这类回复就是没接住你的重点；问题在我这边，不该把它推回给你解释。"
    assert "系统弹" not in internal_misread
    assert "工具要调" not in internal_misread
    assert "要继续" not in internal_misread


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

    no_task_pushback = commander._sanitize_assistant_reply(
        "没活可干，硬调工具才是表演。\n\n"
        "你现在手上还没甩具体任务给我——没有报错、没有文件、没有要改的代码。"
        "工具得有目标才能用，我不能凭空跑一下假装在干活。\n\n"
        "把问题甩过来：\n\n"
        "- 一个报错截图或文本\n"
        "- 一个文件路径\n"
        "- 一段要改的代码\n"
        "- 一个具体卡点\n\n"
        "我直接动手，不啰嗦。",
        "我需要的是一个可以帮我解决问题的工作搭子，不是一个回复都回复不好的聊天智能力",
    )

    assert no_task_pushback == "我直接动手，不啰嗦。"
    assert "没活可干" not in no_task_pushback
    assert "没有报错" not in no_task_pushback

    next_work_tail = commander._sanitize_assistant_reply(
        "我刚才节奏错了，后面少绕弯。\n\n下一个活派下来就行。",
        "我需要的是一个可以帮我解决问题的工作搭子",
    )

    assert "后面少绕弯" in next_work_tail
    assert "下一个活派下来" not in next_work_tail

    next_thing_tail = commander._sanitize_assistant_reply(
        "不会再说请提供具体任务这种废话。\n\n你直接下一个事，看我怎么干活。",
        "我需要的是一个可以帮我解决问题的工作搭子",
    )

    assert "不会再说" in next_thing_tail
    assert "你直接下一个事" not in next_thing_tail

    next_time_tail = commander._sanitize_assistant_reply(
        "我会按这个路子走。\n\n你下次丢活过来，我会直接动。",
        "我需要的是一个可以帮我解决问题的工作搭子",
    )

    assert "按这个路子走" in next_time_tail
    assert "你下次丢活过来" not in next_time_tail

    specific_task_pushback = commander._sanitize_assistant_reply(
        "问题不在你，是我没把重点放在怎么改才是搭子。\n\n"
        "正确做法应该是：接下来你抛具体的事，我就直接上手干。",
        "我需要的是一个可以帮我解决问题的工作搭子",
    )

    assert "问题不在你" in specific_task_pushback
    assert "你抛具体的事" not in specific_task_pushback

    plain_question_tail = commander._sanitize_assistant_reply(
        "普通聊天就该正常接话，别摊来源。\n\n这个边界，你看行不行？",
        "普通的聊天都要证据是不是有点离谱了",
    )

    assert "正常接话" in plain_question_tail
    assert "你看行不行" not in plain_question_tail


def test_source_first_feedback_does_not_push_work_back_to_user():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "说得对。找源头意味着要肯花时间在为什么上。\n\n"
        "但很多团队没有找源头的奢侈——老板要明天上线、客户要今天修复、KPI 催着交付。\n\n"
        "真要改，应该先复现，再从现象倒推根因。\n\n"
        "但我现在手头没有这个程序的实际样子、报错或者运行结果。\n\n"
        "你那边能不能贴一段最近在补的代码，或者说一下程序大致是干嘛的。\n\n"
        "先看一份完整日志/输出。\n\n"
        "复现阶段先让你描述操作。\n\n"
        "你说有还债的代码，丢过来我就按这个走。\n\n"
        "你愿意的话接下来甩一个具体的场景过来。\n\n"
        "等下次有具体东西要过，这条线就一直这么走。",
        "因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
    )

    assert "先复现" in reply
    assert "倒推根因" in reply
    assert "老板" not in reply
    assert "客户" not in reply
    assert "KPI" not in reply
    assert "手头没有" not in reply
    assert "贴一段" not in reply
    assert "完整日志" not in reply
    assert "程序大致是干嘛" not in reply
    assert "描述操作" not in reply
    assert "甩一个具体" not in reply
    assert "丢过来" not in reply
    assert "等下次" not in reply


def test_next_step_is_preserved_for_real_work_reply():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        "定位到源头是 backend/core/prompting.py。下一步我可以继续改这块。",
        "别把问题推回给我。你现在直接去找导致回复僵硬的源头，找一个最可能的文件名。",
    )

    assert "下一步我可以继续改这块" in reply

    question_offer = commander._sanitize_assistant_reply(
        "结论已经出来：问题在 commander.py 的核心循环。\n\n"
        "---\n\n"
        "下一步我可以给你列一份净减清单。要我现在列吗？还是你想先自己看？",
        "不是哪个文件太大就拆哪个，是先搞清楚为什么过去 20 次抽取没让 commander.py 变小",
    )

    assert "问题在 commander.py" in question_offer
    assert "要我现在列吗" not in question_offer
    assert "你想先自己看" not in question_offer

    direct_offer = commander._sanitize_assistant_reply(
        "结论已经出来：要动协调面，不要再抽 helper。\n\n"
        "要不要我直接出 A+B 的净减清单（要改什么文件、每步减多少），你点头我再动手？",
        "不是哪个文件太大就拆哪个，是先搞清楚为什么过去 20 次抽取没让 commander.py 变小",
    )

    assert "要动协调面" in direct_offer
    assert "要不要我" not in direct_offer
    assert "你点头" not in direct_offer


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


def test_no_llm_conversation_fallback_is_work_partner_tone():
    reply = fallback_reply_from_conversation([
        {"role": "user", "content": "帮我看项目状态"},
    ])

    assert "帮我看项目状态" in reply
    assert "当前无 LLM" not in reply
    assert "我先把请求接住" in reply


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
