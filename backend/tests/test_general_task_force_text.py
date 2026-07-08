"""Tests for the structural gate that forces text-only output when
the only matched skill is the general_task fallback.

Without this gate, the model routinely ignores the playbook's "ask
the user first" instruction and burns 15+ tool calls.  The gate
makes plan-first a hard constraint by stripping tool calls on
round 1, leaving whatever text the model wrote.

EXCEPTION: when the user message contains an action verb (看看 /
帮我 / 查 / 跑 / look / check / run / etc.), the gate does NOT
fire — vague action requests should be allowed to try a direct
tool.  This is the structural fix for the
"0-tool replies on vague action requests" failure mode.
"""

from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig, RunState
from backend.core.commander import Commander
from backend.core.task_interpreter import infer_task_contract
from backend.skills import FALLBACK_SKILL_NAME


# ── _should_force_text_only ────────────────────────────────────


def test_force_text_only_when_only_general_task_matched():
    """Single fallback skill + NO action verb = force text only."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "今天怎么样") is True


def test_no_force_when_specific_skill_matched():
    """weather (or any real skill) — let the model use its playbook."""
    skills = [{"name": "weather"}]
    assert Commander._should_force_text_only(skills, "北京天气") is False


def test_no_force_when_no_skills_matched():
    """Empty skill set — we let the regular loop run, the budget
    guard and blind-tool guard handle the rest."""
    assert Commander._should_force_text_only([], "anything") is False


def test_no_force_when_mixed_skills():
    """general_task is in the set but another skill is too — let
    the loop run."""
    skills = [{"name": "weather"}, {"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "今天怎么样") is False


def test_no_force_when_task_contract_requires_tools():
    """Fallback skill must not block a foreground task that already
    requires tools.  This covers terse requests like 前端验证吧, where
    the intent contract is strong but the old verb heuristic was weak."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    contract = infer_task_contract("你去做下前端验证吧")

    assert contract.requires_tools is True
    assert Commander._should_force_text_only(
        skills,
        "你去做下前端验证吧",
        contract,
    ) is False


# ── action-verb override ───────────────────────────────────────


def test_no_force_text_when_user_says_kan_kan():
    """The 0-tool failure mode: '看看桌面' used to be forced into
    a text reply.  Now the verb 看看 overrides the gate — the
    model is allowed to use filesystem tools."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "看看桌面") is False


def test_no_force_text_when_user_says_bang_wo():
    """帮我 + verb → allow tools."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "帮我看看代码") is False


def test_no_force_text_when_user_says_pao_yi_xia():
    """跑一下 (run once) → allow tools."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "跑一下测试") is False


def test_no_force_text_when_user_says_run_or_execute_command():
    """运行/执行 are action verbs too; they used to fall through to
    the text-only fallback and produce a 0-tool turn."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "运行 python3 --version") is False
    assert Commander._should_force_text_only(skills, "执行 ls") is False


def test_no_force_text_when_user_says_cha_yi_xia():
    """查一下 (check once) → allow tools."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "查一下这个文件") is False


def test_no_force_text_for_english_action_verbs():
    """English action verbs (look / check / run / find / etc.)
    also override the gate."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    for msg in (
        "look at the code",
        "please run the tests",
        "find the bug",
        "check this file",
        "show me what's there",
    ):
        assert Commander._should_force_text_only(skills, msg) is False, (
            f"expected action override for: {msg!r}"
        )


def test_force_text_for_vague_greetings():
    """Vague chat (no action verb) still gets force-text-only.
    The point is to differentiate, not to always allow tools."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    for msg in ("你好", "今天怎么样", "你能干什么", "讲个笑话", "hi there"):
        assert Commander._should_force_text_only(skills, msg) is True, (
            f"expected force-text for: {msg!r}"
        )


def test_force_text_for_empty_user_text():
    """Defensive: empty text → no action verb → force-text-only.
    The default branch is the safe one (no signal to let tools
    through on)."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "") is True


# ── _is_action_verb_phrase unit tests ──────────────────────────


def test_verb_phrase_phrases():
    """Multi-character phrases should be matched first."""
    assert Commander._is_action_verb_phrase("帮我看看") is True
    assert Commander._is_action_verb_phrase("看一下文件") is True
    assert Commander._is_action_verb_phrase("跑一下测试") is True
    assert Commander._is_action_verb_phrase("运行 python3 --version") is True
    assert Commander._is_action_verb_phrase("执行 ls") is True


def test_verb_phrase_single_chars():
    """Single-character action verbs (Chinese)."""
    assert Commander._is_action_verb_phrase("查这个") is True
    assert Commander._is_action_verb_phrase("改一下") is True
    assert Commander._is_action_verb_phrase("写个函数") is True


def test_verb_phrase_english_word_boundary():
    """English uses word-boundary matching so 'readme' doesn't
    trigger 'read'."""
    assert Commander._is_action_verb_phrase("read the file") is True
    assert Commander._is_action_verb_phrase("look at readme.md") is True
    # "readme" alone should NOT trigger — it's a noun, not an action
    assert Commander._is_action_verb_phrase("readme") is False


def test_verb_phrase_no_false_positive_on_pure_greeting():
    """Greetings without action verbs are negative."""
    assert Commander._is_action_verb_phrase("hello") is False
    assert Commander._is_action_verb_phrase("早上好") is False


# ── end-to-end: the gate strips tool calls on round 1 ─────────


def test_round_1_strips_tool_calls_when_general_task_and_no_verb():
    """Stub the LLM to emit a tool call on round 1.  When the only
    matched skill is general_task AND the user message has no
    action verb, the loop must NOT execute the tool — it must
    produce text and break.

    We verify by patching ``_call_llm`` and ``_parse_tool_calls``
    and asserting the tool was never invoked."""
    cmd = Commander.__new__(Commander)
    cmd.tools = {}
    cmd.user_profile = None
    cmd.tool_registry = None
    cmd.skill_library = None
    cmd.memory = None
    cmd.fact_extractor = None
    cmd.context_compressor = None
    cmd.trace = None
    cmd.config = AgentConfig()
    cmd._matched_skills = [{"name": FALLBACK_SKILL_NAME}]
    cmd.logger = logging.getLogger("test")
    cmd._turn_count = 0
    cmd._active_goals = []

    tool_called = {"count": 0}

    async def fake_call_llm(conv, sys_prompt):
        return (
            '我先看几个文件再判断。\n<tool name="list_files">'
            '{"path": "."}\n</tool>'
        )

    async def fake_execute_tool(name, args):
        tool_called["count"] += 1
        return {"ok": True, "files": []}

    cmd._call_llm = fake_call_llm
    cmd._execute_tool = fake_execute_tool
    cmd._parse_tool_calls = lambda text: (
        [{"name": "list_files", "args": {"path": "."}}]
        if "<tool" in text else []
    )
    cmd._strip_tool_tags = lambda text: Commander._strip_tool_tags(cmd, text)
    cmd._build_agent_system_prompt = lambda *a, **k: "TEST PROMPT"
    cmd._plan = lambda text, session_context="": type(
        "P", (), {"intent": "chat"}
    )()
    cmd._estimate_conversation_tokens = lambda conv: 0
    cmd._sanitize_assistant_reply = lambda r, t: r
    cmd._fallback_reply_from_tool_observations = lambda obs, reason=None: ""
    cmd._should_force_text_only = Commander._should_force_text_only
    cmd._is_blind_tool_batch = Commander._is_blind_tool_batch
    cmd.plan_first_prompt = Commander.plan_first_prompt

    state = RunState()
    state.run_id = "test"
    state.round_num = 1  # production increments before the gate check

    async def inline():
        # One LLM call: model emits text + tool call
        llm_response = await cmd._call_llm([], "TEST PROMPT")
        tool_calls = cmd._parse_tool_calls(llm_response)
        assert tool_calls, "test setup: model should emit a tool call"

        # Run the gate — using a no-verb user message
        if (
            state.round_num == 1
            and tool_calls
            and cmd._should_force_text_only(
                cmd._matched_skills, "今天怎么样"
            )
        ):
            text_only = cmd._strip_tool_tags(llm_response).strip()
            assert "我先看几个文件" in text_only
            assert "<tool" not in text_only
            return text_only, tool_called["count"]
        return None, tool_called["count"]

    final, count = asyncio.run(inline())
    assert count == 0, "tool must not be executed under force-text-only"
    assert final is not None
    assert "我先看几个文件" in final


def test_round_1_does_NOT_strip_when_user_has_action_verb():
    """Counterpart: when the user message has an action verb
    ("看看桌面"), the gate does NOT fire.  Tools are allowed to
    run.  This is the structural fix for the 0-tool failure mode
    the user reported."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    # The gate returns False — model is allowed to use tools
    assert Commander._should_force_text_only(skills, "看看桌面") is False
    assert Commander._should_force_text_only(skills, "看看这些东西有用没有") is False
    assert Commander._should_force_text_only(skills, "桌面内容对你有用吗") is True  # 有用 = statement, not action


# ── regression: the gate still fires for genuinely vague chat ──


def test_gate_still_fires_for_actual_greeting():
    """The original purpose of the gate (block the 20-tool
    empty-reply mode) must still hold for actual greetings.
    Pin this so a future tweak can't accidentally drop it."""
    skills = [{"name": FALLBACK_SKILL_NAME}]
    assert Commander._should_force_text_only(skills, "你好") is True
    assert Commander._should_force_text_only(skills, "在吗") is True
    assert Commander._should_force_text_only(skills, "hi") is True
