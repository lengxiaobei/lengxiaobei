"""LLM-call stage for Commander's multi-turn loop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from backend.core.agent_types import RunState
from backend.core.task_contract import TaskContract
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


class LLMCallFailedError(Exception):
    """Raised when the LLM completer call fails."""

    def __init__(
        self,
        message: str,
        original_error: Exception | None = None,
        reason: str = "",
    ) -> None:
        super().__init__(message)
        self.original_error = original_error
        self.reason = reason


@dataclass
class LLMRoundResult:
    """Result of one prompt build + LLM call attempt inside the agent loop."""

    response: str
    system_prompt: str
    call_failed: bool = False
    failure_reply: str = ""


async def prepare_llm_round(
    *,
    recall: list[dict[str, Any]],
    session_context: str,
    state: RunState,
    task_contract: TaskContract | None,
    context_compressor: Any,
    estimate_conversation_tokens: Callable[[list[dict[str, str]]], int],
    build_agent_system_prompt: Callable[..., str],
    call_llm: Callable[[list[dict[str, str]], str], Awaitable[str]],
    format_llm_failure_reply: Callable[[str, str], str],
    logger: Any,
) -> LLMRoundResult:
    """Compress context, build prompt, and call the LLM for one loop round."""
    if context_compressor and (
        len(state.conversation) > 10
        or estimate_conversation_tokens(state.conversation) > 8000
    ):
        state.conversation = await context_compressor.maybe_compress(state.conversation)

    system_prompt = build_agent_system_prompt(
        recall,
        phase=state.phase,
        state=state,
        session_context=session_context,
        task_contract=task_contract,
    )
    failure_reply = ""
    for attempt in range(3):
        try:
            response = await call_llm(state.conversation, system_prompt)
            return LLMRoundResult(response=response, system_prompt=system_prompt)
        except LLMCallFailedError as exc:
            from backend.core.llm.error_classifier import classify_api_error
            classified = classify_api_error(exc.original_error or exc, 0)
            reason = exc.reason or classified.reason.value
            logger.warning(
                "LLM call failed (attempt %d): %s — %s",
                attempt + 1,
                reason,
                classified.message[:100],
            )

            if classified.should_compress and context_compressor:
                logger.info(
                    "Triggering context compression due to %s",
                    reason,
                )
                state.conversation = await context_compressor.maybe_compress(state.conversation)
                system_prompt = build_agent_system_prompt(
                    recall,
                    phase=state.phase,
                    state=state,
                    session_context=session_context,
                    task_contract=task_contract,
                )
                continue

            failure_reply = format_llm_failure_reply(
                reason,
                classified.message,
            )
            if classified.retryable and classified.retry_after_seconds > 0:
                await asyncio.sleep(min(classified.retry_after_seconds, 30))
                continue
            break

    return LLMRoundResult(
        response="",
        system_prompt=system_prompt,
        call_failed=bool(failure_reply),
        failure_reply=failure_reply,
    )


async def settle_empty_llm_response(
    *,
    state: RunState,
    llm_round: LLMRoundResult,
    call_llm: Callable[[list[dict[str, str]], str], Awaitable[str]],
    fallback_reply_from_tool_observations: Callable[[list[dict[str, Any]]], str],
) -> None:
    """Turn an empty LLM response into a final reply for this loop."""
    if state.round_num == 1 and state.tool_observations:
        summary_conv = list(state.conversation)
        summary_conv.append({
            "role": "user",
            "content": "请基于上方工具执行结果，用中文给出简洁的总结和结论。",
        })
        try:
            retry = await call_llm(summary_conv, llm_round.system_prompt)
        except LLMCallFailedError:
            retry = ""
        if retry and retry.strip():
            state.final_reply = retry.strip()
            return

    state.final_reply = fallback_reply_from_tool_observations(state.tool_observations)
    if not state.final_reply:
        state.final_reply = (
            llm_round.failure_reply
            if llm_round.call_failed
            else EMPTY_ASSISTANT_REPLY
        )
