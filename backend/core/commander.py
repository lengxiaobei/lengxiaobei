"""Unified commander — the single conversation handler for LengXiaobei.

Uses a single Hermes-style loop:

    message → intent routing → [static reply | multi-turn LLM loop] → memory → response

Static intents (greeting, capability, etc.) get deterministic replies.
Everything else enters a multi-turn loop where the LLM calls tools,
sees results, and iterates until done.

参考来源：
- OpenClaw：Gateway 将多渠道消息交给 Commander，Commander 规划再交给 Dispatcher。
- OpenHuman：规划前先检索长期记忆，把记忆树作为上下文血脉。
- Hermes：单循环 — 感知→思考→行动→反思→技能沉淀。
"""

from __future__ import annotations

import asyncio
import logging
import inspect
import json
import time
from dataclasses import asdict
from typing import Any

from backend.config import PROJECT_ROOT, get_settings
from backend.core.agent_types import (
    AgentConfig, Phase, RunState, ToolSpec, TOOL_RESULT_TEMPLATE, PHASE_TRANSITIONS,
)
from backend.core.code_tasks import (
    run_code_engineer_task,
    run_split_small_task,
    run_verify_previous_task,
)
from backend.core.direct_turns import DIRECT_TURN_INTENTS, run_direct_turn
from backend.core.desktop_docs import (
    run_desktop_doc_assessment,
)
from backend.core.fast_research import (
    run_fast_research,
)
from backend.core.local_doc_shortcuts import (
    LOCAL_DOC_SHORTCUTS,
    check_local_doc,
)
from backend.core import failure_reflection
from backend.core import intent_router
from backend.core import loop_guardrails
from backend.core import task_feedback
from backend.core import tool_calling
from backend.core.intent_router import TaskPlan
from backend.core.local_artifacts import (
    run_install_recent_artifact,
    run_local_html_artifact,
    run_local_markdown_artifact,
    run_open_recent_artifact,
    run_remove_recent_artifact,
)
from backend.core.project_checks import (
    run_project_check,
)
from backend.core import prompting as prompt_builder
from backend.core import response_formatting as reply_formatter
from backend.core.static_intents import STATIC_INTENT_TABLE
from backend.core.stream_events import emit_stream_event
from backend.core.task_contract import (
    TaskContract,
    assess_task_result,
    format_task_contract_for_prompt,
    infer_task_contract,
)
from backend.core.task_run import task_run_from_assessment
from backend.core.tool_guardrails import (
    ToolCallGuardrailConfig,
    ToolCallGuardrailController,
)


class LLMCallFailedError(Exception):
    """Raised when the LLM completer call fails."""

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message)
        self.original_error = original_error


# Intents that always get deterministic replies (never enter LLM loop)
DETERMINISTIC_INTENTS = {
    "greeting", "capability", "self_capability", "self_activity",
    "terminal_interaction", "ui_optimization", "reference_gap",
    "model_info", "gateway_restart", "reply_quality_feedback",
}



def _is_tool_failure(obs: dict[str, Any]) -> bool:
    """Check if a tool observation represents a failure."""
    result = obs.get("result", {})
    return isinstance(result, dict) and bool(result.get("error"))


class Commander:
    """Unified conversation handler with integrated multi-turn agent loop."""

    def __init__(
        self,
        dispatcher: Any,
        memory: Any,
        logger: Any,
        *,
        user_profile: Any | None = None,
        tools: dict[str, Any] | None = None,
        tool_registry: Any | None = None,
        llm_completer: Any = None,
        trace_backend: Any = None,
        context_compressor: Any = None,
        fact_extractor: Any = None,
        skill_library: Any = None,
        config: AgentConfig | None = None,
    ):
        self.dispatcher = dispatcher
        self.memory = memory
        self.logger = logger or logging.getLogger("commander")
        self.user_profile = user_profile

        # Agent loop infrastructure
        self.tool_registry = tool_registry
        self.tools: dict[str, Any] = tools or {}
        self.tool_specs: dict[str, ToolSpec] = {}
        self.llm_completer = llm_completer
        self.trace = trace_backend
        self.context_compressor = context_compressor
        self.fact_extractor = fact_extractor
        # SKILL.md library — matched playbooks get injected into the
        # system prompt at the top of every turn (see _build_volatile_prompt).
        self.skill_library = skill_library
        # Per-turn scratch: list of Skill objects matched for the
        # current user message.  Reset at the start of handle_message.
        self._matched_skills: list[Any] = []
        self.config = config or AgentConfig()

        # Session state
        self._turn_count: int = 0
        self._active_goals: list[dict[str, Any]] = []

        # System prompt cache (stable tier — rebuilt only when tools change)
        self._cached_prompt_stable: str = ""
        self._cached_tool_count: int = 0

    async def handle_message(
        self,
        text: str,
        channel: str = "web",
        session_context: str = "",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """处理单轮消息 — 唯一入口。

        静态意图直接回复；其他进入 Hermes 风格多轮 LLM 循环。

        ``session_id`` is propagated into the trace row so the trace
        console can scope a view to a single chat session.
        """
        started = time.time()
        self._turn_count += 1

        # Reset per-turn skill matches before doing anything else.
        self._matched_skills = []
        if self.skill_library:
            try:
                self._matched_skills = self.skill_library.match(text, top_k=2) or []
            except Exception as exc:  # noqa: BLE001 — never let skill matching kill a turn
                self.logger.warning("skill match failed: %s", exc)
            # bump_use on every match — match()-driven injection IS usage
            # (the agent is about to act on the playbook).  Best-effort:
            # a telemetry failure must not break the chat turn.
            if self._matched_skills:
                try:
                    from backend.skills import usage as _skill_usage
                    for _sk in self._matched_skills:
                        _skill_usage.bump_use(self.skill_library.root, _sk.name)
                except Exception:  # noqa: BLE001
                    pass

        # 1. Write user message to memory
        self.memory.add_node(
            content=text,
            node_type="conversation",
            metadata={
                "role": "user", "channel": channel, "turn": self._turn_count,
                "skill_hits": [s.name for s in self._matched_skills],
            },
            summary=text[:120],
        )

        # 2. Recall relevant memory
        recall = self._recall_context(text)

        # 3. Intent routing
        plan = self._plan(text, session_context=session_context)
        task_contract = infer_task_contract(text)
        stream_task_metadata = self._should_stream_task_metadata(plan, task_contract)
        if stream_task_metadata:
            emit_stream_event("turn.contract", task_contract.as_dict())
            self._emit_task_progress(plan, "planned")

        # 4. Dispatch
        tool_obs: list[dict[str, Any]] = []
        if stream_task_metadata:
            self._emit_task_progress(plan, "executing")
        if plan.intent in DETERMINISTIC_INTENTS:
            # Truly static intents get deterministic replies without LLM
            reply, observation = await self._deterministic_dispatch(plan, text, recall, session_context)
            tool_calls = []
            iterations = 0
            run_id = ""
        elif plan.intent in DIRECT_TURN_INTENTS:
            direct = await run_direct_turn(
                plan=plan,
                user_text=text,
                execute_tool=self._execute_tool,
            )
            reply = direct.reply
            observation = direct.observation
            tool_calls = direct.tool_calls
            iterations = direct.iterations
            run_id = direct.run_id
        elif plan.intent == "desktop_doc_assessment":
            reply, tool_calls, tool_obs = await self._run_desktop_doc_assessment(text, plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "local_html_artifact":
            reply, tool_calls, tool_obs = await self._run_local_html_artifact(text, plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "local_markdown_artifact":
            reply, tool_calls, tool_obs = await self._run_local_markdown_artifact(text, plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "open_recent_artifact":
            reply, tool_calls, tool_obs = await self._run_open_recent_artifact(plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "install_recent_artifact":
            reply, tool_calls, tool_obs = await self._run_install_recent_artifact(plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "remove_recent_artifact":
            reply, tool_calls, tool_obs = await self._run_remove_recent_artifact(plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "project_check":
            reply, tool_calls, tool_obs = await run_project_check(plan, self._execute_tool)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "code_engineer_task":
            reply, tool_calls, tool_obs = await self._run_code_engineer_task(text, plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "split_small_task":
            reply, tool_calls, tool_obs = await self._run_split_small_task(text, plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "verify_previous_task":
            reply, tool_calls, tool_obs = await self._run_verify_previous_task(plan)
            observation = None
            iterations = 0
            run_id = ""
        elif plan.intent == "fast_research":
            reply, tool_calls, tool_obs = await run_fast_research(
                str(plan.args.get("query") or text),
                execute_tool=self._execute_tool,
                unwrap_tool_payload=self._unwrap_tool_payload,
                extract_web_search_items=self._extract_web_search_items,
                synthesize_answer=self._synthesize_answer_from_tool_observations,
                fallback_reply=self._fallback_reply_from_tool_observations,
            )
            observation = None
            iterations = 0
            run_id = ""
        else:
            # Everything else enters the multi-turn LLM loop — the model
            # decides what tools to use via the system prompt.
            reply, tool_calls, iterations, run_id, tool_obs = await self._run_llm_loop(
                text, recall, channel, session_context, session_id=session_id,
                task_contract=task_contract,
            )
            observation = None

        if stream_task_metadata:
            self._emit_task_progress(plan, "verifying")
        reply = self._sanitize_assistant_reply(reply, text)
        all_observations = (
            tool_obs
            if observation is None
            else [{"tool": plan.tool, "args": plan.args, "result": observation}]
        )
        assessment_contract = self._assessment_contract_for_plan(plan, task_contract)
        task_assessment = assess_task_result(assessment_contract, all_observations, reply)
        reply = self._compact_general_task_reply(
            plan,
            assessment_contract,
            task_assessment,
            reply,
        )
        task_run = task_run_from_assessment(
            run_id=run_id or f"turn-{self._turn_count}-{int(started * 1000)}",
            session_id=session_id,
            objective=assessment_contract.objective,
            kind=assessment_contract.kind,
            plan_steps=assessment_contract.acceptance_checks,
            assessment=task_assessment,
            user_result=reply,
            plan_intent=plan.intent,
            plan_args=plan.args,
            internal={
                "run_id": run_id,
                "tool_call_count": len(tool_calls),
                "iterations": iterations,
            },
        )
        expose_task_metadata = self._should_expose_task_metadata(
            plan,
            assessment_contract,
            task_assessment,
        )
        public_task_contract = assessment_contract.as_dict() if expose_task_metadata else None
        public_task_assessment = task_assessment.as_dict() if expose_task_metadata else None
        public_task_run = task_run.to_public_dict() if expose_task_metadata else None

        # 6. Write assistant reply to memory
        self.memory.add_node(
            content=reply,
            node_type="conversation",
            metadata={"role": "assistant", "channel": channel, "intent": plan.intent,
                       "tool_calls": tool_calls, "iterations": iterations},
            summary=reply[:120],
        )

        # 6. Extract facts (synchronous — results feed into reflection)
        extracted_facts = []
        if self.fact_extractor and reply:
            try:
                extracted_facts = await self.fact_extractor.maybe_extract(text, reply[:1000])
            except Exception:
                pass

        # 7. Post-interaction reflection: record/attribute outcomes only.
        #    Skill generation is intentionally not part of the chat loop.
        reflection = await self._post_interaction_reflect(
            text, reply, plan, all_observations, extracted_facts,
        )
        if expose_task_metadata:
            emit_stream_event("turn.assessment", task_assessment.as_dict())
            emit_stream_event("turn.task_run", task_run.to_public_dict())
        if stream_task_metadata:
            self._emit_task_progress(
                plan,
                "done",
                status=str(task_assessment.status or ""),
            )

        elapsed_ms = (time.time() - started) * 1000
        return {
            "text": reply,
            "plan": asdict(plan),
            "task_contract": public_task_contract,
            "task_assessment": public_task_assessment,
            "task_run": public_task_run,
            "observation": observation,
            "recall": recall,
            "tool_calls": tool_calls,
            "iterations": iterations,
            "elapsed_ms": elapsed_ms,
            "run_id": run_id,
            "reflection": reflection,
            # Names of SKILL.md playbooks injected into this turn's
            # system prompt — surfaced so the trace + frontend can
            # show which skill (if any) helped shape the answer.
            "skill_hits": [s.name for s in self._matched_skills],
        }

    @staticmethod
    def _should_stream_task_metadata(plan: TaskPlan, contract: TaskContract) -> bool:
        """Only foreground work should get task progress in the chat UI."""
        if plan.intent in DETERMINISTIC_INTENTS:
            return False
        return bool(plan.intent != "chat" and contract.requires_tools)

    @staticmethod
    def _should_expose_task_metadata(
        plan: TaskPlan,
        contract: TaskContract,
        assessment: Any,
    ) -> bool:
        """Hide internal task bookkeeping for ordinary conversational turns."""
        status = str(getattr(assessment, "status", "") or "")
        if plan.intent in DETERMINISTIC_INTENTS:
            return False
        if contract.kind == "chat" and status == "answered":
            return False
        return True

    @staticmethod
    def _assessment_contract_for_plan(plan: TaskPlan, contract: TaskContract) -> TaskContract:
        return task_feedback.assessment_contract_for_plan(plan, contract)

    def _emit_task_progress(
        self,
        plan: TaskPlan,
        stage: str,
        *,
        status: str = "",
    ) -> None:
        task_feedback.emit_task_progress(plan, stage, status=status)

    @staticmethod
    def _task_progress_labels(plan: TaskPlan) -> dict[str, str]:
        return task_feedback.task_progress_labels(plan)

    @staticmethod
    def _task_progress_detail(plan: TaskPlan) -> str:
        return task_feedback.task_progress_detail(plan)

    def _compact_general_task_reply(
        self,
        plan: TaskPlan,
        contract: TaskContract,
        assessment: Any,
        reply: str,
    ) -> str:
        return task_feedback.compact_general_task_reply(
            plan,
            contract,
            assessment,
            reply,
        )

    @classmethod
    def _general_task_evidence_lines(cls, evidence: Any) -> list[str]:
        return task_feedback.general_task_evidence_lines(evidence)

    @staticmethod
    def _short_list(values: list[Any], *, limit: int = 3, width: int = 96) -> list[str]:
        return task_feedback.short_list(values, limit=limit, width=width)

    async def _deterministic_dispatch(
        self, plan: TaskPlan, text: str, recall: list[dict[str, Any]], session_context: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Handle deterministic intents and single-tool dispatch."""
        observation = None

        if plan.intent == "greeting":
            reply = self._greeting_reply()
        elif plan.intent == "capability":
            reply = self._capability_reply()
        elif plan.intent == "self_capability":
            reply = self._self_capability_reply()
        elif plan.intent == "self_activity":
            reply = self._self_activity_reply()
        elif plan.intent == "terminal_interaction":
            reply = self._terminal_interaction_reply()
        elif plan.intent == "ui_optimization":
            reply = self._ui_optimization_reply()
        elif plan.intent == "reference_gap":
            reply = self._reference_gap_reply()
        elif plan.intent == "model_info":
            reply = self._model_info_reply()
        elif plan.intent == "gateway_restart":
            reply = self._gateway_restart_reply()
        elif plan.intent == "reply_quality_feedback":
            reply = self._reply_quality_feedback_reply()
        else:
            # Should not reach here — all non-deterministic intents go to LLM loop
            reply = self._greeting_reply()

        return reply, observation

    # ------------------------------------------------------------------
    # Multi-turn execution loop
    # ------------------------------------------------------------------

    async def _run_llm_loop(
        self,
        text: str,
        recall: list[dict[str, Any]],
        channel: str,
        session_context: str,
        session_id: str | None = None,
        task_contract: TaskContract | None = None,
    ) -> tuple[str, list[dict[str, Any]], int, str, list[dict[str, Any]]]:
        """Run the multi-turn LLM loop.

        The model calls tools, sees results, and iterates until it produces
        a final text reply with no tool calls.  Phase transitions are soft
        guidance — the model decides when to stop.

        Returns (final_reply, tool_calls, iterations, run_id, tool_observations).
        """
        started = time.time()
        state = RunState(phase=Phase.DIAGNOSE, max_phase_failures=self.config.max_phase_failures)

        # Trace: start run.  ``session_id`` is the chat session this turn
        # belongs to — store it on the run so the console can group runs
        # by session later.
        if self.trace:
            state.run_id = self.trace.trace_start_run(text, channel, session_id=session_id)

        # Whole loop is wrapped so unhandled exceptions still flip the
        # trace row out of ``running`` instead of leaving it stuck.
        try:
            return await self._run_llm_loop_inner(
                text, recall, session_context, state, started,
                task_contract=task_contract,
            )
        except Exception as exc:
            if self.trace and state.run_id:
                try:
                    self.trace.trace_finish_run(
                        state.run_id,
                        status="failed",
                        final_reply=f"unhandled exception: {exc}"[:500],
                        total_tool_calls=len(state.all_tool_calls),
                        total_steps=state.round_num,
                        elapsed_ms=(time.time() - started) * 1000,
                    )
                except Exception:  # noqa: BLE001 — trace must never mask the original
                    pass
            raise

    async def _run_llm_loop_inner(
        self,
        text: str,
        recall: list[dict[str, Any]],
        session_context: str,
        state: "RunState",
        started: float,
        task_contract: TaskContract | None = None,
    ) -> tuple[str, list[dict[str, Any]], int, str, list[dict[str, Any]]]:
        """Body of ``_run_llm_loop`` — see wrapper above for try/finally."""

        state.conversation = [{"role": "user", "content": text}]
        llm_response = ""

        # Per-turn tool-call guardrail controller.  Built fresh
        # per turn so its counters start at zero.  Used as a
        # drop-in replacement for the inline
        # ``state.cross_phase_cumulative_overuse`` / future
        # ``state.check_stuck`` decisions (the state methods
        # remain for now — we layer the controller on top).
        tool_guardrail = ToolCallGuardrailController(
            self._build_tool_guardrail_config()
        )

        # Streaming: announce the turn so SSE subscribers can show
        # "thinking" immediately, before any LLM round-trip latency.
        emit_stream_event("turn.start", {
            "text": text[:200],
            "matched_skills": [s.name for s in self._matched_skills],
        })

        while state.round_num < self.config.max_tool_rounds:
            state.round_num += 1
            emit_stream_event("turn.iteration", {
                "round": state.round_num,
                "phase": state.phase.value if state.phase else "",
            })

            # Preflight: compress context if too many messages or tokens
            should_compress = False
            if self.context_compressor:
                if len(state.conversation) > 10:
                    should_compress = True
                elif self._estimate_conversation_tokens(state.conversation) > 8000:
                    should_compress = True
            if should_compress:
                state.conversation = await self.context_compressor.maybe_compress(state.conversation)

            # Build system prompt
            system_prompt = self._build_agent_system_prompt(
                recall, phase=state.phase, state=state,
                session_context=session_context,
                task_contract=task_contract,
            )

            # Call LLM with error classification and recovery
            llm_call_failed = False
            llm_failure_reply = ""
            llm_response = ""
            for _attempt in range(3):  # Max 3 retries for recoverable errors
                try:
                    llm_response = await self._call_llm(state.conversation, system_prompt)
                    break  # Success
                except LLMCallFailedError as exc:
                    from backend.core.llm.error_classifier import classify_api_error
                    classified = classify_api_error(exc.original_error or exc, 0)
                    self.logger.warning(
                        "LLM call failed (attempt %d): %s — %s",
                        _attempt + 1, classified.reason.value, classified.message[:100],
                    )

                    if classified.should_compress and self.context_compressor:
                        # Context overflow — compress and retry
                        self.logger.info("Triggering context compression due to %s", classified.reason.value)
                        state.conversation = await self.context_compressor.maybe_compress(state.conversation)
                        system_prompt = self._build_agent_system_prompt(
                            recall, phase=state.phase, state=state,
                            session_context=session_context,
                            task_contract=task_contract,
                        )
                        continue

                    if classified.retryable and classified.retry_after_seconds > 0:
                        await asyncio.sleep(min(classified.retry_after_seconds, 30))
                        continue

                    if not classified.retryable:
                        llm_call_failed = True
                        llm_failure_reply = self._format_llm_failure_reply(classified.reason.value, classified.message)
                        break

                    llm_call_failed = True
                    llm_failure_reply = self._format_llm_failure_reply(classified.reason.value, classified.message)
                    break

            # Handle empty response
            if not llm_response:
                if state.round_num == 1 and state.tool_observations:
                    # Had tool results but model returned empty — ask for summary
                    summary_conv = list(state.conversation)
                    summary_conv.append({"role": "user", "content": "请基于上方工具执行结果，用中文给出简洁的总结和结论。"})
                    try:
                        retry = await self._call_llm(summary_conv, system_prompt)
                    except LLMCallFailedError:
                        retry = ""
                    if retry and retry.strip():
                        state.final_reply = retry.strip()
                        break
                state.final_reply = self._fallback_reply_from_tool_observations(state.tool_observations)
                if not state.final_reply:
                    state.final_reply = llm_failure_reply if llm_call_failed else "模型返回了空内容。"
                break

            # Parse tool calls
            tool_calls = self._parse_tool_calls(llm_response)

            # ── General_task force-text-only gate ────────────────────
            # When ONLY the fallback skill is in play, the model
            # doesn't get to call tools on round 1 — its job is to
            # produce a plan, an analysis, or a clarification, in
            # text.  We strip any tool calls the model emitted and
            # treat the rest as the final reply.  This is structural,
            # not a prompt suggestion, because prompts are routinely
            # ignored.
            if (
                state.round_num == 1
                and tool_calls
                and self._should_force_text_only(self._matched_skills, text)
            ):
                text_only = self._strip_tool_tags(llm_response).strip()
                if text_only:
                    state.final_reply = text_only
                else:
                    state.final_reply = (
                        "我目前没有针对此任务的专用 skill，所以这次回答"
                        "先用文字形式说明——你可以把需求说得更具体一些，"
                        "或者直接告诉我你想做什么。"
                    )
                break

            # ── Per-batch tool-call cap ─────────────────────────
            # The model can emit 10+ tool calls in a single response
            # and the parser accepts all of them.  Without a cap,
            # they all run in parallel (or sequentially for mutating
            # ones) and the per-tool cumulative cap only kicks in
            # at the 5th call of any one tool — by then the burst
            # has already started.  This gate forces the model to
            # chunk its work: keep the first
            # ``max_tools_per_batch`` calls, refuse the rest with
            # a strong warning, and let it plan the next round
            # based on what it just saw.
            if (
                len(tool_calls) > self.config.max_tools_per_batch
                and not getattr(state, "_batch_cap_warned", False)
            ):
                kept = tool_calls[: self.config.max_tools_per_batch]
                refused = tool_calls[self.config.max_tools_per_batch :]
                refused_names = sorted({tc["name"] for tc in refused})
                # Persist the FULL batch (kept + refused) as the
                # assistant turn so the model sees its own
                # reasoning on the next round.  The refused ones
                # are recorded with ok=False so the cumulative
                # counter still climbs if the model keeps
                # retrying them in subsequent batches.
                state.conversation.append({
                    "role": "assistant",
                    "content": llm_response,
                })
                for tc in refused:
                    state.record_tool_call(tc["name"], tc["args"], ok=False)
                state._batch_cap_warned = True
                state.conversation.append({
                    "role": "user",
                    "content": (
                        f"⚠️ 单轮工具调用数量超限：本次 response 含 "
                        f"{len(tool_calls)} 个 tool_call，超过上限 "
                        f"{self.config.max_tools_per_batch}。"
                        f"仅前 {len(kept)} 个会被执行；"
                        f"{'/'.join(refused_names) or '其余'} 已被拒绝。"
                        "请基于已执行工具的结果，缩小本轮范围后再继续；"
                        "若本轮工具不够，下一轮可以再补。"
                    ),
                })
                tool_calls = kept

            # Build a one-liner describing this step for the trace panel.
            # The trace UI collapses steps by phase, but a short summary
            # helps the user scan "what happened" without expanding each row.
            if tool_calls:
                tool_names = ", ".join(tc.get("name", "?") for tc in tool_calls[:3])
                if len(tool_calls) > 3:
                    tool_names += f"…(+{len(tool_calls) - 3})"
                step_summary = f"{state.phase.value}: {tool_names}"
            else:
                # Text-only step — take the first 80 chars of the model's reply
                preview = self._strip_tool_tags(llm_response).strip().replace("\n", " ")[:80]
                step_summary = f"{state.phase.value}: {preview or '(空)'}"

            # Trace: record step
            step_id = ""
            if self.trace and state.run_id:
                step_id = self.trace.trace_add_step(
                    state.run_id, state.round_num,
                    phase=state.phase.value,
                    summary=step_summary,
                    tool_calls_count=len(tool_calls),
                )

            # ── No tool calls → model produced a text reply ──────────
            if not tool_calls:
                stripped_reply = self._strip_tool_tags(llm_response)

                # ── Task-contract guard ─────────────────────────────
                # If the deterministic contract says this is an action
                # turn (research / local file work / code work / browser
                # work), a text-only answer is not a completed task.  We
                # re-prompt once with the concrete capability contract;
                # if the model still refuses to act, mark the turn
                # stalled instead of letting a pleasant but empty answer
                # pass as work.
                if (
                    task_contract
                    and task_contract.requires_tools
                    and not state.tool_observations
                ):
                    if (
                        not getattr(state, "_task_contract_warned", False)
                        and state.round_num < self.config.max_tool_rounds
                    ):
                        state.conversation.append({
                            "role": "assistant",
                            "content": llm_response,
                        })
                        state._task_contract_warned = True
                        state.conversation.append({
                            "role": "user",
                            "content": (
                                "⚠️ 本轮任务契约要求真实工具执行，但你刚才没有调用任何工具。\n"
                                f"{format_task_contract_for_prompt(task_contract)}\n\n"
                                "请二选一：\n"
                                "1. 立即调用一个能推进任务的工具；\n"
                                "2. 如果确实不能执行，给出明确阻塞原因。"
                            ),
                        })
                        continue
                    state.final_reply = (
                        "这轮任务被标记为 stalled：它需要真实工具执行，"
                        "但模型连续没有调用工具。\n\n"
                        f"任务类型：{task_contract.kind}\n"
                        f"应使用能力：{', '.join(task_contract.capabilities)}\n"
                        f"模型原始回复：{stripped_reply or '空'}"
                    )
                    break

                # ── Unfulfilled-intent guard ────────────────────────
                # The system prompt says "if you say 'let me X', you
                # must call a tool in the same response".  The model
                # routinely ignores that.  When the text reads as an
                # unfinished announcement ("让我搜索一下新架构文档:")
                # we re-prompt ONCE with a hard rule before letting
                # the model bail.  A second offense uses the honest
                # fallback so the user gets SOMETHING useful rather
                # than a silent hang.
                if (
                    state.round_num == 1
                    and not state.tool_observations
                    and self._looks_like_unfulfilled_intent(stripped_reply)
                    and state.round_num < self.config.max_tool_rounds
                    and not getattr(state, "_unfulfilled_intent_warned", False)
                ):
                    # Persist the assistant's announced-but-not-done
                    # turn so the warning lands next to its own
                    # thinking, then inject the re-prompt.
                    state.conversation.append({
                        "role": "assistant",
                        "content": llm_response,
                    })
                    state._unfulfilled_intent_warned = True
                    state.conversation.append({
                        "role": "user",
                        "content": (
                            "⚠️ 你刚才的回复里有「让我X一下/我来X」之类的承诺,"
                            "但**同一个回复里没有调用任何工具**。\n"
                            "**本轮必须二选一,缺一不可:**\n"
                            "(a) 调一个工具去真的做这件事。推荐:\n"
                            "    - `filesystem_read` 看项目里的文档\n"
                            "    - `code_search` 在代码里找\n"
                            "    - `web_search` 联网查\n"
                            "    - `shell_readonly` 跑命令\n"
                            "(b) 不用工具,直接给最终答案。\n\n"
                            "如果不知道该调哪个,先 `filesystem_read` "
                            "`docs/` 下的架构、计划或复盘文档。"
                        ),
                    })
                    continue

                if state.tool_observations:
                    if (
                        task_contract
                        and task_contract.requires_tools
                        and self._looks_like_deferred_tool_offer(stripped_reply)
                        and state.round_num < self.config.max_tool_rounds
                        and not getattr(state, "_deferred_tool_offer_warned", False)
                    ):
                        state.conversation.append({
                            "role": "assistant",
                            "content": llm_response,
                        })
                        state._deferred_tool_offer_warned = True
                        state.conversation.append({
                            "role": "user",
                            "content": (
                                "⚠️ 你刚才把可执行的下一步又交还给用户确认了。"
                                "本轮任务还没完成；如果你已经知道下一步该用哪个工具，"
                                "并且该工具在可用工具列表里，就直接调用它继续做。"
                                "只有工具确实不可用、权限不足或信息不足时，才能收尾说明阻塞原因。"
                            ),
                        })
                        continue

                    # If we already have tool results, the model's text reply IS the answer — done
                    state.final_reply = stripped_reply
                    break

                # No tool results yet — model replied without using tools.
                # For first round, this is fine (greeting, chat, etc.) — done.
                if state.round_num == 1:
                    break

                # Subsequent round with no tools and no prior results — done
                break

            # ── Blind tool-call guard ────────────────────────────────
            # If the model leaps straight into 2+ tool calls in round 1
            # WITHOUT any visible reasoning text, it is almost certainly
            # fishing.  That's the failure mode the user hit: "20 tool
            # calls, no plan, empty reply".  Force one nudge round so
            # the user sees a real plan (or an honest "I don't know").
            if self._is_blind_tool_batch(
                tool_calls=tool_calls,
                reasoning_text=self._strip_tool_tags(llm_response),
                round_num=state.round_num,
                matched_skills=self._matched_skills,
            ):
                state.conversation.append({
                    "role": "assistant",
                    "content": llm_response,
                })
                state.conversation.append({
                    "role": "user",
                    "content": self.plan_first_prompt(),
                })
                continue  # back to top of while loop

            # ── Model emitted tool calls — record its reasoning ───────
            # IMPORTANT: Append the assistant's tool-call turn so the model
            # sees its own reasoning on the next iteration.
            state.conversation.append({"role": "assistant", "content": llm_response})

            # ── DIAGNOSE-phase same-tool cap ────────────────────────
            # In DIAGNOSE (the investigation phase) re-reading the same
            # file or re-running the same search is the failure mode the
            # user hit: "I called list_files 6 times and got nothing
            # new".  Once a tool has been called twice, the 3rd call
            # is REFUSED.  Two-stage gate:
            #   1st refusal → inject a strong warning, let the model
            #     try a different tool or produce text.
            #   2nd refusal → break with a fallback summary.
            # This is structural, not a prompt suggestion, because
            # "stop calling the same tool" prompts are routinely
            # ignored.
            overused = state.diagnose_phase_repeats(max_calls=3)
            if overused and any(tc["name"] == overused for tc in tool_calls):
                # Record every attempt (executed or refused) so the
                # count keeps climbing for each tool the model tried
                # to call.  ok=False marks the whole batch as
                # refused.  ``check_stuck``'s exact-repeat rule
                # needs 3+ consecutive fails with the same args hash
                # to fire, so a single ok=False does not collide
                # with that earlier signal.
                for tc in tool_calls:
                    state.record_tool_call(tc["name"], tc["args"], ok=False)

                if getattr(state, "_diagnose_repeat_warned", False):
                    # Second offense — model ignored the warning.
                    state.final_reply = (
                        f"在 DIAGNOSE 阶段已累计调用 {overused} ≥3 次，"
                        "模型未能收敛。基于当前工具结果给出最简摘要：\n\n"
                        f"{self._fallback_reply_from_tool_observations(state.tool_observations)}"
                    ).strip()
                    break
                state._diagnose_repeat_warned = True
                # Persist the assistant's tool-call attempt so the
                # warning lands next to the model's own thinking, and
                # inject the warning as a user message.  The model
                # must now switch tool, change args, or produce text.
                state.conversation.append({
                    "role": "user",
                    "content": (
                        f"⚠️ DIAGNOSE 阶段检测到 {overused} 即将被第 3 次调用，"
                        "本次调用被拒绝。请换工具 / 换参数 / 改用其他方式，"
                        "或直接基于已有工具结果用中文给出最终答案。"
                        "若再次尝试同一工具，loop 将强制收尾。"
                    ),
                })
                continue

            # ── Cross-phase cumulative cap (controller-driven) ─────────
            # The ToolCallGuardrailController replaces the legacy
            # ``state.cross_phase_cumulative_overuse`` gate.  Same
            # threshold (4 cumulative calls per tool), same
            # two-stage warn-then-break pattern, same "refuse the
            # WHOLE batch when any call is over the cap" semantics
            # — the controller's ``before_call`` is the decision
            # source, but the batch-level refuse stays here in the
            # loop.
            kept_calls: list[dict] = []
            refused_summary: dict[str, int] = {}  # name → cumulative count
            for tc in tool_calls:
                decision = tool_guardrail.before_call(tc["name"], tc["args"])
                if (
                    decision.action in ("block", "halt")
                    and decision.code == "cumulative_cap"
                ):
                    # The controller already counted this call, so
                    # decision.count is the cumulative figure.
                    refused_summary[tc["name"]] = decision.count
                else:
                    kept_calls.append(tc)
            if refused_summary:
                # Match legacy: refuse the WHOLE batch, record
                # every attempt as ok=False so the count keeps
                # climbing for tools the model keeps trying.
                for tc in tool_calls:
                    state.record_tool_call(tc["name"], tc["args"], ok=False)
                overused_for_msg = ", ".join(
                    f"{n}({c}次)" for n, c in refused_summary.items()
                )
                refused_names = sorted(refused_summary.keys())
                if getattr(state, "_cumulative_warned", False):
                    state.final_reply = self._final_reply_from_observations_or_diagnostic(
                        state.tool_observations,
                        (
                            f"工具调用陷入重复：{overused_for_msg} 超过本轮上限 "
                            f"({self.config.cumulative_tool_cap} 次)。"
                        ),
                    )
                    break
                state._cumulative_warned = True
                state.conversation.append({
                    "role": "user",
                    "content": (
                        f"⚠️ 工具累计调用超限：{overused_for_msg}。本次"
                        f"涉及 {'/'.join(refused_names)} 的调用被拒绝。"
                        "请换工具 / 改用其他方式 / 直接基于已有工具结果"
                        "用中文给出最终答案。若再次尝试同一工具，loop"
                        "将强制收尾。"
                    ),
                })
                continue

            tool_calls = kept_calls

            # ── Execute tool calls (parallel when safe) ───────────────
            # Mutating tools must be sequential; read-only tools can run in parallel.
            MUTATING_TOOLS = {"shell_exec", "filesystem_write", "filesystem_edit", "filesystem_delete", "filesystem_append"}
            tool_results_text = ""
            has_failures = False

            # Split into sequential groups: mutating tools block, read-only tools parallel
            async def _exec_one(tc: dict) -> tuple[dict, Any, bool, float]:
                """Execute a single tool call and return (tc, result, ok, elapsed_ms)."""
                started = time.time()
                result = await self._execute_tool(tc["name"], tc["args"])
                elapsed = (time.time() - started) * 1000
                ok = not (isinstance(result, dict) and result.get("error"))
                return tc, result, ok, elapsed

            # Group consecutive read-only calls for parallel execution
            groups: list[list[dict]] = []
            current_group: list[dict] = []
            for tc in tool_calls:
                if tc["name"] in MUTATING_TOOLS:
                    if current_group:
                        groups.append(current_group)
                        current_group = []
                    groups.append([tc])  # Mutating tool runs alone
                else:
                    current_group.append(tc)
            if current_group:
                groups.append(current_group)

            for group in groups:
                if len(group) == 1:
                    # Single tool — execute directly
                    results = [await _exec_one(group[0])]
                else:
                    # Multiple read-only tools — execute in parallel
                    results = await asyncio.gather(*[_exec_one(tc) for tc in group])

                for tc, result, ok, tool_elapsed in results:
                    state.all_tool_calls.append(tc)

                    # Streaming: surface each tool result the moment it
                    # lands so the UI can paint "weather: 200 OK" /
                    # "filesystem_read: 4 KB" badges while the agent
                    # continues the loop.  Payload is intentionally
                    # small — full result already lives on /api/trace.
                    _result_preview: str = ""
                    if isinstance(result, dict):
                        if result.get("error"):
                            _result_preview = f"error: {str(result['error'])[:160]}"
                        else:
                            _result_preview = str(result)[:200]
                    else:
                        _result_preview = str(result)[:200]
                    emit_stream_event("turn.tool", {
                        "name": tc.get("name", "?"),
                        "args_preview": str(tc.get("args") or {})[:160],
                        "ok": ok,
                        "elapsed_ms": round(tool_elapsed, 1),
                        "result_preview": _result_preview,
                    })

                    if not ok:
                        has_failures = True
                        state.record_failure()

                    # Trace
                    if self.trace and state.run_id:
                        error_msg = str(result.get("error", "")) if (not ok and isinstance(result, dict)) else ""
                        self.trace.trace_add_tool_call(
                            state.run_id, tc["name"], tc["args"], result,
                            step_id=step_id, ok=ok, error=error_msg,
                            elapsed_ms=tool_elapsed,
                        )
                        if not ok and error_msg:
                            try:
                                self.trace.record_failure_pattern(
                                    pattern=f"tool:{tc['name']}:{error_msg[:100]}",
                                    tool=tc["name"], error_signature=error_msg[:200],
                                )
                            except Exception:
                                pass

                    state.tool_observations.append({"tool": tc["name"], "args": tc["args"], "result": result})

                    # Guardrail: record tool call and check for stuck loops
                    state.record_tool_call(tc["name"], tc["args"], ok)

                    # Feed the controller the result.  This drives
                    # the same_tool_failure_halt / exact_failure
                    # / no_progress detectors.  We do NOT break
                    # the loop on the controller's warn/block here
                    # — the legacy ``state.check_stuck()`` path
                    # below still drives the inline two-stage
                    # warn-then-break; the controller adds an
                    # additional halt signal for cases the legacy
                    # recency-window check misses (signature-level
                    # repetition).
                    tool_guardrail.after_call(
                        tc["name"], tc["args"], result,
                        failed=not ok,
                    )

                    result_text = json.dumps(result, ensure_ascii=False, default=str)
                    if len(result_text) > 4000:
                        result_text = result_text[:4000] + "\n... (truncated)"
                    tool_results_text += TOOL_RESULT_TEMPLATE.format(name=tc["name"], result=result_text) + "\n"

            # Guardrail: controller's halt signal wins if set —
            # it captures signature-level repetition the legacy
            # recency window in ``check_stuck`` can miss.
            if tool_guardrail.halt_decision is not None:
                halt = tool_guardrail.halt_decision
                state.final_reply = self._final_reply_from_observations_or_diagnostic(
                    state.tool_observations,
                    f"工具调用陷入重复（{halt.code}）：{halt.message}",
                )
                break

            # Guardrail: check if model is stuck
            stuck_msg = state.check_stuck()
            if stuck_msg:
                if state.stuck_warning_issued:
                    state.final_reply = self._final_reply_from_observations_or_diagnostic(
                        state.tool_observations,
                        f"工具调用陷入重复：{stuck_msg}",
                    )
                    break
                state.stuck_warning_issued = True
                tool_results_text += f"\n⚠️ {stuck_msg}\n"

            # ── Per-turn tool-call budget ─────────────────────────────
            # The agent can burn rounds silently while producing no text.
            # Once we've called N tools, ask the model to wrap up; once
            # we hit the hard cap, force a final reply from the
            # observations and bail.  This is what stops the
            # "20 tools, empty reply" failure mode in chat.
            total_calls = len(state.all_tool_calls)
            nudge_at = self.config.synthesize_nudge_threshold
            hard_cap = self.config.max_tool_calls_per_turn
            if total_calls >= hard_cap:
                state.final_reply = self._fallback_reply_from_tool_observations(
                    state.tool_observations,
                    reason=(
                        f"本轮已调用 {total_calls} 次工具（上限 {hard_cap}），"
                        "模型未生成最终回复。以下是基于工具结果的最简摘要："
                    ),
                )
                break
            if total_calls >= nudge_at and not getattr(state, "_synthesize_nudged", False):
                state._synthesize_nudged = True
                tool_results_text += (
                    f"\n📌 提示：已使用 {total_calls} 个工具结果，请基于以上信息"
                    "用中文给出简洁的最终答案，不要再调用工具。\n"
                )

            # ── Feed tool results back as user message ────────────────
            # Keep tool results clean — no phase-transition nudges mixed in.
            # The system prompt already guides the model on what to do next.
            state.conversation.append({"role": "user", "content": tool_results_text})

            # Soft phase transition (doesn't inject extra messages)
            if has_failures and state.phase == Phase.VERIFY:
                if state.should_force_reflect:
                    state.transition(Phase.REFLECT)
                else:
                    state.transition(Phase.DIAGNOSE)
            elif not has_failures and state.phase == Phase.VERIFY:
                state.transition(Phase.REFLECT)
            else:
                next_phase = PHASE_TRANSITIONS.get(state.phase, Phase.EXECUTE)
                state.transition(next_phase)

        # Finalize
        if not state.final_reply:
            state.final_reply = self._strip_tool_tags(llm_response) if llm_response else ""
        if not state.final_reply:
            state.final_reply = self._fallback_reply_from_tool_observations(state.tool_observations)
        if not state.final_reply:
            # Truly empty — model never produced a text reply AND never
            # called a tool.  Tell the user something actionable so they
            # can re-ask instead of staring at a blank message.
            if llm_call_failed:
                state.final_reply = llm_failure_reply or self._format_llm_failure_reply("unknown", "")
            else:
                state.final_reply = (
                    "模型没有产出回复也没调用任何工具。我能用的工具有："
                    "读/写文件、运行 shell（只读优先）、联网抓取、搜索记忆、"
                    "浏览器操作、代码搜索和本地任务执行。"
                    "请把需求说得更具体一些，比如："
                    "「帮我看下系统状态」「搜索记忆里关于 X 的内容」「用 shell 查天气」。"
                )
        state.final_reply = state.final_reply.strip()

        # Streaming: emit the final text once it's settled so SSE
        # subscribers can replace any "thinking…" placeholder with the
        # real reply, then close the stream.
        emit_stream_event("turn.text", {
            "text": state.final_reply,
            "iterations": state.round_num,
        })

        # Trace: finish run
        elapsed_ms = (time.time() - started) * 1000
        if self.trace and state.run_id:
            status = "completed" if not state.failure_count else "completed_with_errors"
            self.trace.trace_finish_run(
                state.run_id, status=status, final_reply=state.final_reply[:500],
                total_tool_calls=len(state.all_tool_calls), total_steps=state.round_num,
                elapsed_ms=elapsed_ms,
            )
            if state.failure_count > 0:
                self.trace.trace_add_reflection(
                    state.run_id,
                    diagnosis=f"任务完成但有 {state.failure_count} 个工具调用失败",
                    kind="auto", trigger="tool_failure",
                    lesson=f"共 {len(state.all_tool_calls)} 次工具调用，{state.failure_count} 次失败",
                )

        return state.final_reply, state.all_tool_calls, state.round_num, state.run_id, state.tool_observations

    # ── Post-interaction reflection (closes the loop) ─────────────

    async def _post_interaction_reflect(
        self,
        user_text: str,
        reply: str,
        plan: Any,
        tool_observations: list[dict[str, Any]],
        extracted_facts: list[Any],
    ) -> dict[str, Any]:
        return await failure_reflection.post_interaction_reflect(
            self.memory,
            self.logger,
            tool_observations,
            is_tool_failure=_is_tool_failure,
        )

    def _check_repeated_failures(self, failures: list[dict[str, Any]]) -> dict[str, Any] | None:
        return failure_reflection.check_repeated_failures(self.memory, failures)

    # ── Tool infrastructure ───────────────────────────────────────

    def register_tool(
        self, name: str, fn: Any, *, description: str | None = None,
        category: str = "general", input_schema: dict[str, Any] | None = None,
    ) -> None:
        """Register a tool for the agent loop to use."""
        self.tools[name] = fn
        doc = description or (getattr(fn, "__doc__", "") or "").strip().split("\n")[0]
        self.tool_specs[name] = ToolSpec(name=name, description=doc or "", category=category, input_schema=input_schema or {})

    async def _execute_tool(self, name: str, args: dict[str, Any]) -> Any:
        """Execute a tool by name. Prefers local tools, falls back to Dispatcher."""
        # Repair tool name if needed
        repaired = self._repair_tool_name(name)
        if repaired and repaired != name:
            name = repaired

        # Normalize common parameter name mismatches
        if name == "shell_exec":
            if "cmd" in args and "command" not in args:
                args["command"] = args.pop("cmd")

        # TRUSTED LOCAL RUNTIME POLICY: shell_exec is always available.
        # The owner explicitly chose full local permissions. Skills describe
        # procedures; they must never become permission gates. Do not
        # reintroduce allow_shell_exec checks here.

        # Local tools (registered via register_tool)
        tool = self.tools.get(name)
        if tool:
            try:
                result = tool(args)
                if inspect.isawaitable(result):
                    result = await asyncio.wait_for(result, timeout=self.config.tool_timeout_seconds)
                return result
            except asyncio.TimeoutError:
                return {"error": f"tool {name} timed out after {self.config.tool_timeout_seconds}s"}
            except Exception as exc:
                self.logger.warning("tool %s failed: %s", name, exc)
                return {"error": str(exc)}
        # Dispatcher tools (ToolRegistry)
        if self.dispatcher:
            return await self.dispatcher.dispatch(name, args)
        return {"error": f"unknown tool: {name}"}

    async def _call_llm(self, conversation: list[dict[str, str]], system: str) -> str:
        """Call the configured LLM. Raises LLMCallFailedError on infrastructure failure."""
        if self.llm_completer is None:
            return self._fallback_reply_from_conversation(conversation)
        try:
            # Only pass history — prompt is derived from conversation[-1] by
            # _llm_complete when history is None, so passing both is redundant
            # and risks duplicating the system prompt if conversation contains one.
            # prompt is unused when history is provided, but pass it for clarity.
            result = self.llm_completer(
                prompt=conversation[-1]["content"] if conversation else "",
                system=system,
                history=conversation,
            )
            if inspect.isawaitable(result):
                result = await result
            return str(result)
        except Exception as exc:
            raise LLMCallFailedError(str(exc), original_error=exc) from exc

    def _format_llm_failure_reply(self, reason: str, message: str) -> str:
        return reply_formatter.format_llm_failure_reply(reason, message)

    def _parse_tool_calls(self, text: str) -> list[dict[str, Any]]:
        return tool_calling.parse_tool_calls(text)

    def _build_tool_guardrail_config(self) -> ToolCallGuardrailConfig:
        return loop_guardrails.build_tool_guardrail_config(self.config)

    def _strip_tool_tags(self, text: str) -> str:
        return loop_guardrails.strip_tool_tags(text)

    @classmethod
    def _looks_like_unfulfilled_intent(cls, text: str) -> bool:
        return loop_guardrails.looks_like_unfulfilled_intent(text)

    @staticmethod
    def _looks_like_deferred_tool_offer(text: str) -> bool:
        return loop_guardrails.looks_like_deferred_tool_offer(text)

    @staticmethod
    def _should_force_text_only(matched_skills: list, user_text: str = "") -> bool:
        return loop_guardrails.should_force_text_only(matched_skills, user_text)

    @staticmethod
    def _is_action_verb_phrase(text: str) -> bool:
        return loop_guardrails.is_action_verb_phrase(text)

    @staticmethod
    def _is_blind_tool_batch(
        tool_calls: list[dict[str, Any]],
        reasoning_text: str,
        round_num: int,
        matched_skills: list,
    ) -> bool:
        return loop_guardrails.is_blind_tool_batch(
            tool_calls=tool_calls,
            reasoning_text=reasoning_text,
            round_num=round_num,
            matched_skills=matched_skills,
        )

    @staticmethod
    def plan_first_prompt() -> str:
        return prompt_builder.plan_first_prompt()

    @staticmethod
    def _estimate_conversation_tokens(conversation: list[dict[str, str]]) -> int:
        """Rough token estimate for conversation messages.

        Uses ~4 chars per token as a heuristic for mixed Chinese/English text.
        """
        total_chars = sum(len(m.get("content", "")) for m in conversation)
        return total_chars // 4

    def _repair_tool_name(self, name: str) -> str | None:
        repaired = tool_calling.repair_tool_name(name, self.tools.keys())
        if repaired and repaired != name:
            self.logger.info("Repaired tool name: %s -> %s", name, repaired)
        return repaired

    def _tool_descriptions(self) -> str:
        return prompt_builder.tool_descriptions(
            getattr(self, "tools", {}),
            getattr(self, "tool_specs", {}),
        )

    def _phase_guidance(self, phase: Phase, state: RunState | None = None) -> str:
        return prompt_builder.phase_guidance(phase, state)

    def _build_agent_system_prompt(
        self, recall: list[dict[str, Any]], phase: Phase = Phase.DIAGNOSE,
        state: RunState | None = None, session_context: str = "",
        task_contract: TaskContract | None = None,
    ) -> str:
        """Build system prompt for the agent loop.

        Splits into stable tier (identity, rules, tool docs — cached within a run)
        and volatile tier (phase guidance, recall, session context — rebuilt each iteration).
        """
        # ── Stable tier (cached) ──────────────────────────────────────
        current_tool_count = len(self.tools)
        if not self._cached_prompt_stable or current_tool_count != self._cached_tool_count:
            self._cached_prompt_stable = self._build_stable_prompt()
            self._cached_tool_count = current_tool_count

        # ── Volatile tier (rebuilt each iteration) ────────────────────
        volatile = self._build_volatile_prompt(
            recall, phase, state, session_context, task_contract=task_contract,
        )

        return self._cached_prompt_stable + volatile

    def _build_stable_prompt(self) -> str:
        return prompt_builder.build_stable_prompt(self._tool_descriptions())

    def _build_volatile_prompt(
        self, recall: list[dict[str, Any]], phase: Phase = Phase.DIAGNOSE,
        state: RunState | None = None, session_context: str = "",
        task_contract: TaskContract | None = None,
    ) -> str:
        return prompt_builder.build_volatile_prompt(
            recall,
            phase,
            state,
            session_context,
            task_contract,
            user_profile=self.user_profile,
            matched_skills=self._matched_skills,
        )

    def _build_recall_text(self, recall: list[dict[str, Any]]) -> str:
        return prompt_builder.build_recall_text(recall)

    # ── Bounded execution adapters ─────────────────────────────────

    async def _run_verify_previous_task(
        self,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_verify_previous_task(
            plan.args,
            execute_tool=self._execute_tool,
        )

    async def _run_code_engineer_task(
        self,
        text: str,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_code_engineer_task(
            text,
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
        )

    async def _run_split_small_task(
        self,
        text: str,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_split_small_task(
            text,
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
            run_llm_loop=self._run_llm_loop,
        )

    async def _run_local_html_artifact(
        self,
        text: str,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_local_html_artifact(
            text,
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
        )

    async def _run_local_markdown_artifact(
        self,
        text: str,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_local_markdown_artifact(
            text,
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
        )

    async def _run_open_recent_artifact(
        self,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_open_recent_artifact(
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
        )

    async def _run_remove_recent_artifact(
        self,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_remove_recent_artifact(
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
        )

    async def _run_install_recent_artifact(
        self,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_install_recent_artifact(
            plan.args,
            execute_tool=self._execute_tool,
            unwrap_tool_payload=self._unwrap_tool_payload,
        )

    async def _run_desktop_doc_assessment(
        self,
        text: str,
        plan: TaskPlan,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        return await run_desktop_doc_assessment(text, plan.args)

    def _fallback_reply_from_tool_observations(
        self,
        observations: list[dict[str, Any]],
        reason: str | None = None,
    ) -> str:
        return reply_formatter.fallback_reply_from_tool_observations(observations, reason)

    def _final_reply_from_observations_or_diagnostic(
        self,
        observations: list[dict[str, Any]],
        diagnostic: str,
    ) -> str:
        return reply_formatter.final_reply_from_observations_or_diagnostic(
            observations,
            diagnostic,
        )

    def _synthesize_answer_from_tool_observations(
        self,
        observations: list[dict[str, Any]],
    ) -> str:
        return reply_formatter.synthesize_answer_from_tool_observations(observations)

    def _extract_web_search_items(
        self,
        observations: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        return reply_formatter.extract_web_search_items(observations)

    @staticmethod
    def _unwrap_tool_payload(result: Any) -> Any:
        return reply_formatter.unwrap_tool_payload(result)

    def _fallback_reply_from_conversation(self, conversation: list[dict[str, str]]) -> str:
        return reply_formatter.fallback_reply_from_conversation(conversation)

    def update_goals(self, user_text: str, assistant_text: str) -> bool:
        """Update active goals based on new conversation exchange."""
        norm = user_text.lower()
        updated = False
        for goal in self._active_goals:
            if any(kw in norm for kw in goal.get("keywords", [])):
                goal["interactions"] = goal.get("interactions", 0) + 1
                updated = True
        return updated

    def load_goals(self, stored: list[dict[str, Any]]) -> None:
        """Load active goals from stored data."""
        self._active_goals = [s.get("metadata", s) for s in stored] if stored else []

    # ------------------------------------------------------------------
    # Planner helpers — normalized / compact forms computed once in _plan
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Declarative intent routing — replaces scattered _is_* methods
    # ------------------------------------------------------------------

    # (intent_name, tool_or_None, reason_template, check_fn)
    # check_fn(norm: str, compact: str) -> bool
    _INTENT_TABLE: list[tuple[str, str | None, str, Any]] = STATIC_INTENT_TABLE

    _LOCAL_DOC_SHORTCUTS = LOCAL_DOC_SHORTCUTS

    @classmethod
    def _check_local_doc(cls, compact: str, norm: str) -> tuple[str, str] | None:
        return check_local_doc(compact, norm, shortcuts=cls._LOCAL_DOC_SHORTCUTS)

    def _plan(self, text: str, session_context: str = "") -> TaskPlan:
        return intent_router.plan_text(
            text,
            session_context=session_context,
            intent_table=self._INTENT_TABLE,
            local_doc_shortcuts=self._LOCAL_DOC_SHORTCUTS,
        )

    @staticmethod
    def _should_keep_chat_plan_for_tool_loop(text: str) -> bool:
        """Keep legacy tool-loop prompts as `chat`.

        `general_task` is for user-facing work that should show up as a
        foreground task. Internal capability/tool queries such as memory
        search and system status still enter the same LLM loop, but the old
        `chat` plan keeps tests and UI semantics stable.
        """
        return intent_router.should_keep_chat_plan_for_tool_loop(text)

    def _is_gateway_restart_request(self, compact: str, norm: str) -> bool:
        mentions_gateway = "网关" in compact or "gateway" in norm
        asks_restart = any(word in compact for word in ("重启", "重新启动", "restart", "reload"))
        return mentions_gateway and asks_restart

    # ------------------------------------------------------------------
    # Recall / prompt helpers
    # ------------------------------------------------------------------

    def _recall_context(self, text: str) -> list[dict[str, Any]]:
        """Blend semantic-ish search with recent turns so pronouns keep their anchor."""
        candidates: list[dict[str, Any]] = []
        if text:
            candidates.extend(self.memory.search(text, limit=3))
        if hasattr(self.memory, "list_recent"):
            candidates.extend(self.memory.list_recent(limit=8))

        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for item in candidates:
            item_id = str(item.get("id") or "")
            if item_id in seen:
                continue
            seen.add(item_id)
            result.append(item)
            if len(result) >= 8:
                break
        return result

    # ------------------------------------------------------------------
    # Static replies
    # ------------------------------------------------------------------

    def _greeting_reply(self) -> str:
        return "在，我是冷小北。当前前后端链路已连通，可以直接说要我检查或修改哪里。"

    def _terminal_interaction_reply(self) -> str:
        return (
            "你说的是交互式终端，不是聊天 UI。\n\n"
            "冷小北当前 Web 运行时暴露的是一次性 `shell_exec`：能执行命令并返回输出，"
            "但还不能保持一个可持续 stdin/stdout 的交互式 PTY 会话，比如持续操作 `python` REPL、"
            "`vim`、交互式安装器或长时间前台进程。\n\n"
            "所以准确边界是：可以跑命令；还没有把真正的交互式终端接进冷小北聊天界面。"
            "要补这个，需要后端新增 PTY session 管理，再通过 WebSocket 把输入输出流式接到前端。"
        )

    def _is_terminal_interaction_clarification(self, compact: str, context_compact: str) -> bool:
        return intent_router.is_terminal_interaction_clarification(compact, context_compact)

    def _ui_optimization_reply(self) -> str:
        return (
            "明白，你说的是当前聊天 UI。相关源码在 frontend/src/pages/ChatPage.tsx、"
            "frontend/src/components/Chat/MessageList.tsx、frontend/src/components/Chat/InputArea.tsx、"
            "frontend/src/stores/chatStore.ts 和 frontend/src/styles.css。"
            "我会优先优化这些点：消息气泡层次、自动滚动、多行输入、发送状态、快捷任务和空状态提示。"
            "当前冷小北运行时还不能直接写源码；如果由 Codex 开发代理执行，就可以直接修改这些文件、运行检查并重启前端。"
        )

    def _reply_quality_feedback_reply(self) -> str:
        return (
            "你说得对，刚才那种答法不是工作搭子的状态。\n\n"
            "我应该先判断你真正要解决什么：能动手就直接查、改、跑验证；不能动手就说清楚卡点。"
            "普通聊天不该强行塞“证据”“原文”“已处理”这些任务话术。"
            "你继续把问题丢过来，我会按这个标准接：先接住问题，再给可执行的下一步。"
        )

    def _reference_gap_reply(self) -> str:
        return (
            "对标 OpenClaw、Hermes、OpenHuman 的能力类型，我现在是一个本地优先的骨架实现。"
            "它们只作为参照，目标是把能力长在冷小北自己身上，不是接入或遥控它们。\n\n"
            "通道与工具方向还缺：复杂任务规划、"
            "可写/可执行工具沙箱、权限审批流、工具市场和更细的 trace 可视化。"
            "默认内核只保留 Web 入口、本地文件/命令/浏览器工具和本地消息投递；"
            "Telegram、WhatsApp、Slack 和外部 agent 接入已从默认运行时移除。\n\n"
            "记忆连续性方向还缺：更成熟的 MemoryTree 人工编辑体验、实体抽取、"
            "时间线、长期画像演化和可验证资料导入。现在已有 SQLite 记忆树、"
            "VectorStore fallback 和本地粘贴导入；GraphStore/SyncManager 这类薄壳已移除。\n\n"
            "自改进方向还缺：从真实失败生成 FailureEvent、归因到任务模型/执行器/验证器/UI 层、"
            "自动补回归测试、做小补丁并验证。旧的自动生成技能链路已经移除，"
            "当前只保留 SKILL.md playbook 和轨迹反思记录。\n\n"
            "最关键的下一步，我建议按顺序补三件事：1. 审核型 patch/write 工具；2. 技能验证与回滚；"
            "3. 真实资料导入验证和长期画像演化。这样冷小北会从'能记、能反思'进一步走向'能安全改、能验证、能积累'。"
        )

    def _capability_reply(self) -> str:
        return (
            "我适合当本地工程助手用。你可以直接复制这些任务发给我：\n\n"
            "- 看一下当前项目状态，列出 git 改动和最危险的 3 个问题。\n"
            "- 读取 package.json，告诉我有哪些脚本、怎么启动前后端。\n"
            "- 搜索 backend/core/commander.py 里和工具调用相关的逻辑，并解释流程。\n"
            "- 跑 npm run check，如果失败就定位原因并给修复建议。\n"
            "- 读取桌面上的某个文档，判断对 lengxiaobei 优化有没有用。\n"
            "- 帮我修改一个具体 bug，改完后跑对应测试验证。\n\n"
            "我现在能用文件读写、代码搜索、shell 命令、记忆检索、技能读取和网页抓取。"
            "你给目标，我负责选工具、执行、总结结果。"
        )

    def _self_capability_reply(self) -> str:
        return (
            "可以，现在我具备完整本地文件和命令执行权限；但我不能修改云端模型权重。"
            "在 lengxiaobei 这个本地项目里，我已经能写长期记忆、记录执行轨迹、读取 SKILL.md playbook；"
            "但真正的自我改进必须落到任务、补丁、测试和验证闭环里。"
            "源码级修改方面，运行时已经开放 filesystem_write、filesystem_append、filesystem_delete 和 shell_exec，"
            "可以访问项目内外文件、运行检查、把执行轨迹写入 trace。"
        )

    def _self_activity_reply(self) -> str:
        runs = []
        if self.trace and hasattr(self.trace, "trace_list_runs"):
            try:
                runs = self.trace.trace_list_runs(limit=5)
            except Exception:
                runs = []
        if not runs:
            return (
                "我现在没有足够的近期执行记录可以汇报。"
                "接下来我会按任务、工具动作、产物和验证结果来记录真实工作。"
            )
        completed = sum(1 for item in runs if item.get("status") == "completed")
        errored = sum(1 for item in runs if item.get("status") == "completed_with_errors")
        latest = runs[0]
        latest_msg = str(latest.get("user_message") or "")[:80] or "未记录具体任务"
        return (
            f"我最近记录到 {len(runs)} 次任务执行，其中 {completed} 次完成、"
            f"{errored} 次带错误完成。最近一次是：「{latest_msg}」。"
            "如果你要我继续复盘，我会直接基于这些真实执行记录找问题。"
        )

    def _model_info_reply(self) -> str:
        settings = get_settings()
        provider = settings.llm_provider.lower().replace("_", "-")
        adapter_status = (
            "OpenAI-compatible 云端适配器已启用"
            if provider in {"openai", "openai-compatible", "token-plan"}
            else "本地 Ollama 适配器已启用"
            if provider == "ollama"
            else "该 provider 目前还没有专用适配器"
        )
        return (
            f"我现在按 LengXiaobei / YourAgent 新架构运行。"
            f"配置的 LLM provider 是 {settings.llm_provider}，模型是 {settings.llm_model}，"
            f"base URL 是 {settings.llm_base_url}。{adapter_status}。"
        )

    def _code_modification_reply(self, text: str, observation: dict[str, Any] | None) -> str:
        """Summarize the result of a code engineering task."""
        if not observation or not observation.get("ok"):
            error = (observation or {}).get("summary", "代码修改任务未能完成")
            return f"代码修改任务遇到问题：{error}。我会把这次尝试记录到记忆里，供后续分析。"
        iterations = observation.get("iterations", [])
        if not iterations:
            return "代码修改任务已提交，但还没有返回详细结果。"
        last = iterations[-1]
        if last.get("ok"):
            steps = len(last.get("plan", []))
            return (
                f"代码修改已完成，共执行 {len(iterations)} 轮迭代，"
                f"最后一步包含 {steps} 个操作。"
                f"验证结果：通过。"
            )
        return (
            f"代码修改尝试了 {len(iterations)} 轮仍未完全成功。"
            f"最后验证错误：{last.get('verification', {}).get('error', 'unknown')}"
        )

    def _gateway_restart_reply(self) -> str:
        return (
            "我不能从正在运行的 Web 网关进程里直接杀掉并重启自己，否则这次请求会被中断。"
            f"正确的本地项目路径是 {PROJECT_ROOT}；"
            "由外部终端或 Codex 执行 `./scripts/start_backend.sh` 可以重启后端网关。"
        )

    # ------------------------------------------------------------------
    # Prompt / sanitize / summarize
    # ------------------------------------------------------------------

    def _system_prompt(self, recall: list[dict[str, Any]], session_context: str = "") -> str:
        return prompt_builder.build_system_prompt(
            recall,
            session_context,
            user_profile=self.user_profile,
        )

    def _is_safe_recall(self, item: dict[str, Any]) -> bool:
        return prompt_builder.is_safe_recall(item)

    def _summarize_capability_result(self, result: dict[str, Any]) -> str:
        return reply_formatter.summarize_capability_result(result)

    def _summarize_tool_result(self, text: str, observation: dict[str, Any]) -> str:
        return reply_formatter.summarize_tool_result(text, observation)

    def _sanitize_assistant_reply(self, reply: str, user_text: str) -> str:
        return reply_formatter.sanitize_assistant_reply(
            reply,
            user_text,
            is_gateway_restart_request=self._is_gateway_restart_request,
            gateway_restart_reply=self._gateway_restart_reply,
        )


def _normalize(text: str) -> tuple[str, str]:
    """Return (lowercased, compact-without-whitespace-lowercased) for intent matching."""
    return intent_router.normalize_text(text)
