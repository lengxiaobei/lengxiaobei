from __future__ import annotations

import asyncio

from backend.core.agent_types import RunState
from backend.core.commander import Commander
from backend.core.llm_loop_text import handle_text_only_reply
from backend.core.task_contract import TaskContract


class _Memory:
    def add_node(self, **kwargs):
        return 1

    def search(self, *args, **kwargs):
        return []

    def list_recent(self, *args, **kwargs):
        return []


def _strip(text: str) -> str:
    return text.strip()


def _feedback_contract() -> TaskContract:
    return TaskContract(
        objective="回复全都驴唇不对马嘴",
        kind="chat",
        capabilities=["conversation"],
        requires_tools=False,
        acceptance_checks=["直接回应用户对助手回复、体验或工作方式的反馈"],
        reason="user is giving feedback about assistant behavior, not requesting execution",
    )


def test_plain_feedback_bad_text_reprompts_for_real_judgment():
    samples = (
        "是，这怪我。",
        "确实弱智，上一条没接住你的点。你刚才说的是哪句？发来看看。",
        "不是你没说清楚。你刚才那句话，你真正想说的是什么？我重新听一遍。",
    )

    for sample in samples:
        state = RunState(round_num=1)
        decision = handle_text_only_reply(
            llm_response=sample,
            state=state,
            task_contract=_feedback_contract(),
            max_tool_rounds=3,
            strip_tool_tags=_strip,
            looks_like_unfulfilled_intent=lambda _text: False,
            looks_like_deferred_tool_offer=lambda _text: False,
        )

        assert decision.action == "continue", sample
        assert state._plain_feedback_quality_warned is True
        assert "回复质量不够" in state.conversation[-1]["content"]


def test_handle_message_plain_feedback_retries_bad_first_answer():
    calls = {"count": 0}

    async def _mock_llm(prompt="", system="", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return "是，这怪我。"
        assert history is not None
        assert "补一个具体判断" in history[-1]["content"]
        return "问题在这：我只认错但没判断错位来源，听起来还是在糊弄。"

    commander = Commander(dispatcher=None, memory=_Memory(), logger=None, llm_completer=_mock_llm)
    result = asyncio.run(commander.handle_message("回复全都驴唇不对马嘴"))

    assert calls["count"] == 2
    assert result["plan"]["intent"] == "chat"
    assert "错位来源" in result["text"]
    assert result["task_run"] is None

