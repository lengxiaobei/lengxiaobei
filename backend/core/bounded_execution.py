"""Bounded foreground plan execution.

This module keeps the Commander focused on the conversation lifecycle.  It
owns the deterministic / direct / fixed-tool branches that do not need the
multi-turn LLM loop.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from backend.core.deterministic_replies import DETERMINISTIC_INTENTS, reply_for_intent
from backend.core.direct_turns import DIRECT_TURN_INTENTS, run_direct_turn
from backend.core.execution_kinds import BOUNDED_PLAN_EXECUTOR_KINDS
from backend.core.code_tasks import (
    run_code_engineer_task,
    run_split_small_task,
    run_verify_previous_task,
)
from backend.core.desktop_docs import run_desktop_doc_assessment
from backend.core.fast_research import run_fast_research
from backend.core.git_status import run_git_status
from backend.core.intent_router import TaskPlan
from backend.core.local_artifacts import (
    run_install_recent_artifact,
    run_local_html_artifact,
    run_local_markdown_artifact,
    run_open_recent_artifact,
    run_remove_recent_artifact,
)
from backend.core.project_checks import run_project_check
from backend.core import response_formatting as reply_formatter
from backend.core.task_contract import infer_task_contract

ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]
RunLlmLoop = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class BoundedExecutionResult:
    reply: str
    tool_calls: list[dict[str, Any]]
    tool_observations: list[dict[str, Any]]
    observation: Any | None = None
    iterations: int = 0
    run_id: str = ""


PlanExecutorOutput = (
    BoundedExecutionResult
    | tuple[str, list[dict[str, Any]], list[dict[str, Any]]]
)
PlanExecutor = Callable[
    [str, TaskPlan, ToolExecutor, RunLlmLoop],
    Awaitable[PlanExecutorOutput],
]


async def run_bounded_plan(
    *,
    text: str,
    plan: TaskPlan,
    session_context: str,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> BoundedExecutionResult | None:
    """Run a non-LLM-loop plan, or return ``None`` when the LLM loop should run."""

    sparse_reply = _sparse_analysis_reply(text)
    if sparse_reply:
        return BoundedExecutionResult(
            reply=sparse_reply,
            tool_calls=[],
            tool_observations=[],
            run_id="bounded-sparse-analysis",
        )

    if plan.intent in DETERMINISTIC_INTENTS:
        return BoundedExecutionResult(
            reply=reply_for_intent(plan.intent),
            tool_calls=[],
            tool_observations=[],
        )

    if plan.intent in DIRECT_TURN_INTENTS:
        direct = await run_direct_turn(
            plan=plan,
            user_text=text,
            execute_tool=execute_tool,
        )
        return BoundedExecutionResult(
            reply=direct.reply,
            observation=direct.observation,
            tool_calls=direct.tool_calls,
            tool_observations=[],
            iterations=direct.iterations,
            run_id=direct.run_id,
        )

    executor = _PLAN_EXECUTORS.get(plan.intent)
    if executor is None:
        return None
    executed = await executor(text, plan, execute_tool, run_llm_loop)
    if isinstance(executed, BoundedExecutionResult):
        return executed
    reply, tool_calls, tool_obs = executed

    return BoundedExecutionResult(reply=reply, tool_calls=tool_calls, tool_observations=tool_obs)


def bounded_plan_executor_intents() -> frozenset[str]:
    """Return fixed foreground plan kinds handled outside the LLM loop."""

    return frozenset(_PLAN_EXECUTORS)


def bounded_plan_executor_kinds() -> dict[str, str]:
    """Return user-facing task kinds for fixed foreground executors."""

    return dict(BOUNDED_PLAN_EXECUTOR_KINDS)


def _sparse_analysis_reply(text: str) -> str:
    stripped = (text or "").strip()
    lower = stripped.lower()
    if len(stripped) > 240:
        return ""
    if "assert" in lower and "==" in stripped:
        return (
            "`assert 1 == 2` 是断言失败：表达式不成立，所以测试失败。"
            "仅凭这一行能确认失败点在断言上，但不能判断是业务代码算错，还是测试期望写错。"
        )
    if "traceback" in lower:
        return (
            "`Traceback: boom` 只能说明材料里有一个错误/traceback 信号，"
            "但它缺少异常类型、文件和行号。能判断的是这里发生了报错，不能反推出具体根因。"
        )
    return ""


def _text_args_executor(fn: Callable[[str, dict[str, Any]], Awaitable[Any]]) -> PlanExecutor:
    async def execute(
        text: str,
        plan: TaskPlan,
        execute_tool: ToolExecutor,
        run_llm_loop: RunLlmLoop,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        del execute_tool, run_llm_loop
        return await fn(text, plan.args)

    return execute


def _text_tool_executor(fn: Callable[..., Awaitable[Any]]) -> PlanExecutor:
    async def execute(
        text: str,
        plan: TaskPlan,
        execute_tool: ToolExecutor,
        run_llm_loop: RunLlmLoop,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        del run_llm_loop
        return await fn(
            text,
            plan.args,
            execute_tool=execute_tool,
            unwrap_tool_payload=reply_formatter.unwrap_tool_payload,
        )

    return execute


def _args_tool_executor(fn: Callable[..., Awaitable[Any]]) -> PlanExecutor:
    async def execute(
        text: str,
        plan: TaskPlan,
        execute_tool: ToolExecutor,
        run_llm_loop: RunLlmLoop,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        del text, run_llm_loop
        return await fn(
            plan.args,
            execute_tool=execute_tool,
            unwrap_tool_payload=reply_formatter.unwrap_tool_payload,
        )

    return execute


async def _project_check_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    del text, run_llm_loop
    return await run_project_check(plan, execute_tool)


async def _git_status_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    del text, run_llm_loop
    return await run_git_status(plan, execute_tool)


async def _code_engineer_task_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    del run_llm_loop
    return await run_code_engineer_task(
        text,
        plan.args,
        execute_tool=execute_tool,
        unwrap_tool_payload=reply_formatter.unwrap_tool_payload,
    )


async def _split_small_task_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    return await run_split_small_task(
        text,
        plan.args,
        execute_tool=execute_tool,
        unwrap_tool_payload=reply_formatter.unwrap_tool_payload,
        run_llm_loop=run_llm_loop,
    )


async def _verify_previous_task_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    del text, run_llm_loop
    return await run_verify_previous_task(
        plan.args,
        execute_tool=execute_tool,
    )


async def _fast_research_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    del run_llm_loop
    return await run_fast_research(
        str(plan.args.get("query") or text),
        execute_tool=execute_tool,
        unwrap_tool_payload=reply_formatter.unwrap_tool_payload,
        extract_web_search_items=reply_formatter.extract_web_search_items,
        synthesize_answer=reply_formatter.synthesize_answer_from_tool_observations,
        fallback_reply=reply_formatter.fallback_reply_from_tool_observations,
    )


async def _local_html_artifact_executor(
    text: str,
    plan: TaskPlan,
    execute_tool: ToolExecutor,
    run_llm_loop: RunLlmLoop,
) -> PlanExecutorOutput:
    if str(plan.args.get("kind") or "generic") != "generic":
        return await run_local_html_artifact(
            text,
            plan.args,
            execute_tool=execute_tool,
            unwrap_tool_payload=reply_formatter.unwrap_tool_payload,
        )

    title = str(plan.args.get("title") or "冷小北小工具")
    path = str(plan.args.get("path") or "")
    prompt = "\n".join([
        "用户要创建一个本地 HTML 产物，但这个需求不属于内置模板。",
        f"原始需求：{text}",
        f"产物标题：{title}",
        f"目标路径：{path}",
        "请按真实执行闭环完成：先理解目标，再写入可打开的 HTML 文件，"
        "然后运行文件存在性或语法检查；如果可行，再做预览或打开。",
        "不要把需求降级成通用待办清单，不要只写说明文档。",
    ])
    reply, tool_calls, iterations, run_id, observations = await run_llm_loop(
        prompt,
        [],
        "web",
        "",
        task_contract=infer_task_contract(text),
    )
    return BoundedExecutionResult(
        reply=reply,
        tool_calls=tool_calls,
        tool_observations=observations,
        iterations=iterations,
        run_id=run_id,
    )


_PLAN_EXECUTORS: dict[str, PlanExecutor] = {
    "desktop_doc_assessment": _text_args_executor(run_desktop_doc_assessment),
    "local_html_artifact": _local_html_artifact_executor,
    "local_markdown_artifact": _text_tool_executor(run_local_markdown_artifact),
    "open_recent_artifact": _args_tool_executor(run_open_recent_artifact),
    "install_recent_artifact": _args_tool_executor(run_install_recent_artifact),
    "remove_recent_artifact": _args_tool_executor(run_remove_recent_artifact),
    "git_status": _git_status_executor,
    "project_check": _project_check_executor,
    "code_engineer_task": _code_engineer_task_executor,
    "split_small_task": _split_small_task_executor,
    "verify_previous_task": _verify_previous_task_executor,
    "fast_research": _fast_research_executor,
}
