from __future__ import annotations

from pathlib import Path

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.core.task_interpreter import infer_task_contract
from backend.tests.helpers import MemoryStub


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


def _make_commander() -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
        memory=MemoryStub(),
        logger=None,
        tools={},
        config=AgentConfig(max_tool_rounds=4),
    )


def test_code_task_planning_does_not_regrow_phrase_specific_reply_router():
    source = Path("backend/core/code_task_planning.py").read_text(encoding="utf-8")

    assert "work_partner_reply_calibration" not in source
    assert "_is_reply_surface_repair_request" in source


def test_planner_routes_chat_ui_improvement_to_code_engineer_task():
    cmd = _make_commander()

    plan = cmd._plan("优化聊天 UI，让任务结果更容易看懂")

    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert plan.args["task"] == "优化聊天 UI，让任务结果更容易看懂"
    assert plan.args["target_files"] == []
    assert plan.args["max_iterations"] == 1


def test_planner_routes_reply_surface_repair_to_source_files():
    cmd = _make_commander()
    text = "把冷小北朝着工作搭子的方向更改，回复不要那么弱智"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert plan.intent == "code_engineer_task"
    assert plan.args["target_files"] == [
        "backend/core/chat_turn.py",
        "backend/tests/test_chat_turn.py",
        "backend/core/task_interpreter.py",
        "backend/tests/test_task_planner.py",
    ]
    assert plan.args["max_iterations"] == 1
    assert "不要新增 response_formatting sanitizer" in plan.args["task"]
    assert "用户明确要求改冷小北的回复/聊天表现" in plan.args["task"]
    assert "用户原话：把冷小北朝着工作搭子的方向更改" in plan.args["task"]


def test_static_intent_cleanup_request_routes_to_code_engineer_task():
    cmd = _make_commander()
    contract = infer_task_contract("所以进行静态意图清理工作")

    plan = cmd._plan("所以进行静态意图清理工作")

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert "代码修改必须产生真实源码文件变更" in contract.acceptance_checks
    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert plan.args["task"] == "所以进行静态意图清理工作"
    assert plan.args["target_files"] == []
    assert plan.args["max_iterations"] == 2


def test_worktree_clean_question_routes_to_git_status():
    cmd = _make_commander()
    contract = infer_task_contract("现在工作区干净吗")

    plan = cmd._plan("现在工作区干净吗")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert "git_status" in contract.capabilities
    assert plan.intent == "git_status"
    assert plan.args == {"mode": "status"}


def test_architecture_opinion_about_static_intents_stays_chat():
    cmd = _make_commander()
    text = "智能体的设计上我感觉静态意图是最大的问题，模型已经考虑清楚很多东西了"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert plan.intent == "chat"


def test_project_complaint_without_action_stays_chat():
    cmd = _make_commander()
    text = "main 项目之前都不能用，明白吗"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert plan.intent == "chat"


def test_product_architecture_opinion_stays_chat():
    cmd = _make_commander()
    text = "前端应该是一个程序，因为我们考虑做本地工作助手"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert contract.capabilities == ["conversation"]
    assert plan.intent == "chat"


def test_plan_first_request_does_not_enter_code_engineer():
    cmd = _make_commander()
    samples = (
        "先别写代码，整体分析下下一步怎么优化lengxiaobei",
        "给我完整的执行建议方案",
        "把你带入系统架构师的角色，来完整的设计这个方案",
    )
    for text in samples:
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert contract.capabilities == ["conversation"], text
        assert plan.intent == "chat", text


def test_plan_artifact_request_still_executes_local_delivery():
    cmd = _make_commander()
    text = "在桌面生成一个可供参考的设计方案"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert plan.intent == "general_task"


def test_explicit_desktop_program_change_still_routes_to_code_task():
    cmd = _make_commander()
    text = "把前端改成桌面程序"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert plan.intent == "code_engineer_task"


def test_agent_feedback_stays_plain_conversation():
    cmd = _make_commander()
    samples = (
        "让你处理项目膨胀，结果你越修越大",
        "别打补丁了有问题找源头",
        "因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
    )
    for text in samples:
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert contract.capabilities == ["conversation"], text
        assert plan.intent == "chat", text


def test_work_partner_expectation_feedback_without_action_stays_chat():
    cmd = _make_commander()
    text = "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert contract.verification_required is False
    assert plan.intent == "chat"


def test_actual_usage_feedback_routes_to_project_check():
    cmd = _make_commander()
    text = "我感觉与其你在这里乱改，不如实际去使用下，这个才是找问题，解决问题，在验证"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert "运行匹配的项目检查或测试" in contract.acceptance_checks
    assert plan.intent == "project_check"
    assert plan.args["mode"] == "full"
    assert plan.args["purpose"] == "usage_validation"


def test_product_review_quick_action_routes_to_project_check():
    cmd = _make_commander()
    text = "把当前项目当成产品看, 找出最影响用户体感的 3 个问题, 按优先级给改造方案"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert "先给方案、边界或判断，不进入代码执行" not in contract.acceptance_checks
    assert plan.intent == "project_check"
    assert plan.args["mode"] == "full"
    assert plan.args["purpose"] == "product_review"


def test_project_size_question_routes_to_size_audit():
    cmd = _make_commander()
    text = "项目为什么会这么大5w多代码，后端4w多行这正常吗"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert plan.intent == "project_check"
    assert plan.args == {"mode": "size", "purpose": "size_audit"}


def test_direct_size_audit_request_with_you_is_not_misread_as_feedback():
    cmd = _make_commander()
    text = "你帮我查一下项目膨胀原因和代码量"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert plan.intent == "project_check"
    assert plan.args == {"mode": "size", "purpose": "size_audit"}


def test_work_style_complaint_about_bloat_stays_chat():
    cmd = _make_commander()
    text = "你越修越大了，结果你又把代码量堆上去了"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert plan.intent == "chat"


def test_startup_check_quick_action_routes_to_startup_project_check():
    cmd = _make_commander()
    text = "帮我启动并检查冷小北本地应用, 如果页面不对就直接指出哪里不对"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert plan.intent == "project_check"
    assert plan.args["mode"] == "startup"
    assert plan.args["purpose"] == "startup_check"


def test_core_path_quick_action_routes_to_full_project_check():
    cmd = _make_commander()
    text = "跑一次前后端核心路径检查, 只保留能复现的失败和下一步修复建议"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert plan.intent == "project_check"
    assert plan.args["mode"] == "full"
    assert plan.args["purpose"] == "core_path"


def test_thread_coordination_notice_stays_plain_conversation():
    cmd = _make_commander()
    text = "你是同时在工作，如果有问题不妨沟通下。另一个会话名称是查看冷小北优化"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert contract.capabilities == ["conversation"]
    assert plan.intent == "chat"


def test_user_frustration_stays_plain_conversation():
    cmd = _make_commander()
    for text in ("我很无语，你知道吗", "我很烦", "真的服了"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert contract.capabilities == ["conversation"], text
        assert plan.intent == "chat", text


def test_other_session_lookup_routes_to_memory_search():
    cmd = _make_commander()
    samples = (
        "你去找找八项原则，其他会话里面有",
        "去之前会话里找一下八项原则",
        "查一下聊天记录里我说过的八项原则",
    )
    for text in samples:
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "local_work", text
        assert contract.requires_tools is True, text
        assert contract.capabilities == ["memory_search"], text
        assert "memory_search" in contract.preferred_tools, text
        assert plan.intent == "general_task", text
        assert plan.args["capabilities"] == ["memory_search"], text


def test_rhetorical_other_session_complaint_stays_chat():
    cmd = _make_commander()
    text = "我让你看其他会话里的内容了吗"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert contract.capabilities == ["conversation"]
    assert plan.intent == "chat"


def test_evidence_packaging_complaint_stays_plain_conversation():
    cmd = _make_commander()
    samples = (
        "普通的聊天都要证据是不是有点离谱了",
        "你把原文收起来做什么",
    )
    for text in samples:
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert contract.capabilities == ["conversation"], text
        assert plan.intent == "chat", text


def test_assistant_design_question_stays_plain_conversation():
    cmd = _make_commander()
    text = "你感觉你被设计的合理吗"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert contract.capabilities == ["conversation"]
    assert plan.intent == "chat"


def test_reply_quality_review_with_look_verb_stays_analysis():
    cmd = _make_commander()
    for text in (
        "你看看你这回复正常吗",
        "你看下你刚才回复的问题",
        "看看你这回复哪里不对",
    ):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert plan.intent == "chat", text


def test_reply_source_location_still_routes_to_work():
    cmd = _make_commander()
    text = "找一个导致回复僵硬的源头文件"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert plan.intent == "general_task"


def test_pronoun_followup_does_not_guess_static_ui_targets():
    cmd = _make_commander()

    plan = cmd._plan("我让你优化他")

    assert plan.intent == "general_task"
    assert plan.args["objective"] == "我让你优化他"


def test_planner_keeps_unanchored_continue_text_only_without_context():
    cmd = _make_commander()

    plan = cmd._plan("继续改造吧")

    assert plan.intent == "unanchored_continue"
    assert plan.tool is None


def test_planner_keeps_anchored_continue_as_general_task_with_context():
    cmd = _make_commander()

    plan = cmd._plan("继续改造吧", session_context="上一轮：正在修 backend/core/task_feedback.py")

    assert plan.intent == "general_task"
    assert plan.args["kind"] == "local_work"
    assert plan.args["objective"] == "继续改造吧"


def test_reply_rigidity_source_request_is_code_work():
    cmd = _make_commander()
    text = "别把问题推回给我。你现在直接去找导致回复僵硬的源头，找一个最可能的文件名。"
    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert "code_work" in contract.capabilities
    assert "code_search" in contract.preferred_tools
    assert plan.intent == "general_task"
    assert plan.args["kind"] == "code_work"


def _split_small_prompt() -> str:
    return """把上一次处理拆成一个最小可验证动作，然后只执行第一步。

原目标：修复 backend/core/commander.py 里的工具调用问题
上一轮状态：卡住了
失败点：code_engineer: no changes
已有改动/相关文件：backend/core/commander.py；frontend/src/pages/ChatPage.tsx
已有检查：pytest backend/tests/test_task_contract.py -q
原验收条件：
- 代码修改必须产生真实源码文件变更

要求：
- 不要写长报告。
- 只选一个最小动作执行。
- 必须实际执行，并在结果里简短说明查了什么、改了什么或跑了什么。
- 如果还是不能执行，直接说阻塞点。"""


def test_split_small_prompt_routes_to_recovery_task():
    cmd = _make_commander()

    plan = cmd._plan(_split_small_prompt())

    assert plan.intent == "split_small_task"
    assert plan.args["original_objective"] == "修复 backend/core/commander.py 里的工具调用问题"
    assert plan.args["previous_status"] == "卡住了"
    assert plan.args["failures"] == ["code_engineer: no changes"]
    assert plan.args["target_files"] == [
        "backend/core/commander.py",
        "frontend/src/pages/ChatPage.tsx",
    ]
    assert plan.args["kind"] == "code_work"


def _verify_prompt() -> str:
    return """补一次检查，确认上一次处理真的可用。

原目标：修复 backend/core/commander.py 里的工具调用问题
上一轮状态：已执行，待检查
相关文件/产物：backend/core/commander.py
已有命令：python3 scripts/check_python_syntax.py backend

要求：
- 必须实际运行检查命令或文件存在性检查。
- 只汇报检查结果，不要写长报告。
- 如果无法检查，直接说缺少什么。"""


def test_verify_prompt_routes_to_verify_previous_task():
    cmd = _make_commander()

    plan = cmd._plan(_verify_prompt())

    assert plan.intent == "verify_previous_task"
    assert plan.args["original_objective"] == "修复 backend/core/commander.py 里的工具调用问题"
    assert plan.args["previous_status"] == "已执行，待检查"
    assert plan.args["related_files"] == ["backend/core/commander.py"]
    assert plan.args["previous_commands"] == ["python3 scripts/check_python_syntax.py backend"]
    assert plan.args["target_files"] == ["backend/core/commander.py"]
    assert plan.args["kind"] == "code_work"


def test_pasted_dialogue_about_news_does_not_trigger_fast_research():
    cmd = _make_commander()
    text = """看看这段对话哪里不对：
用户：帮我查今天 AI 资讯
助手：我查了一轮，先给你整理 4 条，来源放在证据里
"""

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "analysis"
    assert contract.requires_tools is False
    assert "analyze_provided_context" in contract.capabilities
    assert plan.intent == "chat"


def test_temporal_small_talk_does_not_become_research():
    cmd = _make_commander()
    for text in ("今天怎么样", "最近怎么样", "你今天怎么样", "今天状态怎么样"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert plan.intent == "chat", text


def test_model_status_question_routes_to_local_system_status_not_research():
    cmd = _make_commander()

    for text in ("当前模型状态正常吗", "模型服务现在正常吗", "model status"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "local_work", text
        assert contract.requires_tools is True, text
        assert contract.capabilities == ["system_status"], text
        assert "web_research" not in contract.capabilities
        assert plan.intent == "system_status", text
        assert plan.tool == "system_status", text


def test_weather_requires_tool_lookup_without_news_research():
    cmd = _make_commander()
    contract = infer_task_contract("今天北京天气怎么样")
    plan = cmd._plan("今天北京天气怎么样")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert "weather_lookup" in contract.capabilities
    assert "shell_readonly" in contract.preferred_tools
    assert plan.intent == "general_task"
    assert plan.args["kind"] == "local_work"


def test_fast_research_needs_news_topic_not_bare_today():
    cmd = _make_commander()

    assert cmd._plan("查一下今天最新 AI 资讯").intent == "fast_research"
    assert cmd._plan("今日热点帮我挑 5 条").intent == "fast_research"
    assert cmd._plan("看看今天怎么样").intent == "chat"


def test_frontend_verification_does_not_require_file_change():
    cmd = _make_commander()
    for text in ("你去做下前端验证吧", "那个会话在查后端，你去看看前端吧"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "code_work", text
        assert contract.requires_tools is True, text
        assert contract.artifact_expected is False, text
        assert contract.verification_required is True, text
        assert "代码修改必须产生真实源码文件变更" not in contract.acceptance_checks, text
        assert "运行匹配的项目检查或测试" in contract.acceptance_checks, text
        assert "修改前定位相关文件" not in contract.acceptance_checks, text
        assert plan.intent == "project_check", text
        assert plan.args["mode"] == "frontend", text


def test_backend_verification_does_not_require_file_change():
    cmd = _make_commander()
    for text in (
        "你去做下后端验证吧",
        "检查后端",
        "看看后端现在有没有问题",
        "那个会话在查前端，你去看看后端吧",
    ):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "code_work", text
        assert contract.requires_tools is True, text
        assert contract.artifact_expected is False, text
        assert contract.verification_required is True, text
        assert "代码修改必须产生真实源码文件变更" not in contract.acceptance_checks, text
        assert "运行匹配的项目检查或测试" in contract.acceptance_checks, text
        assert plan.intent == "project_check", text
        assert plan.args["mode"] == "backend", text


def test_project_refactor_request_routes_to_code_engineer_not_demo_artifact():
    cmd = _make_commander()

    plan = cmd._plan("帮我改造项目里的前端工具页面")

    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert plan.args["task"] == "帮我改造项目里的前端工具页面"
    assert plan.args["max_iterations"] == 2
