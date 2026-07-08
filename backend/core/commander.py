"""Unified commander — the single conversation handler for LengXiaobei.

Uses a single execution loop:

    message → intent routing → [control reply | multi-turn LLM loop] → memory → response

Natural-language turns enter the model or a bounded task executor.
Only narrow system-control intents get deterministic replies.
"""

from __future__ import annotations

import asyncio
import logging
import inspect
import time
from dataclasses import asdict
from typing import Any

from backend.core.agent_types import (
    AgentConfig, Phase, RunState, ToolSpec,
)
from backend.core.bounded_execution import run_bounded_plan
from backend.core.llm_loop_round import (
    LLMCallFailedError,
    prepare_llm_round,
    settle_empty_llm_response,
)
from backend.core.llm_loop_iteration import handle_tool_call_iteration
from backend.core.llm_loop_text import handle_text_only_reply
from backend.core import failure_reflection
from backend.core import chat_turn
from backend.core import intent_router
from backend.core import loop_guardrails
from backend.core import task_feedback
from backend.core import tool_calling
from backend.core.intent_router import TaskPlan
from backend.core import prompting as prompt_builder
from backend.core import response_formatting as reply_formatter
from backend.core.deterministic_replies import DETERMINISTIC_INTENTS
from backend.core.stream_events import emit_stream_event
from backend.core.task_assessment import assess_task_result
from backend.core.task_contract import TaskContract
from backend.core.task_interpreter import infer_task_contract
from backend.core.task_run import task_run_from_assessment
from backend.core.tool_guardrails import (
    ToolCallGuardrailConfig,
    ToolCallGuardrailController,
)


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
        include_debug: bool = False,
    ) -> dict[str, Any]:
        """处理单轮消息 — 唯一入口。

        系统控制类指令可直接回复；自然语言进入模型循环或有界任务执行。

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
        stream_task_progress = self._should_stream_task_progress(plan, task_contract)
        if stream_task_progress:
            task_feedback.emit_task_progress(plan, "planned")

        # 4. Dispatch
        tool_obs: list[dict[str, Any]] = []
        finish_text_trace = False
        if stream_task_progress:
            task_feedback.emit_task_progress(plan, "executing")
        bounded = await run_bounded_plan(
            text=text,
            plan=plan,
            session_context=session_context,
            execute_tool=self._execute_tool,
            run_llm_loop=self._run_llm_loop,
        )
        if bounded is not None:
            reply = bounded.reply
            observation = bounded.observation
            tool_calls = bounded.tool_calls
            tool_obs = bounded.tool_observations
            iterations = bounded.iterations
            run_id = bounded.run_id
        elif self._should_keep_turn_text_only(task_contract):
            chat_result = await self._run_chat_turn(text, session_context)
            reply = chat_result.reply
            observation = None
            tool_calls = []
            iterations = chat_result.calls
            if self.trace:
                run_id = self.trace.trace_start_run(text, channel, session_id=session_id)
                finish_text_trace = True
            else:
                run_id = f"chat-{self._turn_count}-{int(started * 1000)}"
        else:
            # Everything else enters the multi-turn LLM loop — the model
            # decides what tools to use via the system prompt.
            reply, tool_calls, iterations, run_id, tool_obs = await self._run_llm_loop(
                text, recall, channel, session_context, session_id=session_id,
                task_contract=task_contract,
            )
            observation = None

        if stream_task_progress:
            task_feedback.emit_task_progress(plan, "verifying")
        reply = self._sanitize_assistant_reply(reply, text)
        all_observations = (
            tool_obs
            if observation is None
            else [{"tool": plan.tool, "args": plan.args, "result": observation}]
        )
        assessment_contract = task_feedback.assessment_contract_for_plan(plan, task_contract)
        task_assessment = assess_task_result(assessment_contract, all_observations, reply)
        reply = task_feedback.compact_general_task_reply(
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
        public_tool_calls = [] if plan.intent == "git_status" else tool_calls
        public_task_contract = assessment_contract.as_dict() if expose_task_metadata else None
        public_task_assessment = task_assessment.as_dict() if expose_task_metadata else None
        public_task_run = task_run.to_public_dict() if expose_task_metadata else None
        if finish_text_trace and self.trace and run_id:
            self.trace.trace_finish_run(
                run_id,
                status="completed",
                final_reply=reply[:500],
                total_tool_calls=0,
                total_steps=iterations,
                elapsed_ms=(time.time() - started) * 1000,
            )

        # 6. Write assistant reply to memory
        self.memory.add_node(
            content=reply,
            node_type="conversation",
            metadata={"role": "assistant", "channel": channel, "intent": plan.intent,
                      "task_run_id": task_run.id, "tool_call_count": len(tool_calls),
                      "iterations": iterations},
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
        if expose_task_metadata and stream_task_progress:
            emit_stream_event("turn.task_run", task_run.to_public_dict())
        if stream_task_progress:
            task_feedback.emit_task_progress(
                plan,
                "done",
                status=str(task_assessment.status or ""),
            )

        elapsed_ms = (time.time() - started) * 1000
        result = {
            "text": reply,
            "task_run": public_task_run,
            "inline_answer": self._should_inline_task_surface(plan, assessment_contract),
        }
        if include_debug:
            result.update({
                "plan": asdict(plan),
                "task_contract": public_task_contract,
                "task_assessment": public_task_assessment,
                "observation": observation,
                "recall": recall,
                "tool_calls": public_tool_calls,
                "reflection": reflection,
                "run_id": run_id,
                "iterations": iterations,
                "elapsed_ms": elapsed_ms,
            })
        return result

    async def _run_chat_turn(
        self,
        text: str,
        session_context: str,
    ) -> chat_turn.ChatTurnResult:
        try:
            return await chat_turn.compose_chat_turn(
                user_text=text,
                session_context=session_context,
                call_llm=self._call_plain_chat_llm,
                parse_tool_calls=self._parse_tool_calls,
                strip_tool_tags=self._strip_tool_tags,
            )
        except LLMCallFailedError as exc:
            return chat_turn.ChatTurnResult(
                reply=self._format_llm_failure_reply(exc.reason or "unknown", str(exc)),
                calls=1,
            )

    @staticmethod
    def _should_stream_task_progress(plan: TaskPlan, contract: TaskContract) -> bool:
        """Only foreground work should get task progress in the chat UI."""
        if plan.intent in DETERMINISTIC_INTENTS:
            return False
        if plan.intent == "git_status":
            return False
        if plan.intent == "fast_research":
            return False
        if "weather_lookup" in contract.capabilities:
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
        if plan.intent == "git_status":
            return False
        if plan.intent == "chat" and contract.kind == "chat":
            return False
        return True

    @staticmethod
    def _should_inline_task_surface(plan: TaskPlan, contract: TaskContract) -> bool:
        """Short answers like news/weather should stay as plain inline replies."""
        if plan.intent == "fast_research":
            return True
        return "weather_lookup" in contract.capabilities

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
        llm_call_failed = False
        llm_failure_reply = ""

        # Streaming: announce the turn so SSE subscribers can show
        # "thinking" immediately, before any LLM round-trip latency.
        emit_stream_event("turn.start", {
            "text": text[:200],
        })

        while state.round_num < self.config.max_tool_rounds:
            state.round_num += 1

            llm_round = await prepare_llm_round(
                recall=recall,
                session_context=session_context,
                state=state,
                task_contract=task_contract,
                context_compressor=self.context_compressor,
                estimate_conversation_tokens=self._estimate_conversation_tokens,
                build_agent_system_prompt=self._build_agent_system_prompt,
                call_llm=self._call_llm,
                format_llm_failure_reply=self._format_llm_failure_reply,
                logger=self.logger,
            )
            llm_response = llm_round.response
            llm_call_failed = llm_round.call_failed
            llm_failure_reply = llm_round.failure_reply

            # Handle empty response
            if not llm_response:
                await settle_empty_llm_response(
                    state=state,
                    llm_round=llm_round,
                    call_llm=self._call_llm,
                    fallback_reply_from_tool_observations=(
                        self._fallback_reply_from_tool_observations
                    ),
                )
                break

            # Parse tool calls
            tool_calls = self._parse_tool_calls(llm_response)

            if tool_calls and self._should_keep_turn_text_only(task_contract):
                text_only = self._strip_tool_tags(llm_response).strip()
                if (
                    not getattr(state, "_plain_turn_tool_warned", False)
                    and (
                        not text_only
                        or self._looks_like_unfulfilled_intent(text_only)
                        or self._looks_like_deferred_tool_offer(text_only)
                    )
                ):
                    state._plain_turn_tool_warned = True
                    if text_only:
                        state.conversation.append({"role": "assistant", "content": text_only})
                    state.conversation.append({
                        "role": "user",
                        "content": (
                            "这轮是普通聊天/回复评价，不需要工具。"
                            f"请直接回答用户原话：{text[:500]}"
                        ),
                    })
                    continue
                state.final_reply = text_only or "这句不用查工具，我直接回应：你说得对，刚才回复偏了。"
                break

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
                and self._should_force_text_only(self._matched_skills, text, task_contract)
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

            # ── No tool calls → model produced a text reply ──────────
            if not tool_calls:
                if self.trace and state.run_id:
                    preview = self._strip_tool_tags(llm_response).strip().replace("\n", " ")[:80]
                    self.trace.trace_add_step(
                        state.run_id,
                        state.round_num,
                        phase=state.phase.value,
                        summary=f"{state.phase.value}: {preview or '(空)'}",
                        tool_calls_count=0,
                    )
                text_decision = handle_text_only_reply(
                    llm_response=llm_response,
                    state=state,
                    task_contract=task_contract,
                    max_tool_rounds=self.config.max_tool_rounds,
                    strip_tool_tags=self._strip_tool_tags,
                    looks_like_unfulfilled_intent=self._looks_like_unfulfilled_intent,
                    looks_like_deferred_tool_offer=self._looks_like_deferred_tool_offer,
                )
                if text_decision.action == "continue":
                    continue
                break

            tool_decision = await handle_tool_call_iteration(
                llm_response=llm_response,
                tool_calls=tool_calls,
                state=state,
                config=self.config,
                matched_skills=self._matched_skills,
                trace=self.trace,
                execute_tool=self._execute_tool,
                tool_guardrail=tool_guardrail,
                strip_tool_tags=self._strip_tool_tags,
                is_blind_tool_batch=self._is_blind_tool_batch,
                plan_first_prompt=self.plan_first_prompt,
                fallback_reply_from_tool_observations=(
                    self._fallback_reply_from_tool_observations
                ),
            )
            if tool_decision.action == "continue":
                continue
            if tool_decision.action == "break":
                break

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

        args = tool_calling.normalize_tool_args(name, args)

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
                    timeout = self._tool_timeout_seconds(name)
                    result = await asyncio.wait_for(result, timeout=timeout)
                return result
            except asyncio.TimeoutError:
                return {"error": f"tool {name} timed out after {self._tool_timeout_seconds(name)}s"}
            except Exception as exc:
                self.logger.warning("tool %s failed: %s", name, exc)
                return {"error": str(exc)}
        # Dispatcher tools (ToolRegistry)
        if self.dispatcher:
            return await self.dispatcher.dispatch(name, args)
        return {"error": f"unknown tool: {name}"}

    def _tool_timeout_seconds(self, name: str) -> float:
        if name == "code_engineer":
            return max(float(self.config.tool_timeout_seconds), 180.0)
        return float(self.config.tool_timeout_seconds)

    async def _call_llm(self, conversation: list[dict[str, str]], system: str) -> str:
        """Call the configured LLM. Raises LLMCallFailedError on infrastructure failure."""
        return await self._call_llm_with_options(conversation, system)

    async def _call_plain_chat_llm(self, conversation: list[dict[str, str]], system: str) -> str:
        """Call the LLM for direct chat with tighter sampling than tool planning."""
        try:
            return await self._call_llm_with_options(
                conversation,
                system,
                temperature=0.2,
                max_tokens=1200,
            )
        except LLMCallFailedError as exc:
            if not self._should_retry_plain_chat_llm_failure(exc):
                raise
            return await self._call_llm_with_options(
                conversation,
                system,
                temperature=0.2,
                max_tokens=1200,
            )

    async def _call_llm_with_options(
        self,
        conversation: list[dict[str, str]],
        system: str,
        **llm_options: Any,
    ) -> str:
        """Call the configured LLM. Raises LLMCallFailedError on infrastructure failure."""
        if self.llm_completer is None:
            return reply_formatter.fallback_reply_from_conversation(conversation)
        try:
            # Only pass history — prompt is derived from conversation[-1] by
            # _llm_complete when history is None, so passing both is redundant
            # and risks duplicating the system prompt if conversation contains one.
            # prompt is unused when history is provided, but pass it for clarity.
            result = self.llm_completer(
                prompt=conversation[-1]["content"] if conversation else "",
                system=system,
                history=conversation,
                **llm_options,
            )
            if inspect.isawaitable(result):
                result = await result
            return str(result)
        except TypeError as exc:
            if not llm_options or not self._looks_like_unexpected_llm_option(exc):
                raise
            result = self.llm_completer(
                prompt=conversation[-1]["content"] if conversation else "",
                system=system,
                history=conversation,
            )
            if inspect.isawaitable(result):
                result = await result
            return str(result)
        except Exception as exc:
            reason = getattr(exc, "reason", "")
            raise LLMCallFailedError(str(exc), original_error=exc, reason=reason) from exc

    @staticmethod
    def _looks_like_unexpected_llm_option(exc: TypeError) -> bool:
        message = str(exc)
        return "unexpected keyword argument" in message or "got an unexpected keyword" in message

    @staticmethod
    def _should_retry_plain_chat_llm_failure(exc: LLMCallFailedError) -> bool:
        reason = (exc.reason or "").strip()
        message = str(exc).lower()
        if reason in {"timeout", "server_error"}:
            return True
        return not reason and (
            "empty content" in message
            or "empty" in message
            or "没有拿到可用结果" in str(exc)
        )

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
    def _should_force_text_only(
        matched_skills: list,
        user_text: str = "",
        task_contract: TaskContract | None = None,
    ) -> bool:
        return loop_guardrails.should_force_text_only(
            matched_skills,
            user_text,
            task_contract,
        )

    @staticmethod
    def _should_keep_turn_text_only(task_contract: TaskContract | None) -> bool:
        return bool(
            task_contract
            and not task_contract.requires_tools
            and task_contract.kind in {"chat", "analysis"}
        )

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
        if self._should_keep_turn_text_only(task_contract):
            stable = prompt_builder.build_plain_stable_prompt()
        else:
            current_tool_count = len(self.tools)
            if not self._cached_prompt_stable or current_tool_count != self._cached_tool_count:
                self._cached_prompt_stable = self._build_stable_prompt()
                self._cached_tool_count = current_tool_count
            stable = self._cached_prompt_stable

        # ── Volatile tier (rebuilt each iteration) ────────────────────
        volatile = self._build_volatile_prompt(
            recall, phase, state, session_context, task_contract=task_contract,
        )

        return stable + volatile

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

    def _fallback_reply_from_tool_observations(
        self,
        observations: list[dict[str, Any]],
        reason: str | None = None,
    ) -> str:
        return reply_formatter.fallback_reply_from_tool_observations(observations, reason)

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

    def _plan(self, text: str, session_context: str = "") -> TaskPlan:
        return intent_router.plan_text(
            text,
            session_context=session_context,
        )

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

    def _sanitize_assistant_reply(self, reply: str, user_text: str) -> str:
        return reply_formatter.sanitize_assistant_reply(reply, user_text)

def _normalize(text: str) -> tuple[str, str]:
    """Return (lowercased, compact-without-whitespace-lowercased) for intent matching."""
    return intent_router.normalize_text(text)
