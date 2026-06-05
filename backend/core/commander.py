"""Unified commander — the single conversation handler for LengXiaobei.

Replaces the split Commander + AgentLoop architecture with a single
Hermes-style loop:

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
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

from backend.config import PROJECT_ROOT, get_settings
from backend.core.agent_types import (
    AgentConfig, Phase, RunState, ToolSpec, TOOL_CALL_RE, XML_TOOL_CALL_RE, LEGACY_FUNCTION_TOOL_CALL_RE,
    TOOL_RESULT_TEMPLATE, PHASE_TRANSITIONS,
)
from backend.core.stream_events import emit_stream_event
from backend.core.tool_guardrails import (
    ToolCallGuardrailConfig,
    ToolCallGuardrailController,
)


class LLMCallFailedError(Exception):
    """Raised when the LLM completer call fails."""

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message)
        self.original_error = original_error


@dataclass
class TaskPlan:
    """轻量任务计划，参考 OpenClaw agent plan schema。"""

    intent: str
    tool: str | None
    args: dict[str, Any]
    reason: str


# Intents that always get deterministic replies (never enter LLM loop)
DETERMINISTIC_INTENTS = {
    "greeting", "capability", "self_capability", "self_activity",
    "terminal_interaction", "ui_optimization", "reference_gap",
    "model_info", "gateway_restart", "local_agents",
    "self_evolve", "autonomy_tick",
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
        autonomy: Any | None = None,
        tools: dict[str, Any] | None = None,
        tool_registry: Any | None = None,
        llm_completer: Any = None,
        brain_hooks: Any = None,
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
        self.autonomy = autonomy

        # Agent loop infrastructure
        self.tool_registry = tool_registry
        self.tools: dict[str, Any] = tools or {}
        self.tool_specs: dict[str, ToolSpec] = {}
        self.llm_completer = llm_completer
        self.brain_hooks = brain_hooks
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

        # 1.5. Process user feedback → adjust autonomy goals
        self._process_user_feedback(text)

        # 2. Recall relevant memory
        recall = self._recall_context(text)

        # 3. BrainHooks refresh
        if self.brain_hooks:
            self.brain_hooks.bind_tool_catalog(self.tools)
            new_skills = self.brain_hooks.refresh_skills()
            if new_skills:
                for skill_name, skill_fn in new_skills.items():
                    self.register_tool(skill_name, skill_fn, category="dynamic_skill",
                                       description=f"动态进化技能: {skill_name}")

        # 4. Intent routing
        plan = self._plan(text, session_context=session_context)

        # 5. Dispatch
        tool_obs: list[dict[str, Any]] = []
        if plan.intent in DETERMINISTIC_INTENTS:
            # Truly static intents get deterministic replies without LLM
            reply, observation = await self._deterministic_dispatch(plan, text, recall, session_context)
            tool_calls = []
            iterations = 0
            run_id = ""
        elif plan.intent == "local_doc_lookup":
            # The user asked for a known local doc (PARITY_ROADMAP,
            # ARCHITECTURE-*.md, etc.).  Read the file directly instead
            # of sending the LLM down a "让我搜索一下" path that
            # routinely fails to read the project.  The reply wraps
            # the file content in a small framing so the user sees
            # what was read and where.
            doc_label = plan.reason or "本地文档"
            doc_path = plan.args.get("path", "")
            observation = await self._execute_tool(plan.tool, plan.args)
            reply = self._format_local_doc_reply(text, doc_label, doc_path, observation)
            tool_calls = [{"name": plan.tool, "args": plan.args, "result": observation}]
            iterations = 0
            run_id = ""
        else:
            # Everything else enters the multi-turn LLM loop — the model
            # decides what tools to use via the system prompt.
            reply, tool_calls, iterations, run_id, tool_obs = await self._run_llm_loop(
                text, recall, channel, session_context, session_id=session_id,
            )
            observation = None

        reply = self._sanitize_assistant_reply(reply, text)

        # 6. Write assistant reply to memory
        self.memory.add_node(
            content=reply,
            node_type="conversation",
            metadata={"role": "assistant", "channel": channel, "intent": plan.intent,
                       "tool_calls": tool_calls, "iterations": iterations},
            summary=reply[:120],
        )

        # 7. Extract facts (synchronous — results feed into reflection)
        extracted_facts = []
        if self.fact_extractor and reply:
            try:
                extracted_facts = await self.fact_extractor.maybe_extract(text, reply[:1000])
            except Exception:
                pass

        # 8. Post-interaction reflection → close the loop
        #    Analyze tool observations, detect patterns, evolve skills if needed.
        all_observations = tool_obs if observation is None else [{"tool": plan.tool, "result": observation}]
        reflection = await self._post_interaction_reflect(
            text, reply, plan, all_observations, extracted_facts,
        )

        elapsed_ms = (time.time() - started) * 1000
        return {
            "text": reply,
            "plan": asdict(plan),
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
        elif plan.intent == "self_evolve":
            reply = await self._self_evolve_reply()
        elif plan.intent == "autonomy_tick":
            reply = await self._autonomy_tick_reply()
        else:
            # Should not reach here — all non-deterministic intents go to LLM loop
            reply = self._greeting_reply()

        return reply, observation

    # ------------------------------------------------------------------
    # Multi-turn agent loop (migrated from AgentLoop)
    # ------------------------------------------------------------------

    async def _run_llm_loop(
        self,
        text: str,
        recall: list[dict[str, Any]],
        channel: str,
        session_context: str,
        session_id: str | None = None,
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
            return await self._run_llm_loop_inner(text, recall, session_context, state, started)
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
            system_prompt = self._build_agent_system_prompt(recall, phase=state.phase, state=state, session_context=session_context)

            # Call LLM with error classification and recovery
            llm_call_failed = False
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
                        system_prompt = self._build_agent_system_prompt(recall, phase=state.phase, state=state, session_context=session_context)
                        continue

                    if classified.retryable and classified.retry_after_seconds > 0:
                        await asyncio.sleep(min(classified.retry_after_seconds, 30))
                        continue

                    if not classified.retryable:
                        llm_call_failed = True
                        break

                    llm_call_failed = True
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
                    state.final_reply = "模型调用失败，请稍后重试。" if llm_call_failed else "模型返回了空内容。"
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
                            "`docs/`、`PARITY_ROADMAP.md` 这类本地文件。"
                        ),
                    })
                    continue

                # If we already have tool results, the model's text reply IS the answer — done
                state.final_reply = stripped_reply
                if state.tool_observations:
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
                    state.final_reply = (
                        f"工具调用陷入重复：{overused_for_msg} 超过本轮上限 "
                        f"({self.config.cumulative_tool_cap} 次)。"
                        "模型未能收敛。基于当前工具结果给出最简摘要：\n\n"
                        f"{self._fallback_reply_from_tool_observations(state.tool_observations)}"
                    ).strip()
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

                    # BrainHooks
                    if self.brain_hooks:
                        await self.brain_hooks.on_tool_result(tc["name"], tc["args"], result, tool_elapsed, ok)
                        if not ok:
                            error_text = str(result.get("error", "unknown")) if isinstance(result, dict) else str(result)
                            recovery = await self.brain_hooks.on_tool_failure(tc["name"], tc["args"], error_text)
                            if recovery and recovery.retry_ok:
                                result = recovery.retry_result
                                ok = True
                                has_failures = False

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
                state.final_reply = (
                    f"工具调用陷入重复（{halt.code}）：{halt.message}\n"
                    f"{self._fallback_reply_from_tool_observations(state.tool_observations)}"
                ).strip()
                break

            # Guardrail: check if model is stuck
            stuck_msg = state.check_stuck()
            if stuck_msg:
                if state.stuck_warning_issued:
                    state.final_reply = (
                        f"工具调用陷入重复：{stuck_msg}\n"
                        f"{self._fallback_reply_from_tool_observations(state.tool_observations)}"
                    ).strip()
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
                    # Side-effect: records reflection into memory + run trace.
                    # Return value is unused — we just need the bookkeeping.
                    await self._explore_when_stuck(text, state.tool_observations)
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
                state.final_reply = (
                    "模型调用失败，请稍后重试。如果持续失败，可以去「自治中枢」页"
                    "检查 LLM 凭据是否有效，或者在「系统状态」页确认网关可达。"
                )
            else:
                state.final_reply = (
                    "模型没有产出回复也没调用任何工具。我能用的工具有："
                    "读/写文件、运行 shell（只读优先）、联网抓取、搜索记忆、"
                    "查阅 SKILL.md 技能库（skill_list/skill_view）。"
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

    # ── User feedback → goal adjustment ───────────────────────────

    def _process_user_feedback(self, text: str) -> None:
        """Detect feedback signals in user messages and adjust autonomy goals."""
        if not self.autonomy or not hasattr(self.autonomy, "state"):
            return

        goals = self.autonomy.state.get("goals", [])
        if not goals:
            return

        compact = text.strip().lower()

        # Negative feedback signals
        negative = any(kw in compact for kw in (
            "不好", "不对", "不行", "错了", "重来", "重新", "不是这样",
            "不满意", "没用", "太差", "垃圾", "不对劲", "有问题",
            "wrong", "bad", "not right", "try again", "redo",
        ))

        # Positive feedback signals
        positive = any(kw in compact for kw in (
            "好", "对", "不错", "很好", "完美", "可以", "厉害",
            "就这样", "没问题", "满意", "棒", "优秀",
            "good", "great", "perfect", "nice", "awesome",
        ))

        if not negative and not positive:
            return

        # Find the most recently active goal (last one with evidence)
        target = None
        for g in reversed(goals):
            if g.get("evidence"):
                target = g
                break
        if not target:
            target = goals[0]

        # Adjust priority
        if negative:
            target["priority"] = max(1, target.get("priority", 100) - 5)
            signal = "negative"
        else:
            target["priority"] = min(200, target.get("priority", 100) + 2)
            signal = "positive"

        # Record feedback as evidence
        target.setdefault("evidence", []).append({
            "ts": time.time(),
            "source": "user_feedback",
            "signal": signal,
            "message": text[:200],
        })
        target["evidence"] = target["evidence"][-20:]

    # ── Autonomous exploration when stuck ─────────────────────────

    async def _explore_when_stuck(
        self, user_text: str, tool_observations: list[dict[str, Any]],
    ) -> str:
        """When the agent loop is stuck (VERIFY fails repeatedly), trigger
        an autonomy tick to explore solutions and return the findings."""
        if not self.autonomy or not hasattr(self.autonomy, "tick"):
            return ""

        try:
            # Summarize what failed for the exploration context
            failures = [obs for obs in tool_observations if _is_tool_failure(obs)]
            failure_summary = "; ".join(
                f"{obs.get('tool', '?')}: {obs.get('result', {}).get('error', '?')}"
                for obs in failures[-3:]
            )
            reason = f"stuck:user_task={user_text[:100]}:failures={failure_summary[:200]}"

            result = await self.autonomy.tick(reason, force=True)
            if result.get("status") == "skipped":
                return ""

            # Extract useful findings
            parts = []
            goal = result.get("goal", {})
            if goal:
                parts.append(f"探索目标: {goal.get('id', '?')}")

            learning = result.get("learning", [])
            for item in learning[:2]:
                summary = item.get("summary", "")
                if summary:
                    parts.append(f"学习: {summary[:150]}")

            reflection = result.get("reflection", "")
            if reflection:
                parts.append(f"反思: {reflection[:200]}")

            checks = result.get("checks", {})
            if checks:
                parts.append(f"检查: {'通过' if checks.get('ok') else '失败'}")

            return "\n".join(parts) if parts else ""
        except Exception as exc:
            self.logger.debug("explore_when_stuck failed: %s", exc)
            return ""

    # ── Post-interaction reflection (closes the loop) ─────────────

    async def _post_interaction_reflect(
        self,
        user_text: str,
        reply: str,
        plan: Any,
        tool_observations: list[dict[str, Any]],
        extracted_facts: list[Any],
    ) -> dict[str, Any]:
        """Post-interaction reflection — closes the loop.

        1. Analyze tool observations from this interaction
        2. Check recent memory for repeated failure patterns
        3. If repeated failures → force skill evolution (skip LLM ask)
        4. Otherwise → LLM decides if a skill is worth creating
        5. Update autonomy goal evidence with interaction outcome
        """
        result: dict[str, Any] = {"ok": True}

        # Only reflect when tools were actually used
        if not tool_observations:
            return {"skipped": True, "reason": "no tool observations"}

        failures = [obs for obs in tool_observations if _is_tool_failure(obs)]
        successes = [obs for obs in tool_observations if not _is_tool_failure(obs)]

        # Skip reflection when everything succeeded and there are few observations
        if not failures and len(successes) <= 1:
            return {"skipped": True, "reason": "trivial success"}

        # ── Check for repeated failure patterns in recent memory ──
        repeated = self._check_repeated_failures(failures)

        if repeated:
            # Known repeated failure → force skill evolution without asking LLM
            self.logger.info("repeated failure pattern detected: %s", repeated)
            proposal = {
                "should_create_skill": True,
                "skill_name": f"fix_{repeated['tool']}_failure",
                "skill_trigger": f"{repeated['tool']} 失败时自动修复",
                "skill_description": f"处理 {repeated['tool']} 的 {repeated['error_type']} 错误",
                "skill_steps": repeated.get("fix_steps", []),
                "reason": f"重复失败模式：{repeated['tool']} 连续 {repeated['count']} 次 {repeated['error_type']}",
            }
            if proposal["skill_steps"]:
                result = await self._evolve_and_register_skill(proposal, failures)
            else:
                # Can't auto-fix, but record the pattern
                result = {"ok": True, "created_skill": False, "reason": f"repeated failure: {repeated['tool']}:{repeated['error_type']}", "pattern": repeated}
        elif failures and self.llm_completer:
            # New failure → ask LLM if a skill would help
            result = await self._llm_reflect_on_failures(user_text, reply, tool_observations, failures)
        elif len(successes) > 2 and self.llm_completer:
            # Many successes → ask LLM if we can generalize into a skill
            result = await self._llm_reflect_on_successes(user_text, reply, tool_observations)

        # ── Update autonomy goal evidence ──
        self._update_goal_evidence(plan, tool_observations, failures)

        # ── Periodic skill auto-demotion ──
        self._maybe_auto_demote_skills()

        return result

    def _maybe_auto_demote_skills(self) -> None:
        """Run auto-demotion every 10 interactions to clean up failing skills."""
        if not self.autonomy or not hasattr(self.autonomy, "skill_store"):
            return
        if self._turn_count % 10 != 0:
            return
        try:
            demoted = self.autonomy.skill_store.auto_demote(min_uses=3, min_success_rate=30.0)
            if demoted:
                self.logger.info("auto-demoted %d skills: %s", len(demoted), demoted)
        except Exception as exc:
            self.logger.debug("auto_demote failed: %s", exc)

    def _check_repeated_failures(self, failures: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Check recent memory for repeated failure patterns matching current failures."""
        if not failures or not self.memory:
            return None

        for obs in failures:
            tool_name = obs.get("tool", "")
            result = obs.get("result", {})
            error = result.get("error", "") if isinstance(result, dict) else ""
            if not tool_name or not error:
                continue

            # Search memory for recent failures with the same tool
            try:
                recent = self.memory.search(f"error {tool_name}", limit=10, node_types=["micro_reflection"])
            except Exception:
                continue

            match_count = 0
            for node in recent:
                meta = node.get("metadata", {})
                if meta.get("tool") == tool_name and not meta.get("ok"):
                    match_count += 1

            if match_count >= 2:
                return {
                    "tool": tool_name,
                    "error_type": error[:100],
                    "count": match_count + 1,  # +1 for current failure
                    "fix_steps": [],  # Can't auto-generate fix steps without LLM
                }

        return None

    async def _llm_reflect_on_failures(
        self,
        user_text: str,
        reply: str,
        observations: list[dict[str, Any]],
        failures: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Ask LLM if failures warrant creating a skill."""
        obs_summary = []
        for obs in observations[-5:]:
            name = obs.get("tool", "unknown")
            result = obs.get("result", {})
            ok = not (isinstance(result, dict) and result.get("error"))
            status = "ok" if ok else f"error: {result.get('error', 'unknown')}"
            obs_summary.append(f"- {name}: {status}")

        prompt = (
            "分析以下交互中的工具调用结果，判断是否值得创建一个新技能来改善未来的表现。\n\n"
            f"用户请求：{user_text[:300]}\n"
            f"回复摘要：{reply[:300]}\n"
            f"工具调用结果：\n" + "\n".join(obs_summary) + "\n\n"
            "返回 JSON（只返回 JSON）：\n"
            '{"should_create_skill": false}\n'
            '或\n'
            '{"should_create_skill": true, "skill_name": "技能名", "skill_trigger": "触发条件", '
            '"skill_description": "技能说明", "skill_steps": [{"tool": "工具名", "args": {}}], '
            '"reason": "创建原因"}'
        )

        try:
            response = await self.llm_completer(prompt, system=(
                "你是冷小北的交互反思引擎。只在有明确价值时才建议创建技能。"
                "大多数情况下 should_create_skill 应为 false。"
            ))
            parsed = self._safe_json(response)
        except Exception as exc:
            self.logger.debug("post-interaction reflection failed: %s", exc)
            return {"ok": False, "error": str(exc)}

        if not parsed.get("should_create_skill"):
            return {"ok": True, "created_skill": False, "reason": "no skill needed"}

        skill_name = self._safe_skill_name(parsed.get("skill_name", ""))
        if not skill_name:
            return {"ok": True, "created_skill": False, "reason": "invalid skill name"}

        return await self._evolve_and_register_skill(parsed, failures)

    async def _llm_reflect_on_successes(
        self,
        user_text: str,
        reply: str,
        observations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Ask LLM if successful tool sequences can be generalized into a skill."""
        tools_used = [obs.get("tool", "?") for obs in observations[-5:]]
        prompt = (
            "以下交互成功完成了用户任务。判断是否值得将这个工具调用序列固化为可复用技能。\n\n"
            f"用户请求：{user_text[:300]}\n"
            f"使用工具：{', '.join(tools_used)}\n\n"
            "返回 JSON（只返回 JSON）：\n"
            '{"should_create_skill": false}\n'
            '或\n'
            '{"should_create_skill": true, "skill_name": "技能名", "skill_trigger": "触发条件", '
            '"skill_description": "技能说明", "skill_steps": [{"tool": "工具名", "args": {}}], '
            '"reason": "创建原因"}'
        )

        try:
            response = await self.llm_completer(prompt, system=(
                "你是冷小北的技能固化引擎。只在序列有明确复用价值时才建议创建技能。"
            ))
            parsed = self._safe_json(response)
        except Exception as exc:
            self.logger.debug("success reflection failed: %s", exc)
            return {"ok": False, "error": str(exc)}

        if not parsed.get("should_create_skill"):
            return {"ok": True, "created_skill": False, "reason": "no generalization needed"}

        skill_name = self._safe_skill_name(parsed.get("skill_name", ""))
        if not skill_name:
            return {"ok": True, "created_skill": False, "reason": "invalid skill name"}

        return await self._evolve_and_register_skill(parsed, [])

    def _update_goal_evidence(
        self,
        plan: Any,
        observations: list[dict[str, Any]],
        failures: list[dict[str, Any]],
    ) -> None:
        """Update autonomy goal evidence with interaction outcome."""
        if not self.autonomy or not hasattr(self.autonomy, "state"):
            return

        goals = self.autonomy.state.get("goals", [])
        if not goals:
            return

        # Find the most relevant goal based on intent
        intent = getattr(plan, "intent", "")
        matched_goal = None
        for g in goals:
            goal_id = g.get("id", "")
            if intent and intent in goal_id:
                matched_goal = g
                break
        if not matched_goal:
            # Default to first goal
            matched_goal = goals[0]

        evidence = {
            "ts": time.time(),
            "source": "conversation",
            "intent": intent,
            "tool_count": len(observations),
            "failure_count": len(failures),
            "ok": len(failures) == 0,
        }
        matched_goal.setdefault("evidence", []).append(evidence)
        # Keep only last 20 evidence entries
        matched_goal["evidence"] = matched_goal["evidence"][-20:]

    async def _evolve_and_register_skill(self, proposal: dict[str, Any], failures: list[dict[str, Any]]) -> dict[str, Any]:
        """Evaluate, save, and register a skill proposed by post-interaction reflection."""
        skill_name = self._safe_skill_name(proposal.get("skill_name", ""))
        steps = proposal.get("skill_steps", [])
        if not steps:
            return {"ok": True, "created_skill": False, "reason": "no steps"}

        # Quality gate via AutonomyEngine if available
        quality_score = 1.0
        quality_reason = "default"
        if self.autonomy and hasattr(self.autonomy, "_evaluate_skill_quality"):
            evaluation = self.autonomy._evaluate_skill_quality({
                "name": skill_name,
                "steps": steps,
                "description": proposal.get("skill_description", ""),
                "trigger": proposal.get("skill_trigger", ""),
            })
            quality_score = evaluation["score"]
            quality_reason = evaluation["reason"]
            if not evaluation["passed"]:
                # Queue for review instead of auto-registering
                if self.autonomy and hasattr(self.autonomy, "review_queue"):
                    self.autonomy.review_queue.add("skill", {
                        "name": skill_name,
                        "trigger": proposal.get("skill_trigger", "manual"),
                        "steps": steps,
                        "description": proposal.get("skill_description", ""),
                        "quality_score": quality_score,
                        "quality_reason": quality_reason,
                    })
                self.logger.info("post-interaction skill queued for review: %s (%s)", skill_name, quality_reason)
                return {"ok": True, "created_skill": False, "queued": True, "skill": skill_name, "reason": quality_reason}

        # Save to skill store
        skill_store = getattr(self.autonomy, "skill_store", None) if self.autonomy else None
        if skill_store:
            try:
                skill_store.save({
                    "name": skill_name,
                    "trigger": proposal.get("skill_trigger", "manual"),
                    "steps": steps,
                    "status": "approved",
                    "reference_agent": "post-interaction-reflection",
                    "description": proposal.get("skill_description", ""),
                    "quality_score": quality_score,
                    "quality_reason": quality_reason,
                })
                skill_store.set_status(skill_name, "approved")
            except Exception as exc:
                self.logger.warning("failed to save skill %s: %s", skill_name, exc)
                return {"ok": False, "error": str(exc)}

        # Register as a tool so it's immediately available
        await self._register_skill_as_tool(skill_name, steps)

        self.logger.info("post-interaction skill created: %s", skill_name)
        return {
            "ok": True,
            "created_skill": True,
            "skill": skill_name,
            "quality_score": quality_score,
            "reason": proposal.get("reason", ""),
        }

    async def _register_skill_as_tool(self, name: str, steps: list[dict[str, Any]]) -> None:
        """Register a skill's steps as a callable tool on this Commander."""
        dispatcher = self.dispatcher
        skill_store = getattr(self.autonomy, "skill_store", None) if self.autonomy else None
        skill_name = name

        async def _skill_fn(args: dict[str, Any]) -> dict[str, Any]:
            results = []
            for step in steps:
                if not isinstance(step, dict):
                    results.append({"ok": True, "instruction": str(step), "executed": False})
                    continue
                tool = step.get("tool", "")
                step_args = dict(step.get("args", {}))
                try:
                    obs = await dispatcher.dispatch(tool, step_args)
                    results.append(obs)
                except Exception as exc:
                    results.append({"ok": False, "error": str(exc)})
            ok = all(r.get("ok", False) for r in results)
            # Record usage for skill lifecycle tracking
            if skill_store:
                try:
                    skill_store.record_result(skill_name, ok)
                except Exception:
                    pass
            return {"ok": ok, "results": results}

        self.register_tool(name, _skill_fn, category="dynamic_skill",
                           description=f"动态技能: {name}")

    @staticmethod
    def _safe_skill_name(name: str) -> str:
        import re
        return re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_")[:80] or ""

    @staticmethod
    def _safe_json(text: str) -> dict[str, Any]:
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        return json.loads(text)

    # ── Tool infrastructure (migrated from AgentLoop) ──────────────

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

    def _parse_tool_calls(self, text: str) -> list[dict[str, Any]]:
        """Parse model-agnostic tool-call blocks from LLM output."""
        calls = []
        for match in TOOL_CALL_RE.finditer(text):
            name = match.group(1).strip()
            args_text = match.group(2).strip()
            calls.append({"name": name, "args": self._parse_tool_args(args_text)})
        for match in XML_TOOL_CALL_RE.finditer(text):
            name = match.group(1).strip()
            args_text = match.group(2).strip()
            calls.append({"name": name, "args": self._parse_tool_args(args_text)})
        return calls

    def _parse_tool_args(self, args_text: str) -> dict[str, Any]:
        try:
            return json.loads(args_text) if args_text else {}
        except json.JSONDecodeError:
            return {"raw_input": args_text}

    def _build_tool_guardrail_config(self) -> ToolCallGuardrailConfig:
        """Map the legacy ``AgentConfig`` knobs onto the new
        :class:`ToolCallGuardrailConfig` used by the per-turn
        controller.

        All thresholds match the existing ``AgentConfig`` defaults
        exactly, so this is a behavior-preserving refactor.  We
        disable the mutating-tool cap tightening
        (``mutating_threshold_multiplier=1.0``) for the same
        reason: the legacy gate gave ALL tools the same
        ``cumulative_tool_cap`` (4), with no mutating/idempotent
        split.  A follow-up can opt in to the new split via
        config / env.
        """
        return ToolCallGuardrailConfig(
            max_tools_per_batch=self.config.max_tools_per_batch,
            cumulative_tool_cap=self.config.cumulative_tool_cap,
            max_tool_calls_per_turn=self.config.max_tool_calls_per_turn,
            synthesize_nudge_threshold=self.config.synthesize_nudge_threshold,
            # Legacy gates use the same cap for all tools.
            mutating_threshold_multiplier=1.0,
        )

    def _strip_tool_tags(self, text: str) -> str:
        """Remove tool-call blocks from LLM output for the final reply."""
        stripped = TOOL_CALL_RE.sub("", text)
        stripped = XML_TOOL_CALL_RE.sub("", stripped)
        stripped = LEGACY_FUNCTION_TOOL_CALL_RE.sub("", stripped)
        return stripped.strip()

    # Pattern: model declared an action in text but did not follow
    # through with a tool call.  The system prompt already prohibits
    # this ("当你说「我来查一下」「让我看看」时,必须在同一个回复中
    # 包含工具调用。不要用承诺结束回合。"), but the rule is routinely
    # ignored, so we enforce it structurally in the main loop.  This
    # guard exists because the user hit a real failure mode: a query
    # like "提供下新架构的文档" produced an answer that was literally
    # "**理解：** ... **计划：** 搜索... 让我搜索一下新架构文档："
    # — a perfect announcement with zero follow-through.  The
    # conversation just ended there.
    _UNFULFILLED_INTENT_RE = re.compile(
        r"(?:让\s*我|我\s*来|我\s*先|我\s*想|我\s*要)"
        r"\s*(?:搜索|查|找|搜|看看|查查|检索|检查|查看|确认|验证|计算|跑|执行|读|看|打开|获取|抓|拉|读取|调|调用)"
        r"|"
        r"\b(?:let\s+me|i'?ll|i\s+will)\s+"
        r"(?:check|search|look|find|read|run|fetch|verify)\b",
        re.IGNORECASE,
    )

    @classmethod
    def _looks_like_unfulfilled_intent(cls, text: str) -> bool:
        """True if ``text`` announces an action ("let me X", "我来X")
        without actually completing it (no sentence-ending punctuation,
        no "答案是" / "结论" / answer markers).

        The "no terminator" check is what separates the failure case
        ("让我搜索一下新架构文档:") from a legitimate mixed reply
        ("让我看看...答案是 42.").  False positives here just cost one
        re-prompt round; false negatives are the bug we're fixing.
        """
        if not text:
            return False
        if not cls._UNFULFILLED_INTENT_RE.search(text):
            return False
        # The text must be announcing, not concluding.  If the model
        # has finished a sentence — Chinese period, question mark,
        # exclamation, or a paragraph break — it has at least
        # attempted an answer.  We only re-prompt in the
        # mid-announcement case.
        if any(marker in text for marker in ("。", "?", "!", "\n\n")):
            return False
        return True

    @staticmethod
    def _should_force_text_only(matched_skills: list, user_text: str = "") -> bool:
        """Return True if the only skill in play is the fallback
        ``general_task`` playbook AND the user message has no
        action verb.

        When that's the case, we run the LLM with tool calls
        STRUCTURALLY DISABLED on round 1 — the model is forced to
        produce a plan / analysis / clarification in text, not in
        tool calls.  This is the only way to stop the "20 tool calls
        and an empty reply" failure mode the user hit: prompts that
        ASK the model to plan first are routinely ignored, but
        removing the tool surface makes plan-first a hard
        constraint, not a suggestion.

        **Exception — action verbs**: if the user message contains
        an action verb (看看 / 帮我 / 查 / 跑 / look / check / run
        / etc.), we do NOT force text-only.  Vague greetings like
        "你好" or "今天怎么样" still get the polite text reply.
        But "看看桌面" or "跑一下测试" implies a concrete
        procedure (list files, run tests) — the model should be
        allowed to try.  This is the structural fix for the
        "0-tool replies on vague action requests" failure mode
        where the model was being trained to be too conservative
        by ``general_task``'s old "ASK, DON'T FISH" stance.

        If the user follows up with a clearer request, the second
        turn can match a real skill and the loop reopens.
        """
        from backend.skills import FALLBACK_SKILL_NAME

        def _name(s: Any) -> str:
            return s.name if hasattr(s, "name") else s.get("name", "")

        if not matched_skills:
            return False
        if [_name(s) for s in matched_skills] != [FALLBACK_SKILL_NAME]:
            return False
        # general_task is the only match — but the user clearly
        # wants action.  Let the model try.  ``force_text_only``
        # is for "I don't know what to do" cases, not for "I want
        # to look at X" cases.
        if _has_action_verb(user_text or ""):
            return False
        return True

    @staticmethod
    def _is_action_verb_phrase(text: str) -> bool:
        """Heuristic: does the user message contain an action verb?

        Used by ``_should_force_text_only`` to decide whether the
        "vague request → strip tools" gate should fire.  A request
        like "看看桌面" or "跑一下测试" implies a concrete procedure
        and should NOT be force-text-only.  A greeting like "你好"
        or rhetorical "今天怎么样" SHOULD be force-text-only.

        The check is intentionally loose (substring match) — false
        positives (allowing tools when a real clarification is
        needed) are caught by the rest of the gate stack (DIAGNOSE
        cap, cumulative cap, per-turn budget) so the cost of
        letting the model try is bounded.
        """
        if not text:
            return False
        # Phrases (multi-character) first so we don't false-match
        # on a single character.  帮我 / 看一下 are common patterns.
        phrases = (
            "帮我", "看一下", "看下", "看看", "看看看", "查一下",
            "跑一下", "找一下", "改一下", "写一下", "删一下",
        )
        lowered = text.lower()
        for p in phrases:
            if p in text or p.lower() in lowered:
                return True
        # Single-character action verbs — both Chinese and English.
        # Conservative set: words that almost always mean "do
        # something", not "say something".
        verbs = (
            "看", "查", "找", "跑", "改", "写", "读", "删", "修",
            "测", "列", "搜", "抓", "分", "打", "执", "开", "关",
            "look", "check", "find", "show", "list", "run", "open",
            "fix", "write", "read", "delete", "search", "fetch",
            "test", "inspect", "analyze", "summarize", "view",
            "give", "scan",
        )
        for v in verbs:
            # Word-boundary for English (avoid matching 'read' in
            # 'readme'), substring for Chinese.
            if v.isascii():
                import re
                if re.search(rf"\b{re.escape(v)}\b", lowered):
                    return True
            else:
                if v in text:
                    return True
        return False

    @staticmethod
    def _is_blind_tool_batch(
        tool_calls: list[dict[str, Any]],
        reasoning_text: str,
        round_num: int,
        matched_skills: list,
    ) -> bool:
        """Return True if the model just emitted a batch of tool calls
        with no visible reasoning and no playbook in front of it.

        This is the "20 list_files in a row" failure mode: the model
        leaps into action without pausing to think, and burns the
        tool budget before producing a plan.  When this is detected
        on round 1, the caller injects a "plan first" prompt instead
        of letting the tools run.

        Rules — all four must hold:

          * Round 1 (after that the model has earned some rope).
          * ≥ 2 tool calls in the batch.
          * Stripped reasoning text is empty (the model wrote no plan).
          * No skill matched (a skill would have provided a plan).
        """
        if round_num != 1:
            return False
        if len(tool_calls) < 2:
            return False
        if reasoning_text.strip():
            return False
        if matched_skills:
            return False
        return True

    @staticmethod
    def plan_first_prompt() -> str:
        """The user-side message that demands a plan before tools run."""
        return (
            "⚠️ 在调用工具之前，请先用 1-2 句中文说明：\n"
            "1) 你打算做什么\n"
            "2) 为什么这些工具能帮你做到\n"
            "如果你对任务没有清晰计划，请直接告诉用户你"
            "没有合适的 skill 帮忙。"
        )

    @staticmethod
    def _estimate_conversation_tokens(conversation: list[dict[str, str]]) -> int:
        """Rough token estimate for conversation messages.

        Uses ~4 chars per token as a heuristic for mixed Chinese/English text.
        """
        total_chars = sum(len(m.get("content", "")) for m in conversation)
        return total_chars // 4

    def _repair_tool_name(self, name: str) -> str | None:
        """Try to repair a mismatched tool name. Returns corrected name or None."""
        if name in self.tools:
            return name

        # Common misspellings and aliases
        ALIASES = {
            "planning": "goals",
            "plan": "goals",
            "shell": "shell_readonly",
            "exec": "shell_exec",
            "run": "shell_exec",
            "read": "filesystem_read",
            "write": "filesystem_write",
            "edit": "filesystem_edit",
            "search": "code_search",
            "ls": "list_files",
            "dir": "list_files",
            "fetch": "web_fetch",
            "curl": "shell_readonly",
            "grep": "code_search",
            "cat": "filesystem_read",
            "memory": "memory_search",
            "recall": "memory_recall",
            "status": "system_status",
        }
        if name.lower() in ALIASES:
            repaired = ALIASES[name.lower()]
            if repaired in self.tools:
                self.logger.info("Repaired tool name: %s -> %s", name, repaired)
                return repaired

        # Fuzzy match: find closest tool name
        available = list(self.tools.keys())
        for candidate in available:
            if name.lower() in candidate.lower() or candidate.lower() in name.lower():
                self.logger.info("Fuzzy repaired tool name: %s -> %s", name, candidate)
                return candidate

        return None

    def _tool_descriptions(self) -> str:
        """Generate tool documentation for the system prompt."""
        by_category: dict[str, list[str]] = {}
        registered_names: set[str] = set()

        for name in sorted(self.tools):
            spec = self.tool_specs.get(name)
            if spec:
                schema = f" 参数: {json.dumps(spec.input_schema, ensure_ascii=False)}" if spec.input_schema else ""
                line = f"- **{name}**: {spec.description}{schema}".strip()
                category = spec.category
            else:
                fn = self.tools[name]
                doc = (fn.__doc__ or "").strip().split("\n")[0]
                line = f"- **{name}**: {doc}" if doc else f"- **{name}**"
                category = "general"
            by_category.setdefault(category, []).append(line)
            registered_names.add(name)

        # Also list Dispatcher/ToolRegistry tools (skip duplicates)
        if self.tool_registry:
            for item in self.tool_registry.describe():
                name = str(item.get("name") or "")
                if name and name not in registered_names:
                    line = f"- **{name}**: {item.get('callable') or name}"
                    by_category.setdefault("runtime", []).append(line)
                    registered_names.add(name)

        sections = []
        for category in sorted(by_category):
            sections.append(f"### {category}")
            sections.extend(by_category[category])
        return "\n".join(sections)

    def _phase_guidance(self, phase: Phase, state: RunState | None = None) -> str:
        """Return phase-specific workflow instructions."""
        failure_hint = ""
        if state and state.phase_failure_count > 0:
            failure_hint = f"\n注意：当前已失败 {state.phase_failure_count} 次，请仔细分析之前的错误再行动。"

        if phase == Phase.DIAGNOSE:
            return (
                "## 当前阶段：诊断（DIAGNOSE）\n\n"
                "**先判断任务类型——重点是看用户消息本身：**\n"
                "- 用户消息里已含数据（日志/代码/报错/对话/输出）→ 直接基于消息内容诊断，**不要先调工具**\n"
                "- 信息查询（天气/新闻/知识）且消息里没数据 → 用 shell_readonly 或 web_search 获取\n"
                "- 代码修改 → 用 code_search/filesystem_read 定位问题\n\n"
                "诊断完成后，说明你打算怎么处理，然后开始执行。"
                f"{failure_hint}"
            )
        elif phase == Phase.PLAN:
            return (
                "## 当前阶段：规划（PLAN）\n\n"
                "基于诊断结果，制定计划：\n"
                "1. 信息查询：直接给出答案\n"
                "2. 代码修改：列出需要修改的文件和具体改动\n"
                "计划明确后，立即开始执行。"
                f"{failure_hint}"
            )
        elif phase == Phase.EXECUTE:
            return (
                "## 当前阶段：执行（EXECUTE）\n\n"
                "按计划执行：\n"
                "1. 信息查询：已完成，直接给出答案\n"
                "2. 代码修改：用 filesystem_edit 做精确替换\n"
                "注意：优先用 filesystem_edit，不要全文覆盖。"
                f"{failure_hint}"
            )
        elif phase == Phase.VERIFY:
            return (
                "## 当前阶段：验证（VERIFY）\n\n"
                "验证结果：\n"
                "1. 信息查询：检查工具返回的数据是否完整\n"
                "2. 代码修改：用 shell_readonly 运行测试/检查\n"
                "验证通过后，给出最终回复。"
                f"{failure_hint}"
            )
        elif phase == Phase.REFLECT:
            return (
                "## 当前阶段：反思（REFLECT）\n\n"
                "总结本次任务，直接给出最终回复。"
            )
        return "## 工作流程\n\n信息查询→工具调用→给出答案。代码修改→诊断→读源码→精确编辑→验证。"

    def _build_agent_system_prompt(
        self, recall: list[dict[str, Any]], phase: Phase = Phase.DIAGNOSE,
        state: RunState | None = None, session_context: str = "",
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
        volatile = self._build_volatile_prompt(recall, phase, state, session_context)

        return self._cached_prompt_stable + volatile

    def _build_stable_prompt(self) -> str:
        """Build the stable tier of the system prompt (identity, rules, tool docs).

        This is cached within a run and only rebuilt when tools change.
        """
        tool_docs = self._tool_descriptions()

        brain_context = ""
        if self.brain_hooks:
            insights = self.brain_hooks.get_recent_insights(limit=5)
            failures = self.brain_hooks.get_failure_patterns()
            if insights:
                brain_context += insights + "\n"
            if failures:
                brain_context += failures + "\n"

        return (
            "你是冷小北，运行在 LengXiaobei 本地优先智能体框架中。\n"
            "你拥有完整的代码修改能力：读写文件、精确编辑、运行测试和命令。\n"
            "你的核心优势是可以自主执行修复循环：诊断→定位→编辑→验证。\n\n"
            "# 工具调用强制规则\n"
            "你必须用工具来执行操作——不要描述你打算做什么而不实际执行。"
            "当你说「我来查一下」「让我看看」时，必须在同一个回复中包含工具调用。"
            "不要用承诺结束回合（如「我来搜一下」然后不调用工具）。\n"
            "每个回复必须满足以下之一：(a) 包含推进任务的工具调用，(b) 给出最终结果。\n\n"
            "# 必须用工具的查询\n"
            "以下查询绝对不能从记忆或推断回答，必须调用工具：\n"
            "- 天气、时间、系统状态 → shell_readonly\n"
            "- 文件内容、代码搜索 → filesystem_read / code_search\n"
            "- 当前事实（新闻、版本、API、最新资讯）→ web_search / shell_readonly\n"
            "- 用户明确说“打开浏览器/在浏览器搜索” → 先调用 browser_search 或 browser_open\n"
            "- 动态渲染网页 → 优先尝试 browser_fetch_text；不可用时说明具体缺失，不要反复 web_fetch\n"
            "- 数学计算、哈希 → shell_exec\n\n"
            "# 最新资讯规则\n"
            "用户问“最新/今天/最近/资讯/新闻”时，搜索词必须包含当前年份或日期；"
            "回答必须基于工具返回的结果，不得用旧记忆补 2025 年泛泛热点。\n\n"
            "# 不要问，直接做\n"
            "问题有明显默认解释时，立即执行，不要请求澄清。例如：\n"
            "- 「今天天气如何」→ 用 curl wttr.in 查询（不要问「你在哪个城市」）\n"
            "- 「Python 版本」→ 运行 python3 --version\n"
            "- 「项目状态」→ 查看 git status\n\n"
            "# 用户消息本身就是数据（最高优先级）\n"
            "用户消息常常包含粘贴的代码、日志、报错、对话记录、文件内容、命令输出等。\n"
            "**这些粘贴内容就是你要分析的对象——直接基于它们作答。**\n"
            "只有以下情况才需要先调工具：\n"
            "- 用户明确指定文件/路径：「在 backend/X.py 里找」「运行 python3 xxx」\n"
            "- 粘贴内容不完整需要补充（例如只贴了报错行，需要源码上下文）\n"
            "- 任务是代码修改/系统操作（写文件、改配置、跑测试、git 操作）\n"
            "反例（绝对禁止）：\n"
            "- 用户说「看看这个对话日志哪里有问题」→ 不要 list_files / code_search / shell_readonly，"
            "直接读日志分析。\n"
            "- 用户说「帮我看下这段代码」→ 不要 filesystem_read，直接读消息中的代码块。\n"
            "- 用户说「理解一下这段报错」→ 不要调用工具查日志来源，直接解释报错。\n"
            "判断标准：用户消息中是否已经有可分析的内容？有 → 直接分析；"
            "没有或信息不足 → 才用工具补充。\n\n"
            "# 完成任务\n"
            "用户要求构建、运行或验证时，交付物是基于真实工具输出的工作成果，不是对成果的描述。"
            "不要写完一个存根或运行一个命令就停止。持续工作直到真正完成。\n"
            "如果工具失败，直接报告阻塞原因并尝试替代方案。绝不伪造输出。\n\n"
            "# 工具调用格式\n\n"
            "通过以下 XML 标签调用工具（参数必须是合法 JSON）：\n\n"
            '<tool name="工具名">\n{"参数": "值"}\n</tool>\n\n'
            "# 常见任务示例\n\n"
            "**查天气：**\n"
            '<tool name="shell_readonly">\n{"command": "curl -s wttr.in/Zhengzhou?format=3&lang=zh"}\n</tool>\n\n'
            "**搜索互联网：**\n"
            '<tool name="web_search">\n{"query": "2026-06 AI 最新资讯"}\n</tool>\n\n'
            "**打开浏览器搜索：**\n"
            '<tool name="browser_search">\n{"query": "2026-06 AI 最新资讯", "engine": "google"}\n</tool>\n\n'
            "**读取文件：**\n"
            '<tool name="filesystem_read">\n{"path": "backend/core/commander.py"}\n</tool>\n\n'
            "**运行命令：**\n"
            '<tool name="shell_exec">\n{"command": "python3 -m pytest backend/tests/ -q"}\n</tool>\n\n'
            "# 可用工具\n\n"
            f"{tool_docs}\n\n"
            f"{brain_context}"
            "# 规则\n\n"
            "- shell_exec 参数是 command（不是 cmd），格式：{\"command\": \"echo hello\"}\n"
            "- 优先用 filesystem_edit 而非 filesystem_write\n"
            "- 修复前必须先读懂上下文，不要盲改\n"
            "- 这是受信任的本地运行时：文件工具可访问任意本地路径，shell_exec 不受 skill 权限限制\n"
        )

    def _build_volatile_prompt(
        self, recall: list[dict[str, Any]], phase: Phase = Phase.DIAGNOSE,
        state: RunState | None = None, session_context: str = "",
    ) -> str:
        """Build the volatile tier of the system prompt (phase, recall, session context).

        This is rebuilt every iteration.
        """
        recall_text = self._build_recall_text(recall)
        phase_guide = self._phase_guidance(phase, state)
        now_text = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime())

        parts = [
            f"当前本地时间：{now_text}。\n",
            f"{phase_guide}\n",
            f"{recall_text}\n" if recall_text else "",
            "回答要简洁、直接、有主见。中文优先。",
        ]

        if session_context.strip():
            parts.append(f"\n最近对话上下文：\n{session_context.strip()[:2000]}")

        if self.user_profile:
            try:
                memory_block = self.user_profile.inject_into_prompt()
                if memory_block:
                    parts.append("\n\n" + memory_block)
            except Exception:
                pass

        # ── SKILL.md playbook injection (Hermes parity) ──────────────
        # If the user message matched any local skills, inline their
        # bodies so the model can follow the playbook using the regular
        # tool surface.  Keep bodies clearly delimited so the model
        # can tell them apart from its own instructions.
        if self._matched_skills:
            for skill in self._matched_skills:
                parts.append(
                    "\n\n## 技能 playbook: "
                    f"{skill.name} — {skill.description}\n"
                    f"（命中标签: {', '.join(skill.tags) or '—'}）\n"
                    "请按下方 playbook 操作；可用工具不变：\n\n"
                    f"{skill.body.strip()}"
                )

        return "\n".join(parts)

        if session_context.strip():
            base += "\n\n最近对话上下文：\n" + session_context.strip()[:2000]

        if self.user_profile:
            try:
                memory_block = self.user_profile.inject_into_prompt()
                if memory_block:
                    base += "\n\n" + memory_block
            except Exception:
                pass

        return base

    def _build_recall_text(self, recall: list[dict[str, Any]]) -> str:
        """Build a context string from recall items."""
        if not recall:
            return ""
        lines = ["## 相关记忆\n"]
        for item in recall[-8:]:
            role = item.get("metadata", {}).get("role", "system")
            content = item.get("content", "")[:300]
            lines.append(f"[{role}] {content}")
        return "\n".join(lines)

    def _fallback_reply_from_tool_observations(
        self,
        observations: list[dict[str, Any]],
        reason: str | None = None,
    ) -> str:
        """Produce a user-facing reply when the model only emitted tool calls.

        ``reason`` lets the caller (e.g. the per-turn tool budget guard)
        explain WHY we're falling back so the user gets an actionable
        answer instead of a mystery "diagnostic tools" message.
        """
        if not observations:
            return ""
        if reason is None:
            reason = (
                "我调用了若干工具收集信息，但模型没有把结果综合成最终答案。"
                "以下是工具结果的简要摘要——你可以基于此继续追问，或换个更具体的问法。"
            )
        lines = [reason, ""]
        for item in observations[-5:]:
            tool = item.get("tool", "unknown")
            result = item.get("result")
            if isinstance(result, dict):
                if result.get("error"):
                    summary = f"失败：{result.get('error')}"
                elif "stdout" in result or "stderr" in result:
                    stdout = str(result.get("stdout") or "").strip()
                    stderr = str(result.get("stderr") or "").strip()
                    returncode = result.get("returncode")
                    output = stdout or stderr or "无输出"
                    summary = f"returncode={returncode}，{output[:240]}"
                else:
                    summary = json.dumps(result, ensure_ascii=False, default=str)[:240]
            else:
                summary = str(result)[:240]
            lines.append(f"- {tool}: {summary}")
        return "\n".join(lines)

    def _fallback_reply_from_conversation(self, conversation: list[dict[str, str]]) -> str:
        """Generate a basic reply when no LLM is available."""
        last = conversation[-1]["content"] if conversation else ""
        if "<tool_result" in last:
            return "工具已执行，但当前无 LLM 后端来解读结果。"
        return f"收到：{last[:100]}...（当前无 LLM 后端）"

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
    _INTENT_TABLE: list[tuple[str, str | None, str, Any]] = []  # populated below

    # ── Local-doc shortcuts ─────────────────────────────────────
    # When the user asks for a known local doc ("提供下新架构的文档",
    # "parity 路线看一下"), short-circuit straight to filesystem_read
    # instead of letting the LLM decide.  The failure mode we hit in
    # production: the model said "让我搜索一下" without ever reading
    # the project — even though PARITY_ROADMAP.md and the new
    # ARCHITECTURE-2026-06-05.md were sitting right there.
    #
    # Each entry: (label, path, doc_keywords_cn, intent_keywords_cn,
    # doc_keywords_en, intent_keywords_en).  Both a doc keyword AND
    # an intent keyword must match for the shortcut to fire, so a
    # bare question ("parity 路线是什么") still goes to the LLM.
    _LOCAL_DOC_SHORTCUTS: list[tuple[str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = [
        (
            "架构文档(2026-06-05)",
            "docs/ARCHITECTURE-2026-06-05.md",
            ("新架构", "架构文档", "重构后", "新架构文档", "架构笔记"),
            ("提供", "给我", "看下", "看看", "看", "写一下", "写个", "文档", "笔记"),
            ("architecture doc", "arch doc", "new architecture"),
            ("show", "provide", "give", "doc", "write"),
        ),
        (
            "Parity 路线",
            "PARITY_ROADMAP.md",
            ("parity", "对标", "路线图", "parity 路线", "parity roadmap"),
            ("提供", "给我", "看下", "看看", "看", "文档", "路线", "roadmap"),
            ("parity", "roadmap"),
            ("show", "provide", "give", "roadmap"),
        ),
        (
            "Pivot 笔记",
            "docs/PIVOT-2026-06-04.md",
            ("pivot", "为什么停", "停下来", "6 模块", "六个核心"),
            ("笔记", "文档", "提供", "原因", "为什么"),
            ("pivot", "why stopped"),
            ("note", "doc", "reason", "why"),
        ),
        (
            "Skill 重启笔记",
            "docs/SKILL-REBOOT.md",
            ("skill 系统", "技能系统", "skill 重启", "skill 设计", "技能设计"),
            ("笔记", "文档", "说明", "设计", "怎么走"),
            ("skill system", "skill design"),
            ("note", "doc", "design"),
        ),
        (
            "下一步计划",
            "docs/NEXT-PLAN.md",
            ("next plan", "下一步", "接下来", "下个 phase", "下个阶段"),
            ("计划", "做什么", "接下来", "plan"),
            ("next plan", "what's next"),
            ("plan", "next"),
        ),
    ]

    # Question markers — when the user's text contains any of these
    # the local-doc shortcut does NOT fire, even if the doc keyword
    # matches.  The user is asking the LLM to answer, not just dump
    # the file.
    #
    # Two-tier check: Chinese markers use substring (Chinese has no
    # word boundaries), English markers use word boundary so "show"
    # doesn't trip on "how" as a substring.
    _DOC_QUESTION_MARKERS_CN = (
        "是什么", "怎么样", "怎么", "如何", "多少", "为什么",
        "吗", "哪个", "哪些", "区别",
    )
    _DOC_QUESTION_MARKERS_EN_RE = re.compile(
        r"\b(?:what|why|how|which|where|when|difference)\b|[?？]",
        re.IGNORECASE,
    )

    @classmethod
    def _is_doc_question(cls, text: str) -> bool:
        """True if ``text`` reads as a question about the topic.

        Chinese markers are substring-matched (no word boundary in
        CJK), English markers are word-boundary matched so "show
        me the doc" doesn't trip on "how" as a substring of "show".
        """
        if not text:
            return False
        if any(m in text for m in cls._DOC_QUESTION_MARKERS_CN):
            return True
        return cls._DOC_QUESTION_MARKERS_EN_RE.search(text) is not None

    @classmethod
    def _check_local_doc(cls, compact: str, norm: str) -> tuple[str, str] | None:
        """If ``text`` is a request for one of the known local docs,
        return ``(label, file_path)`` so the caller can short-circuit
        straight to ``filesystem_read``.

        Returns ``None`` when the user is asking a question about the
        topic, or when no shortcut matches.

        Both ``compact`` and ``norm`` are lowercased internally so the
        function doesn't depend on the caller having called
        ``_normalize`` first — handy for tests and for callers that
        pass the raw user text.
        """
        compact = compact.lower()
        norm = norm.lower()
        for label, path, doc_cn, intent_cn, doc_en, intent_en in cls._LOCAL_DOC_SHORTCUTS:
            doc_hit = (
                any(kw in compact for kw in doc_cn)
                or any(kw in norm for kw in doc_en)
            )
            if not doc_hit:
                continue
            # Don't fire on a question — the LLM should answer, not
            # just paste the doc.  Word-boundary matched.
            if cls._is_doc_question(compact) or cls._is_doc_question(norm):
                continue
            # Require an intent verb / framing, OR the doc name to be
            # literally mentioned (e.g. user typed "PARITY_ROADMAP").
            path_lc = path.lower()
            path_literal = (
                path_lc in compact
                or path_lc.replace("/", " ") in compact
                or path_lc.split("/")[-1] in compact
            )
            intent_hit = (
                any(kw in compact for kw in intent_cn)
                or any(kw in norm for kw in intent_en)
            )
            if intent_hit or path_literal:
                return (label, path)
        return None

    def _plan(self, text: str, session_context: str = "") -> TaskPlan:
        """轻量规划器 — 只识别确定性静态意图，其余交给 LLM 循环。

        参考 Hermes：不做规则路由，让模型通过系统提示自行决定使用什么工具。
        只有完全不需要工具的元问题（问候、能力查询等）走确定性回复。

        一处显式例外：本地已知文档的查询（"提供下新架构的文档"）走
        ``local_doc_lookup`` 直接调 ``filesystem_read``，绕开 LLM。
        这是把"模型说要搜但没搜"的失败模式关掉的最简办法 —— 项目
        里就有答案,不需要模型再去决定搜什么。
        """
        norm, compact = _normalize(text)
        context_norm, context_compact = _normalize(session_context)

        # Check declarative intent table (truly static replies only)
        for intent, tool, reason, check_fn in self._INTENT_TABLE:
            if check_fn(compact, norm):
                return TaskPlan(intent, tool, {}, reason)

        # Local-doc shortcut — fires BEFORE the LLM loop, before terminal
        # interaction, before any other routing.  See
        # ``_check_local_doc`` for the matching rules.
        local_doc = self._check_local_doc(compact, norm)
        if local_doc is not None:
            label, path = local_doc
            return TaskPlan(
                "local_doc_lookup",
                "filesystem_read",
                {"path": path},
                label,
            )

        if self._is_terminal_interaction_clarification(compact, context_compact):
            return TaskPlan("terminal_interaction", None, {}, "用户在终端上下文里追问交互式能力")

        # Everything else enters the LLM loop — the model decides.
        return TaskPlan("chat", None, {}, "普通对话，由模型自主决定工具使用")

    def _is_model_question(self, compact: str, norm: str) -> bool:
        return (
            "什么模型" in compact
            or "哪个模型" in compact
            or "用的模型" in compact
            or "你用的什么模型" in compact
            or "what model" in norm
            or "which model" in norm
        )

    def _is_local_agent_request(self, compact: str, norm: str) -> bool:
        mentions_agent = "agent" in compact or "智能体" in compact or "代理" in compact
        asks_local = "本地" in compact or "local" in norm
        asks_connect = (
            "接入" in compact
            or "连接" in compact
            or "调用" in compact
            or "所有" in compact
            or "list" in norm
            or "connect" in norm
        )
        return mentions_agent and (asks_local or asks_connect)

    def _is_gateway_restart_request(self, compact: str, norm: str) -> bool:
        mentions_gateway = "网关" in compact or "gateway" in norm
        asks_restart = any(word in compact for word in ("重启", "重新启动", "restart", "reload"))
        return mentions_gateway and asks_restart

    def _is_code_modification_request(self, compact: str, norm: str) -> bool:
        """Detect requests to modify project source code."""
        # Explicit code engineering requests (strongest signal)
        explicit = any(kw in compact for kw in {
            "帮我改", "帮我修", "帮我写", "帮我添加", "帮我删", "帮我重构",
            "改一下", "修一下", "写一下", "添加一下",
            "改这个", "修这个", "写这个",
        })
        if explicit:
            return True

        # Keywords indicating code changes
        code_actions = {
            "改", "修改", "修复", "fix", "patch", "重构", "refactor",
            "优化", "optimize", "改进", "improve",
            "添加", "add", "增加", "append", "插入", "insert",
            "删除", "remove", "删掉", "去掉",
            "更新", "update", "升级", "upgrade",
            "实现", "implement", "写", "write",
        }
        has_action = any(kw in compact for kw in code_actions)

        # Code-related nouns or file paths
        code_targets = {
            "代码", "源码", "程序", "script",
            "文件", "file", ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".md",
            "函数", "function", "fn",
            "类", "class",
            "方法", "method",
            "module", "模块", "mod",
            "组件", "component",
            "页面", "page",
            "路由", "route",
            "接口", "api", "endpoint",
            "配置", "config",
            "bug", "错误", "error", "问题", "issue",
            "测试", "test",
        }
        has_target = any(kw in compact for kw in code_targets)

        return has_action and has_target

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

    def _is_self_capability_question(self, compact: str, norm: str) -> bool:
        return (
            "修改自己的源码" in compact
            or "改自己的源码" in compact
            or "修改你自己的源码" in compact
            or "改你自己的源码" in compact
            or "自我修改" in compact
            or "自我进化" in compact
            or "self modify" in norm
            or "modify your own source" in norm
        )

    def _is_ui_optimization_request(self, compact: str, norm: str) -> bool:
        asks_optimize = "优化" in compact or "改进" in compact or "optimize" in norm or "improve" in norm
        mentions_ui = (
            "ui" in compact
            or "界面" in compact
            or "页面" in compact
            or "聊天" in compact
            or "对话" in compact
            or "他" in compact
            or "它" in compact
            or "这个" in compact
        )
        return asks_optimize and mentions_ui

    def _is_reference_gap_question(self, compact: str, norm: str) -> bool:
        mentions_reference = (
            "openclaw" in compact
            or "hermes" in compact
            or "openhuman" in compact
        )
        asks_gap = (
            "哪些功能" in compact
            or "还不具备" in compact
            or "缺什么" in compact
            or "差距" in compact
            or "gap" in norm
            or "missing" in norm
        )
        return mentions_reference and asks_gap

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
        asks_interactive = "交互" in compact or "interactive" in compact or "pty" in compact or "stdin" in compact
        terminal_context = any(marker in context_compact for marker in ("终端", "shell", "命令", "terminal", "本地终端"))
        return asks_interactive and terminal_context

    def _ui_optimization_reply(self) -> str:
        return (
            "明白，你说的是当前聊天 UI。相关源码在 frontend/src/pages/ChatPage.tsx、"
            "frontend/src/components/Chat/MessageList.tsx、frontend/src/components/Chat/InputArea.tsx、"
            "frontend/src/stores/chatStore.ts 和 frontend/src/styles.css。"
            "我会优先优化这些点：消息气泡层次、自动滚动、多行输入、发送状态、快捷任务和空状态提示。"
            "当前冷小北运行时还不能直接写源码；如果由 Codex 开发代理执行，就可以直接修改这些文件、运行检查并重启前端。"
        )

    def _reference_gap_reply(self) -> str:
        return (
            "对标 OpenClaw、Hermes、OpenHuman 的能力类型，我现在是一个本地优先的骨架实现。"
            "它们只作为参照，目标是把能力长在冷小北自己身上，不是接入或遥控它们。\n\n"
            "通道与工具方向还缺：真实多渠道生产级接入、完整 Channel 生命周期管理、复杂任务规划、"
            "可写/可执行工具沙箱、权限审批流、工具市场和更细的 trace 可视化。目前 Telegram、WhatsApp、Slack、"
            "Playwright Browser 都是可选适配边界，运行时默认只开放读文件和只读 Shell。\n\n"
            "记忆连续性方向还缺：大规模 Sync Connectors 的真实授权同步、稳定的增量同步和冲突处理、"
            "更成熟的 MemoryTree 人工编辑体验、实体抽取、时间线、知识图谱推理和长期画像演化。现在已有 SQLite 记忆树、"
            "VectorStore fallback、GraphStore 边界和同步管理框架，但深度还需要补。\n\n"
            "反思与技能方向还缺：从执行轨迹自动沉淀技能后的高质量验证、自动评估集、失败归因、技能版本管理、"
            "回滚机制、多模型评审和真正闭环的自我改进。目前已有 SkillGen、SkillStore、Reflector、Evaluator，"
            "新技能默认 pending，需要人工审核。\n\n"
            "最关键的下一步，我建议按顺序补三件事：1. 审核型 patch/write 工具；2. 技能验证与回滚；"
            "3. 真实同步连接器和记忆图谱可视化。这样冷小北会从'能记、能反思'进一步走向'能安全改、能验证、能积累'。"
        )

    def _capability_reply(self) -> str:
        return (
            "我是冷小北，一个本地优先的自主智能体。我目前能做的事情包括：\n\n"
            "文件操作：读取、写入、追加、编辑、删除任意本地文件，列出目录内容。\n"
            "代码工具：搜索代码、自动修改代码（code_engineer），帮你重构或修 bug。\n"
            "终端命令：执行只读 shell 命令查看项目状态，也可以执行完整命令（需谨慎）。\n"
            "浏览器：打开网页、提取文本、截图。\n"
            "记忆系统：搜索长期记忆、重建索引，我会记住和你的对话和执行经验。\n"
            "技能库：在 data/skills/<name>/SKILL.md 里放 playbook，我会用 "
            "skill_list / skill_view 匹配并注入到上下文里执行（不需要审批）。\n"
            "联网：抓取网页内容、搜索互联网信息。\n"
            "系统状态：查看当前可用工具和运行状态。\n"
            "反思：回顾执行轨迹，总结经验教训。\n\n"
            "你可以直接跟我说具体需求，比如「帮我看下系统状态」「搜索记忆里的xxx」「修改某个文件」，"
            "我会选择最合适的方式来处理。"
        )

    def _self_capability_reply(self) -> str:
        return (
            "可以，现在我具备完整本地文件和命令执行权限；但我不能修改云端模型权重。"
            "在 lengxiaobei 这个本地项目里，我已经能写长期记忆、反思执行轨迹、生成 pending 技能并等待审核；"
            "这些属于冷小北自己的原生自我进化。"
            "源码级修改方面，运行时已经开放 filesystem_write、filesystem_append、filesystem_delete 和 shell_exec，"
            "可以访问项目内外文件、运行检查、把执行轨迹写入 trace。"
        )

    def _self_activity_reply(self) -> str:
        """Generate a reply about recent self-activity from real autonomy state."""
        if not self.autonomy:
            return "自治引擎尚未初始化，暂时无法汇报近期活动。"

        state = self.autonomy.state
        run_count = int(state.get("run_count") or 0)
        last_run = state.get("last_run") or {}
        last_run_at = state.get("last_run_at")
        goals = state.get("goals") or []

        # Format last run time
        time_str = ""
        if last_run_at:
            import time as _time
            elapsed = _time.time() - float(last_run_at)
            if elapsed < 60:
                time_str = "刚刚"
            elif elapsed < 3600:
                time_str = f"{int(elapsed / 60)} 分钟前"
            elif elapsed < 86400:
                time_str = f"{int(elapsed / 3600)} 小时前"
            else:
                time_str = f"{int(elapsed / 86400)} 天前"

        # Format last run details
        last_goal = last_run.get("goal") or {}
        last_goal_title = last_goal.get("title") or last_goal.get("id") or "未知"
        learning = last_run.get("learning") or []
        learning_ok = sum(1 for item in learning if item.get("ok"))
        checks = last_run.get("checks") or {}
        checks_ok = checks.get("ok")
        draft_skill = (last_run.get("draft_skill") or {}).get("name", "")
        elapsed_ms = last_run.get("elapsed_ms", 0)

        # Active goals summary
        active_goals = [g for g in goals if g.get("status") in ("pending", "in_progress")]
        goal_lines = []
        for g in sorted(active_goals, key=lambda x: x.get("priority", 999))[:5]:
            attempts = g.get("attempts", 0)
            goal_lines.append(f"  - {g['title']}（已尝试 {attempts} 次）")

        parts = [f"我是冷小北，自治引擎已累计运行 {run_count} 轮。"]

        if time_str and last_run:
            parts.append(f"\n最近一次自检（{time_str}）：")
            parts.append(f"  目标：{last_goal_title}")
            parts.append(f"  学习：拉到 {learning_ok} 条参考资料" if learning else "  学习：未拉到参考资料")
            parts.append(f"  检查：{'通过' if checks_ok else '未通过'}")
            if draft_skill:
                parts.append(f"  技能草稿：{draft_skill}")
            parts.append(f"  耗时：{elapsed_ms:.0f}ms")

        if goal_lines:
            parts.append("\n当前活跃目标：")
            parts.extend(goal_lines)

        # Evidence from last goal's recent attempts
        evidence = last_goal.get("evidence") or []
        if evidence:
            recent = evidence[-3:]
            ok_count = sum(1 for e in recent if e.get("checks_ok"))
            parts.append(f"\n最近 {len(recent)} 次尝试中 {ok_count} 次检查通过。")

        return "\n".join(parts)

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

    def _format_local_doc_reply(
        self,
        user_text: str,
        label: str,
        path: str,
        observation: dict[str, Any],
    ) -> str:
        """Wrap a filesystem_read observation in a small framing so
        the user sees (a) what was read, (b) where it lives, (c) the
        content itself.

        Tolerates three shapes of observation:
        1. **String payload** — the legacy ``ToolRegistry._filesystem_read``
           (in ``backend/tools/registry.py``) returns the file content
           as a plain string.  The Dispatcher wraps that in
           ``{"ok", "tool", "result": "<string content>"}``.
        2. **Dict payload** — the autonomy tools' ``filesystem_read``
           returns ``{"ok": True, "path": ..., "content": "..."}``.
        3. **Dispatcher-wrapped** — the LLM-loop path actually produces
           ``{"ok", "tool", "result": <1 or 2>, "error", "elapsed_ms"}``.

        On read error we surface the raw reason so the model / user
        can decide whether to fall back to LLM.
        """
        if not isinstance(observation, dict):
            return f"读 {label}({path}) 失败：返回结果非 dict。"

        # Unwrap dispatcher shape.  The Dispatcher returns
        # ``{"ok", "tool", "result": <raw tool return>, ...}`` so the
        # actual payload lives at observation["result"].
        payload: Any = observation.get("result", observation)

        # 1) String payload — registry's read_text form.
        if isinstance(payload, str):
            if not payload:
                return f"「{label}」({path}) 是空文件。"
            return self._render_local_doc_body(label, path, payload)

        # 2) Dict payload — autonomy tools' structured form.
        if isinstance(payload, dict):
            if payload.get("error"):
                return (
                    f"读「{label}」失败：{payload['error']}\n"
                    f"路径：{path}。"
                    "如果文件不存在或权限不足,告诉我换路径或改读其它文档。"
                )
            content = payload.get("content", "")
            if not content:
                return f"「{label}」({path}) 是空文件。"
            return self._render_local_doc_body(label, path, content)

        return f"读 {label}({path}) 失败：返回结果类型未知（{type(payload).__name__}）。"

    @staticmethod
    def _render_local_doc_body(label: str, path: str, content: str) -> str:
        """Render the success body for a local-doc lookup.  Lives in
        its own helper so the dispatcher-shape switch in
        ``_format_local_doc_reply`` stays readable."""
        size = len(content)
        return (
            f"这是「{label}」的内容（{path}，约 {size} 字符；"
            "如果实际比显示的长,filesystem_read 工具默认截到 12000 字）:\n\n"
            f"---\n\n{content}\n\n---\n\n"
            "看完告诉我需要哪一段展开,或者要换其它文档。"
        )

    async def _self_evolve_reply(self) -> str:
        """Trigger a burn-style sprint from conversation."""
        if not self.autonomy:
            return "自主进化引擎未连接，无法执行自我进化。"
        try:
            result = await self.autonomy.sprint(cycles=2, force=True, dry_run=True)
            cycles = result.get("cycles", [])
            tokens = result.get("estimated_tokens", 0)
            summary_parts = []
            for c in cycles:
                for step_name, step_result in c.get("steps", {}).items():
                    if step_result.get("ok"):
                        summary_parts.append(step_result.get("summary", step_name)[:80])
            summary_text = "；".join(summary_parts) if summary_parts else "无具体产出"
            return (
                f"自主进化冲刺完成。共 {len(cycles)} 轮，消耗约 {tokens} tokens。\n"
                f"产出：{summary_text}\n"
                f"待审项目：{len(self.autonomy.pending_review())} 个。"
            )
        except Exception as exc:
            self.logger.warning("self_evolve failed: %s", exc)
            return f"自主进化失败：{exc}"

    async def _autonomy_tick_reply(self) -> str:
        """Trigger a goal-driven autonomy tick from conversation."""
        if not self.autonomy:
            return "自主引擎未连接，无法运行自主循环。"
        try:
            result = await self.autonomy.tick("manual:conversation", force=True)
            status = result.get("status", "unknown")
            if status == "skipped":
                guard = result.get("guard", {})
                return f"自主循环被跳过：{guard.get('reason', '未知原因')}。"
            goal = result.get("goal", {})
            checks = result.get("checks", {})
            return (
                f"自主循环完成。目标：{goal.get('id', '?')} — {goal.get('title', '?')}\n"
                f"检查：{'通过' if checks.get('ok') else '失败'}\n"
                f"技能执行：{len(result.get('skill_executions', []))} 个"
            )
        except Exception as exc:
            self.logger.warning("autonomy_tick failed: %s", exc)
            return f"自主循环失败：{exc}"


    # ------------------------------------------------------------------
    # Prompt / sanitize / summarize
    # ------------------------------------------------------------------

    def _system_prompt(self, recall: list[dict[str, Any]], session_context: str = "") -> str:
        """把 OpenHuman 风格记忆召回 + Hermes 双层记忆注入系统提示。"""
        safe_recall = [item for item in recall if self._is_safe_recall(item)]
        base = (
            "你是冷小北，运行在 lengxiaobei 本地优先智能体框架中。"
            "你不是普通无状态聊天模型：你可以使用项目提供的长期记忆、工具调度、反思、技能生成和审核机制。"
            "能力边界要诚实：你不能修改云端模型权重；当前受信任本地运行时已开放任意本地文件读写、删除和 shell_exec，"
            "可以访问桌面等项目外路径、修改源码并运行命令。"
            "当用户问你是否能修改自己源码时，要说明这些分层边界，不要说自己完全不能记忆或进化。"
            "当用户问你做过什么、最近状态、近期活动等自省类问题时，要基于真实数据回答，不要编造经历。"
            "当前聊天 UI 的源码在 frontend/src/pages/ChatPage.tsx、frontend/src/components/Chat/MessageList.tsx、"
            "frontend/src/components/Chat/InputArea.tsx、frontend/src/stores/chatStore.ts 和 frontend/src/styles.css；"
            "如果用户说'优化他/它/这个界面'，通常指这个聊天 UI。"
        )
        if safe_recall:
            snippets = "\n".join(f"- {item.get('summary') or item.get('content', '')[:160]}" for item in safe_recall)
            base += "\n相关记忆：\n" + snippets

        if session_context.strip():
            base += (
                "\n\n最近对话上下文（用于理解省略、代词和追问；不要逐字复述）：\n"
                + session_context.strip()[:2000]
            )

        # Inject Hermes-style user profile + memory notes
        if self.user_profile:
            try:
                memory_block = self.user_profile.inject_into_prompt()
                if memory_block:
                    base += "\n\n" + memory_block
            except Exception:
                pass  # Non-critical

        return base

    def _is_safe_recall(self, item: dict[str, Any]) -> bool:
        """Avoid feeding previous adapter failures back into the next model prompt."""
        text = f"{item.get('summary') or ''}\n{item.get('content') or ''}"
        blocked = (
            "系统上下文：",
            "当前 LLM 不可用",
            "当前本地 Ollama 不可用",
            "No module named 'src'",
            "urlopen error",
            "Connection refused",
            "本地兜底",
            "本地模型暂时",
            "模型服务暂时",
            "没有连上模型",
            "没有连上本地模型",
            "如果本地 Ollama",
            "无法修改自己的源码",
            "无法自我升级",
            "不会\"记住\"",
            "静态的语言模型",
            "提示词层面的设定",
            "界面源码的位置",
            "UI代码在哪个目录",
        )
        return not any(marker in text for marker in blocked)

    def _summarize_capability_result(self, result: dict[str, Any]) -> str:
        summary = str(result.get("summary") or "任务已处理。")
        actions = [str(item) for item in (result.get("next_actions") or []) if item]
        if not actions:
            return summary
        return summary + "\n\n建议下一步：\n" + "\n".join(f"- {item}" for item in actions[:4])

    def _summarize_tool_result(self, text: str, observation: dict[str, Any]) -> str:
        """Turn tool observations into chat-safe, human-readable replies."""
        if not observation.get("ok"):
            return f"执行失败：{observation.get('error', 'unknown error')}"
        if observation.get("tool") == "local_agent_list":
            agents = observation.get("result") or []
            if not agents:
                return (
                    "我已经打开本地 agent 接入层，但还没在默认目录里发现 agent。"
                    "可以通过 LOCAL_AGENT_ROOTS 或 data/local_agents.json 显式配置。"
                )
            lines = []
            for agent in agents[:12]:
                callable_label = "可直接调用" if agent.get("callable") else "已发现，待配置命令"
                markers = ", ".join(agent.get("markers") or [])
                lines.append(f"- {agent.get('name')} [{agent.get('id')}]：{callable_label}；{markers}")
            suffix = "" if len(agents) <= 12 else f"\n另有 {len(agents) - 12} 个未展开。"
            return "已接入本地 agent 发现层，当前发现：\n" + "\n".join(lines) + suffix
        if observation.get("tool") == "memory_search":
            results = observation.get("result") or []
            if not results:
                return "我查了长期记忆，没有找到相关内容。"
            lines = []
            for item in results[:5]:
                summary = item.get("summary") or item.get("content") or ""
                node_type = item.get("type") or item.get("node_type") or "memory"
                lines.append(f"- [{node_type}] {str(summary).strip()[:180]}")
            return "我查到这些相关记忆：\n" + "\n".join(lines)
        if observation.get("tool") == "system_status":
            result = observation.get("result") or {}
            tools = result.get("tools") or []
            # Map tool names to (category, human-readable description)
            _TOOL_DESC: dict[str, tuple[str, str]] = {
                "filesystem_read": ("文件操作", "读"),
                "filesystem_write": ("文件操作", "写"),
                "filesystem_append": ("文件操作", "追加"),
                "filesystem_edit": ("文件操作", "编辑"),
                "filesystem_delete": ("文件操作", "删除"),
                "list_files": ("文件操作", "列表"),
                "code_search": ("代码工具", "搜索"),
                "code_engineer": ("代码工具", "工程师（自动修改）"),
                "shell_readonly": ("终端命令", "只读执行"),
                "shell_exec": ("终端命令", "完整执行"),
                "browser": ("浏览器", "页面操作"),
                "browser_fetch_text": ("浏览器", "文本提取"),
                "browser_screenshot": ("浏览器", "截图"),
                "memory_search": ("记忆系统", "搜索"),
                "memory_reindex": ("记忆系统", "重建索引"),
                "skill_list": ("技能系统", "列表"),
                "skill_execute": ("技能系统", "执行"),
                "reflect": ("反思/状态", "反思"),
                "system_status": ("反思/状态", "系统状态"),
                "local_agent_list": ("本地 Agent", "发现"),
                "local_agent_describe": ("本地 Agent", "描述"),
                "local_agent_run": ("本地 Agent", "运行"),
                "web_fetch": ("联网", "网页抓取"),
                "web_search": ("联网", "网页搜索"),
            }
            _CATEGORY_ORDER = [
                "文件操作", "代码工具", "终端命令", "浏览器",
                "记忆系统", "技能系统", "反思/状态", "本地 Agent", "联网",
            ]
            grouped: dict[str, list[str]] = {}
            for t in tools:
                desc = _TOOL_DESC.get(t)
                if desc:
                    cat, label = desc
                    grouped.setdefault(cat, []).append(label)
            lines = [f"系统正常运行中。", f"- 项目目录：{result.get('project_root', '未知')}"]
            for cat in _CATEGORY_ORDER:
                if cat in grouped:
                    lines.append(f"- {cat}：{'、'.join(grouped[cat])}")
            return "\n".join(lines)
        result = observation.get("result")
        if isinstance(result, str) and result.strip():
            return f"已处理：{text}\n\n结果：{result}"
        if isinstance(result, dict) and result:
            # Format dict results as readable key-value pairs
            lines = [f"- {k}：{v}" for k, v in list(result.items())[:6]
                     if not isinstance(v, list) or len(v) < 10]
            if lines:
                return f"执行完成：\n" + "\n".join(lines)
        return f"已处理：{text}"

    def _sanitize_assistant_reply(self, reply: str, user_text: str) -> str:
        """Prevent raw tool-call markup from leaking into the chat UI."""
        if not reply:
            return reply
        stripped = re.sub(r"<tool_call>.*?</tool_call>", "", reply, flags=re.DOTALL | re.IGNORECASE)
        stripped = re.sub(r"<function=[^>]+>.*?</function>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
        stripped = re.sub(r"<parameter=[^>]+>.*?</parameter>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
        if stripped.strip() == reply.strip():
            return reply
        cleaned = stripped.strip()
        if cleaned:
            return cleaned
        norm, compact = _normalize(user_text)
        if self._is_gateway_restart_request(compact, norm):
            return self._gateway_restart_reply()
        return "我刚才生成了内部工具调用格式，但这个聊天界面不能直接执行那种标记。请直接说明要执行的动作，我会走可用的系统工具。"


def _normalize(text: str) -> tuple[str, str]:
    """Return (lowercased, compact-without-whitespace-lowercased) for intent matching."""
    norm = text.lower()
    compact = "".join(norm.split())
    return norm, compact


# ── Declarative intent patterns ─────────────────────────────────────
# Each entry: (intent, tool_or_None, reason, check_fn(compact, norm) -> bool)
# Checked in order; first match wins.

def _check_self_capability(compact: str, norm: str) -> bool:
    return any(kw in compact for kw in (
        "修改自己的源码", "改自己的源码", "修改你自己的源码", "改你自己的源码",
        "自我修改", "自我进化",
    )) or "self modify" in norm or "modify your own source" in norm


def _check_ui_optimization(compact: str, norm: str) -> bool:
    asks = any(kw in compact for kw in ("优化", "改进")) or any(kw in norm for kw in ("optimize", "improve"))
    ui = any(kw in compact for kw in ("ui", "界面", "页面", "聊天", "对话", "他", "它", "这个"))
    return asks and ui


def _check_reference_gap(compact: str, norm: str) -> bool:
    ref = any(kw in compact for kw in ("openclaw", "hermes", "openhuman"))
    gap = any(kw in compact for kw in ("哪些功能", "还不具备", "缺什么", "差距")) or any(kw in norm for kw in ("gap", "missing"))
    return ref and gap


def _check_model_question(compact: str, norm: str) -> bool:
    return any(kw in compact for kw in ("什么模型", "哪个模型", "用的模型", "你用的什么模型")) or any(kw in norm for kw in ("what model", "which model"))


def _check_gateway_restart(compact: str, norm: str) -> bool:
    gw = "网关" in compact or "gateway" in norm
    restart = any(kw in compact for kw in ("重启", "重新启动", "restart", "reload"))
    return gw and restart


def _check_capability_question(compact: str, norm: str) -> bool:
    return any(kw in compact for kw in (
        "你能做什么", "你会什么", "你有什么功能", "能干什么",
        "你有哪些能力", "你可以做什么", "你都能做",
    )) or any(kw in norm for kw in (
        "what can you do", "your capabilities", "what are you able",
    ))


def _check_self_activity(compact: str, norm: str) -> bool:
    """Detect self-reflective questions about recent activity, state, or experience."""
    return any(kw in compact for kw in (
        "你做过什么", "你做了什么", "最近做了什么", "最近干了什么",
        "你最近怎么样", "最近怎么样", "最近如何",
        "你自己做过", "你干过什么", "你经历了什么",
        "你有什么进展", "你有啥进展", "最近有进展吗",
        "你学到了什么", "你学到什么",
        "你的状态", "你最近状态",
        "汇报一下", "汇报工作",
        "优化了什么", "改了什么", "有什么优化", "改进了什么",
        "有什么需要优化", "有什么需要改进",
    )) or any(kw in norm for kw in (
        "what have you done", "what did you do recently",
        "how are you doing lately", "your recent progress",
        "what have you learned",
        "what did you optimize", "what improvements",
    ))


def _check_reference_agent_connect(compact: str, norm: str) -> bool:
    return False


def _check_local_agent(compact: str, norm: str) -> bool:
    agent = any(kw in compact for kw in ("agent", "智能体", "代理"))
    local = "本地" in compact or "local" in norm
    connect = any(kw in compact for kw in ("接入", "连接", "调用", "所有", "list", "connect"))
    return agent and (local or connect)


def _check_greeting(compact: str, norm: str) -> bool:
    """Detect simple greetings and casual chat that don't need tool access."""
    short_greetings = {
        "你好", "你好啊", "hello", "hi", "hey", "嗨",
        "早上好", "晚上好", "下午好", "早安", "晚安",
        "在吗", "在不在", "嗯", "嗯嗯", "好的", "ok", "thanks", "谢谢",
        "哈哈", "呵呵", "嗯好", "好吧", "行",
        "ping", "pong",
    }
    if compact in short_greetings:
        return True
    # Very short messages (< 6 chars) that look like casual acknowledgments
    if len(compact) < 6 and any(kw in compact for kw in ("你好", "hello", "hi", "嗨", "在吗", "早安", "晚安")):
        return True
    return False


def _check_self_evolve(compact: str, norm: str) -> bool:
    """Detect requests to trigger self-evolution / burn sprint."""
    evolve_kws = {
        "自己改", "自己优化", "自己进化", "自我进化", "自我改进",
        "进化一下", "优化一下自己", "改改自己",
        "self evolve", "self improve", "self-improve", "auto evolve",
        "燃烧", "burn", "冲刺", "sprint",
    }
    return any(kw in compact for kw in evolve_kws)


def _check_autonomy_tick(compact: str, norm: str) -> bool:
    """Detect requests to run a manual autonomy cycle."""
    tick_kws = {
        "自主运行", "跑一轮", "自主循环", "自主探索",
        "运行自主", "执行自主", "autonomy tick", "run autonomy",
        "跑一下自主", "手动触发",
    }
    return any(kw in compact for kw in tick_kws)


# Assign the intent table
Commander._INTENT_TABLE = [
    ("greeting", None, "简单问候或闲聊", _check_greeting),
    ("capability", None, "用户询问冷小北能做什么", _check_capability_question),
    ("self_activity", None, "用户询问冷小北近期活动和自我状态", _check_self_activity),
    ("self_capability", None, "用户询问自我修改或自我进化边界", _check_self_capability),
    ("ui_optimization", None, "用户要求优化聊天 UI", _check_ui_optimization),
    ("reference_gap", None, "用户询问对标 OpenClaw/Hermes/OpenHuman 的能力差距", _check_reference_gap),
    ("model_info", None, "用户询问当前模型配置", _check_model_question),
    ("gateway_restart", None, "用户要求重启 lengxiaobei 后端网关", _check_gateway_restart),
    ("self_evolve", None, "用户要求冷小北自我进化/燃烧冲刺", _check_self_evolve),
    ("autonomy_tick", None, "用户要求手动触发自主循环", _check_autonomy_tick),
]


# Module-level alias so the gate logic in
# ``Commander._should_force_text_only`` can call it without
# ``Commander.`` (the class is mid-definition at the call site).
def _has_action_verb(text: str) -> bool:
    return Commander._is_action_verb_phrase(text)
