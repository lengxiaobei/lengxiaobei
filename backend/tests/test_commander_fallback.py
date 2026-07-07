import asyncio

from backend.core.commander import Commander, DETERMINISTIC_INTENTS
from backend.core.llm.ollama import local_fallback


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
    commander = Commander(dispatcher=None, memory=None, logger=None)

    prompt = commander._system_prompt(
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


def test_local_fallback_is_human_facing():
    reply = local_fallback("你好", reason="ollama unavailable")

    assert "冷小北" in reply
    assert "系统上下文" not in reply
    assert "Connection refused" not in reply


def test_self_capability_reply_is_project_specific():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("你能修改自己的源码吗")
    reply = commander._self_capability_reply()

    assert plan.intent == "self_capability"
    assert "长期记忆" in reply
    assert "SKILL.md playbook" in reply
    assert "任务、补丁、测试和验证闭环" in reply
    assert "filesystem_write" in reply
    assert "shell_exec" in reply
    assert "静态的语言模型" not in reply


def test_help_me_capability_question_is_deterministic_and_actionable():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("你能帮我干什么？请给我能直接复制发送的例子。")
    reply = commander._capability_reply()

    assert plan.intent == "capability"
    assert plan.intent in DETERMINISTIC_INTENTS
    assert "直接复制" in reply
    assert "跑 npm run check" in reply
    assert "读取 package.json" in reply


def test_ui_optimization_request_resolves_project_files():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("我让你优化他")

    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert "frontend/src/pages/ChatPage.tsx" in plan.args["target_files"]
    assert "frontend/src/components/Chat/MessageList.tsx" in plan.args["target_files"]
    assert "用户原话：我让你优化他" in plan.args["task"]


def test_reference_gap_question_has_deterministic_answer():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("参照 OpenClaw、Hermes、OpenHuman，还有哪些功能不具备")
    reply = commander._reference_gap_reply()

    assert plan.intent == "reference_gap"
    assert "能力类型" in reply
    assert "不是接入或遥控它们" in reply
    assert "通道与工具方向还缺" in reply
    assert "记忆连续性方向还缺" in reply
    assert "自改进方向还缺" in reply
    assert "旧的自动生成技能链路已经移除" in reply
    assert "审核型 patch/write 工具" in reply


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


def test_local_file_read_failure_is_blocked_not_fake_success():
    dispatcher = _ReadDispatcher(ok=False)
    commander = Commander(dispatcher=dispatcher, memory=_Memory(), logger=None)

    result = asyncio.run(commander.handle_message("看下 backend/core/missing.py"))

    assert result["plan"]["intent"] == "local_file_read"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "blocked"
    assert "读「missing.py」失败" in result["text"]
    assert "file not found" in result["text"]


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

    reply, tool_calls, observations = asyncio.run(
        commander._run_desktop_doc_assessment("我让你看桌面上的文档对冷小北优化有没有用", plan)
    )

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

    reply, tool_calls, observations = asyncio.run(
        commander._run_desktop_doc_assessment("看下桌面上的文档对你有用没有", plan)
    )

    assert "没有找到可直接读取" in reply
    assert "不会假装看过 PDF/DOCX" in reply
    assert "方案.docx" not in reply or "暂不支持" in reply
    assert tool_calls[0]["name"] == "desktop_doc_scan"
    assert observations[0]["result"]["count"] == 0


def test_artifact_request_keeps_legacy_local_route_without_runner():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("帮我做一个番茄钟网页工具")

    assert plan.intent == "local_html_artifact"


def test_user_tool_queries_enter_llm_loop():
    """User-visible tool queries enter the LLM loop; internal tools stay hidden."""
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)

    plan = commander._plan("搜索记忆：联网能力")
    assert plan.intent == "chat"
    assert plan.tool is None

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


def test_ping_uses_deterministic_greeting_reply():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    plan = commander._plan("ping")

    assert plan.intent == "greeting"
    assert plan.intent in DETERMINISTIC_INTENTS
    assert commander._greeting_reply().startswith("在，我是冷小北")


def test_reply_quality_feedback_uses_grounded_work_partner_reply():
    commander = Commander(dispatcher=None, memory=_Memory(), logger=None)
    plan = commander._plan("我很无语，你回复全都驴唇不对马嘴")
    reply = commander._reply_quality_feedback_reply()

    assert plan.intent == "reply_quality_feedback"
    assert plan.intent in DETERMINISTIC_INTENTS
    assert "工作搭子" in reply
    assert "来源" in reply
    assert "先接住问题" in reply


def test_terminal_interaction_clarification_uses_recent_context():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan(
        "我说的是交互",
        session_context="[user] 你现在能控制本地终端了吗\n[assistant] 可以执行 shell 命令",
    )

    assert plan.intent == "terminal_interaction"
    assert "交互式终端" in commander._terminal_interaction_reply()
    assert "聊天 UI" in commander._terminal_interaction_reply()


def test_gateway_restart_request_is_deterministic():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    plan = commander._plan("重启下网关")
    reply = commander._gateway_restart_reply()

    assert plan.intent == "gateway_restart"
    assert plan.tool is None
    assert "/Users/panhao/projects/lengxiaobei" in reply
    assert "/home/xpz" not in reply


def test_tool_call_markup_is_not_exposed():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._sanitize_assistant_reply(
        '好的<tool_call><function=shell_exec><parameter=command>echo bad</parameter></function></tool_call>',
        "执行一下",
    )

    assert "<tool_call>" not in reply
    assert "shell_exec" not in reply


def test_memory_search_summary_does_not_expose_embeddings():
    commander = Commander(dispatcher=None, memory=None, logger=None)

    reply = commander._summarize_tool_result(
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
