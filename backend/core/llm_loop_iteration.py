"""One tool-call iteration for Commander's multi-turn loop."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from backend.core.agent_types import AgentConfig, PHASE_TRANSITIONS, Phase, RunState
from backend.core.llm_loop_tools import execute_tool_calls
from backend.core import response_formatting as reply_formatter


IterationAction = Literal["continue", "break"]


@dataclass(frozen=True)
class ToolIterationDecision:
    """How the caller should proceed after a tool-call iteration."""

    action: IterationAction


async def handle_tool_call_iteration(
    *,
    llm_response: str,
    tool_calls: list[dict[str, Any]],
    state: RunState,
    config: AgentConfig,
    matched_skills: list[Any],
    trace: Any,
    execute_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
    tool_guardrail: Any,
    strip_tool_tags: Callable[[str], str],
    is_blind_tool_batch: Callable[..., bool],
    plan_first_prompt: Callable[[], str],
    fallback_reply_from_tool_observations: Callable[..., str],
) -> ToolIterationDecision:
    """Run one model-requested tool batch and mutate ``state`` with the result."""
    tool_calls = _apply_batch_cap(
        llm_response=llm_response,
        tool_calls=tool_calls,
        state=state,
        config=config,
    )
    step_id = _trace_step(
        llm_response=llm_response,
        tool_calls=tool_calls,
        state=state,
        trace=trace,
        strip_tool_tags=strip_tool_tags,
    )

    if is_blind_tool_batch(
        tool_calls=tool_calls,
        reasoning_text=strip_tool_tags(llm_response),
        round_num=state.round_num,
        matched_skills=matched_skills,
    ):
        state.conversation.append({"role": "assistant", "content": llm_response})
        state.conversation.append({"role": "user", "content": plan_first_prompt()})
        return ToolIterationDecision(action="continue")

    state.conversation.append({"role": "assistant", "content": llm_response})

    diagnose_decision = _handle_diagnose_repeat(
        tool_calls=tool_calls,
        state=state,
        fallback_reply_from_tool_observations=fallback_reply_from_tool_observations,
    )
    if diagnose_decision:
        return diagnose_decision

    cumulative_decision, tool_calls = _apply_cumulative_cap(
        tool_calls=tool_calls,
        state=state,
        tool_guardrail=tool_guardrail,
    )
    if cumulative_decision:
        return cumulative_decision

    execution = await execute_tool_calls(
        tool_calls=tool_calls,
        state=state,
        step_id=step_id,
        execute_tool=execute_tool,
        trace=trace,
        tool_guardrail=tool_guardrail,
    )
    tool_results_text = execution.tool_results_text

    stop_decision = _handle_repetition_after_execution(state, tool_guardrail)
    if stop_decision:
        return stop_decision

    stuck_msg = state.check_stuck()
    if stuck_msg:
        if state.stuck_warning_issued:
            state.final_reply = reply_formatter.final_reply_from_observations_or_diagnostic(
                state.tool_observations,
                "这轮卡在重复动作上，已经停止继续重复。",
            )
            return ToolIterationDecision(action="break")
        state.stuck_warning_issued = True
        tool_results_text += f"\n⚠️ {stuck_msg}\n"

    budget_decision, tool_results_text = _apply_tool_budget(
        tool_results_text=tool_results_text,
        state=state,
        config=config,
        fallback_reply_from_tool_observations=fallback_reply_from_tool_observations,
    )
    if budget_decision:
        return budget_decision

    state.conversation.append({"role": "user", "content": tool_results_text})
    _advance_phase(state, has_failures=execution.has_failures)
    return ToolIterationDecision(action="continue")


def _apply_batch_cap(
    *,
    llm_response: str,
    tool_calls: list[dict[str, Any]],
    state: RunState,
    config: AgentConfig,
) -> list[dict[str, Any]]:
    if len(tool_calls) <= config.max_tools_per_batch or getattr(state, "_batch_cap_warned", False):
        return tool_calls

    kept = tool_calls[: config.max_tools_per_batch]
    refused = tool_calls[config.max_tools_per_batch :]
    refused_names = sorted({tc["name"] for tc in refused})
    state.conversation.append({"role": "assistant", "content": llm_response})
    for tc in refused:
        state.record_tool_call(tc["name"], tc["args"], ok=False)
    state._batch_cap_warned = True
    state.conversation.append({
        "role": "user",
        "content": (
            f"⚠️ 单轮工具调用数量超限：本次 response 含 {len(tool_calls)} 个 tool_call，"
            f"超过上限 {config.max_tools_per_batch}。仅前 {len(kept)} 个会被执行；"
            f"{'/'.join(refused_names) or '其余'} 已被拒绝。"
            "请基于已执行工具的结果，缩小本轮范围后再继续；若本轮工具不够，下一轮可以再补。"
        ),
    })
    return kept


def _trace_step(
    *,
    llm_response: str,
    tool_calls: list[dict[str, Any]],
    state: RunState,
    trace: Any,
    strip_tool_tags: Callable[[str], str],
) -> str:
    if tool_calls:
        tool_names = ", ".join(tc.get("name", "?") for tc in tool_calls[:3])
        if len(tool_calls) > 3:
            tool_names += f"…(+{len(tool_calls) - 3})"
        step_summary = f"{state.phase.value}: {tool_names}"
    else:
        preview = strip_tool_tags(llm_response).strip().replace("\n", " ")[:80]
        step_summary = f"{state.phase.value}: {preview or '(空)'}"

    if not trace or not state.run_id:
        return ""
    return trace.trace_add_step(
        state.run_id,
        state.round_num,
        phase=state.phase.value,
        summary=step_summary,
        tool_calls_count=len(tool_calls),
    )


def _handle_diagnose_repeat(
    *,
    tool_calls: list[dict[str, Any]],
    state: RunState,
    fallback_reply_from_tool_observations: Callable[..., str],
) -> ToolIterationDecision | None:
    overused = state.diagnose_phase_repeats(max_calls=3)
    if not (overused and any(tc["name"] == overused for tc in tool_calls)):
        return None

    for tc in tool_calls:
        state.record_tool_call(tc["name"], tc["args"], ok=False)

    if getattr(state, "_diagnose_repeat_warned", False):
        state.final_reply = (
            "这轮卡在同一个动作上，继续重复也不会更接近结果。"
            "我先把已经拿到的内容列出来：\n\n"
            f"{fallback_reply_from_tool_observations(state.tool_observations)}"
        ).strip()
        return ToolIterationDecision(action="break")

    state._diagnose_repeat_warned = True
    state.conversation.append({
        "role": "user",
        "content": (
            f"⚠️ DIAGNOSE 阶段检测到 {overused} 即将被第 3 次调用，本次调用被拒绝。"
            "请换工具 / 换参数 / 改用其他方式，或直接基于已有工具结果用中文给出最终答案。"
            "若再次尝试同一工具，loop 将强制收尾。"
        ),
    })
    return ToolIterationDecision(action="continue")


def _apply_cumulative_cap(
    *,
    tool_calls: list[dict[str, Any]],
    state: RunState,
    tool_guardrail: Any,
) -> tuple[ToolIterationDecision | None, list[dict[str, Any]]]:
    kept_calls: list[dict[str, Any]] = []
    refused_summary: dict[str, int] = {}
    for tc in tool_calls:
        decision = tool_guardrail.before_call(tc["name"], tc["args"])
        if not (
            decision.action in ("block", "halt")
            and decision.code == "cumulative_cap"
        ):
            kept_calls.append(tc)
            continue
        refused_summary[tc["name"]] = decision.count

    if not refused_summary:
        return None, kept_calls

    for tc in tool_calls:
        state.record_tool_call(tc["name"], tc["args"], ok=False)
    overused_for_msg = ", ".join(f"{n}({c}次)" for n, c in refused_summary.items())
    refused_names = sorted(refused_summary.keys())
    if getattr(state, "_cumulative_warned", False):
        state.final_reply = reply_formatter.final_reply_from_observations_or_diagnostic(
            state.tool_observations,
            "这轮卡在重复动作上，已经停止继续重复。",
        )
        return ToolIterationDecision(action="break"), kept_calls

    state._cumulative_warned = True
    state.conversation.append({
        "role": "user",
        "content": (
            f"⚠️ 工具累计调用超限：{overused_for_msg}。本次涉及 "
            f"{'/'.join(refused_names)} 的调用被拒绝。"
            "请换工具 / 改用其他方式 / 直接基于已有工具结果用中文给出最终答案。"
            "若再次尝试同一工具，loop 将强制收尾。"
        ),
    })
    return ToolIterationDecision(action="continue"), kept_calls


def _handle_repetition_after_execution(
    state: RunState,
    tool_guardrail: Any,
) -> ToolIterationDecision | None:
    if tool_guardrail.halt_decision is None:
        return None
    state.final_reply = reply_formatter.final_reply_from_observations_or_diagnostic(
        state.tool_observations,
        "这轮卡在重复动作上，已经停止继续重复。",
    )
    return ToolIterationDecision(action="break")


def _apply_tool_budget(
    *,
    tool_results_text: str,
    state: RunState,
    config: AgentConfig,
    fallback_reply_from_tool_observations: Callable[..., str],
) -> tuple[ToolIterationDecision | None, str]:
    total_calls = len(state.all_tool_calls)
    if total_calls >= config.max_tool_calls_per_turn:
        state.final_reply = fallback_reply_from_tool_observations(
            state.tool_observations,
            reason=(
                f"我已经连续执行了 {total_calls} 步（上限 {config.max_tool_calls_per_turn}），"
                "继续重复不划算；先把可确认的结果给你："
            ),
        )
        return ToolIterationDecision(action="break"), tool_results_text

    if total_calls >= config.synthesize_nudge_threshold and not getattr(
        state,
        "_synthesize_nudged",
        False,
    ):
        state._synthesize_nudged = True
        tool_results_text += (
            f"\n📌 提示：已使用 {total_calls} 个工具结果，请基于以上信息"
            "用中文给出简洁的最终答案，不要再调用工具。\n"
        )
    return None, tool_results_text


def _advance_phase(state: RunState, *, has_failures: bool) -> None:
    if has_failures and state.phase == Phase.VERIFY:
        if state.should_force_reflect:
            state.transition(Phase.REFLECT)
        else:
            state.transition(Phase.DIAGNOSE)
    elif not has_failures and state.phase == Phase.VERIFY:
        state.transition(Phase.REFLECT)
    else:
        state.transition(PHASE_TRANSITIONS.get(state.phase, Phase.EXECUTE))
