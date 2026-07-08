from __future__ import annotations

from backend.core.agent_types import RunState
from backend.core.llm_loop_text import handle_text_only_reply
from backend.core.loop_guardrails import looks_like_deferred_tool_offer
from backend.core.task_contract import TaskContract


def _strip(text: str) -> str:
    return text.strip()


def _contract() -> TaskContract:
    return TaskContract(
        objective="读取项目文件并总结",
        kind="local_work",
        capabilities=["filesystem"],
        requires_tools=True,
        preferred_tools=["filesystem_read"],
    )


def test_text_only_required_tool_turn_gets_one_reprompt_before_stalling():
    state = RunState(round_num=1)

    first = handle_text_only_reply(
        llm_response="我来查看一下文件",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert first.action == "continue"
    assert state._task_contract_warned is True
    assert state.conversation[-2] == {"role": "assistant", "content": "我来查看一下文件"}
    assert "用户要的是实际处理" in state.conversation[-1]["content"]
    assert "filesystem_read" in state.conversation[-1]["content"]
    assert "任务契约" not in state.conversation[-1]["content"]
    assert "请二选一" not in state.conversation[-1]["content"]

    second = handle_text_only_reply(
        llm_response="我还是先说明一下",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert second.action == "break"
    assert "没有真正执行" in state.final_reply
    assert "模型" not in state.final_reply
    assert "这轮没有真正动手" not in state.final_reply


def test_text_only_unfulfilled_intent_gets_reprompt():
    state = RunState(round_num=1)

    decision = handle_text_only_reply(
        llm_response="让我搜索一下",
        state=state,
        task_contract=None,
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda text: "搜索" in text,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert decision.action == "continue"
    assert state._unfulfilled_intent_warned is True
    assert "没有真的调用工具" in state.conversation[-1]["content"]
    assert "本轮必须" not in state.conversation[-1]["content"]


def test_repeated_text_only_unfulfilled_intent_stops_without_leaking_promise():
    state = RunState(round_num=2)
    state._unfulfilled_intent_warned = True

    decision = handle_text_only_reply(
        llm_response="抱歉，我现在重新查，按格式补完整。",
        state=state,
        task_contract=None,
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda text: "重新查" in text,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert decision.action == "break"
    assert "没有实际执行" in state.final_reply
    assert "我现在重新查" not in state.final_reply


def test_repeated_plain_chat_unfulfilled_intent_answers_directly():
    state = RunState(round_num=2)
    state._unfulfilled_intent_warned = True
    contract = TaskContract(
        objective="看看你这回复哪里不对",
        kind="chat",
        capabilities=["conversation"],
        requires_tools=False,
    )

    decision = handle_text_only_reply(
        llm_response="正确做法是现在就真去查一下：",
        state=state,
        task_contract=contract,
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda text: "查一下" in text,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert decision.action == "break"
    assert "直接接住你的话" in state.final_reply
    assert "请把" not in state.final_reply
    assert "目标" not in state.final_reply


def test_text_only_deferred_tool_offer_after_observations_gets_reprompt():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "web_search", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="要不要我继续用 web_fetch 点开看看？",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=lambda text: "要不要我" in text,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warned is True
    assert "能直接做的下一步又交还给用户" in state.conversation[-1]["content"]
    assert "本轮任务" not in state.conversation[-1]["content"]


def test_text_only_direction_choice_after_observations_gets_reprompt():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="要不要我先按这个框架把 commander.py 当前 9 块职责的代码边界找出来？",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warned is True
    assert "能直接做的下一步又交还给用户" in state.conversation[-1]["content"]


def test_text_only_action_permission_after_observations_gets_reprompt():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="要我先跑这两组数据吗？跑完就能告诉你真正该合并还是继续拆。",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warned is True
    assert "能直接做的下一步又交还给用户" in state.conversation[-1]["content"]


def test_text_only_direction_listing_question_after_observations_gets_reprompt():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="要不要我先列 commander.py 当前的职责清单，标出哪几块是本不该在那的？",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warned is True
    assert "能直接做的下一步又交还给用户" in state.conversation[-1]["content"]


def test_text_only_immediate_action_question_after_observations_gets_reprompt():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="要我现在就照这个方案动 commander.py 吗？只动这一个文件。",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warned is True
    assert "能直接做的下一步又交还给用户" in state.conversation[-1]["content"]


def test_text_only_bare_action_question_after_observations_gets_reprompt():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response=(
            "建议下一步：直接跑一次端到端冒烟，把输出贴回来，我看哪段话还像审计腔。\n\n"
            "要我跑吗？"
        ),
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warned is True
    assert "能直接做的下一步又交还给用户" in state.conversation[-1]["content"]


def test_repeated_deferred_tool_offer_after_observations_gets_reprompt_again():
    state = RunState(round_num=3)
    state._deferred_tool_offer_warned = True
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="需要我下次接着读 commander.py 做这个标注吗？",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=5,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "continue"
    assert state._deferred_tool_offer_warning_count == 1
    assert "不要再问用户是否继续" in state.conversation[-1]["content"]


def test_deferred_tool_offer_at_round_limit_drops_permission_tail():
    state = RunState(round_num=3)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response=(
            "根因清楚了：commander.py 没变小，是因为主循环调度还留在原地。\n\n"
            "要我现在就照这个方案动 commander.py 吗？只动这一个文件。"
        ),
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "break"
    assert state.final_reply == "根因清楚了：commander.py 没变小，是因为主循环调度还留在原地。"
    assert "要我现在" not in state.final_reply


def test_deferred_direction_choice_at_round_limit_drops_choice_tail():
    state = RunState(round_num=3)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response=(
            "根因清楚了：commander.py 没变小，是因为新增决策点持续回填。\n\n"
            "要先做 1 还是 2？做 1 我读 handle_message，做 2 我列新增决策点。"
        ),
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "break"
    assert state.final_reply == "根因清楚了：commander.py 没变小，是因为新增决策点持续回填。"
    assert "还是" not in state.final_reply


def test_deferred_tool_offer_at_round_limit_uses_honest_fallback_when_only_handoff():
    state = RunState(round_num=3)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response="要我现在就照这个方案动 commander.py 吗？",
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "break"
    assert "把动作确认交回给用户" in state.final_reply
    assert "要我现在" not in state.final_reply


def test_deferred_bare_action_question_at_round_limit_drops_choice_tail():
    state = RunState(round_num=3)
    state.tool_observations.append({"tool": "shell_readonly", "args": {}, "result": {"ok": True}})

    decision = handle_text_only_reply(
        llm_response=(
            "已经看过最近提交和文件结构，主要问题还在任务收尾文案。\n\n"
            "建议下一步：直接跑一次端到端冒烟，把输出贴回来，我看哪段话还像审计腔。要我跑吗？"
        ),
        state=state,
        task_contract=_contract(),
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=looks_like_deferred_tool_offer,
    )

    assert decision.action == "break"
    assert state.final_reply == "已经看过最近提交和文件结构，主要问题还在任务收尾文案。"
    assert "要我跑吗" not in state.final_reply
    assert "贴回来" not in state.final_reply


def test_text_only_with_observations_becomes_final_reply():
    state = RunState(round_num=2)
    state.tool_observations.append({"tool": "filesystem_read", "args": {}, "result": "ok"})

    decision = handle_text_only_reply(
        llm_response="  已经读完，结论如下  ",
        state=state,
        task_contract=None,
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert decision.action == "break"
    assert state.final_reply == "已经读完，结论如下"


def test_text_only_chat_without_observations_breaks_without_forcing_final_reply():
    state = RunState(round_num=1)

    decision = handle_text_only_reply(
        llm_response="你好",
        state=state,
        task_contract=None,
        max_tool_rounds=3,
        strip_tool_tags=_strip,
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=lambda _text: False,
    )

    assert decision.action == "break"
    assert decision.stripped_reply == "你好"
    assert state.final_reply == ""
