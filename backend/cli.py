"""CLI entrypoint for the local-first LengXiaobei agent core.

The CLI deliberately calls the same RuntimeContext and Commander used by the
FastAPI gateway.  Web, desktop shells, and terminal usage should be adapters
around the same agent brain rather than separate behavior stacks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.core.runtime_factory import build_runtime
from backend.core.turn_result import public_turn_result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lengxiaobei",
        description="Run one LengXiaobei agent turn from the local CLI.",
    )
    parser.add_argument(
        "message",
        nargs="*",
        help="Message to send. If omitted, stdin is used.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the structured result as JSON.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print backend diagnostic logs to stderr.",
    )
    parser.add_argument(
        "--show-plan",
        action="store_true",
        help="Print plan and tool-call summary after the reply.",
    )
    parser.add_argument(
        "--channel",
        default="cli",
        help="Channel name recorded on the turn. Defaults to cli.",
    )
    parser.add_argument(
        "--session-context",
        default="",
        help="Optional compact context passed directly to Commander.",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Override project root for this run.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Override data directory for this run.",
    )
    return parser


def read_message(args: argparse.Namespace, stdin: TextIO = sys.stdin) -> str:
    if args.message:
        return " ".join(args.message).strip()
    if not stdin.isatty():
        return stdin.read().strip()
    return ""


def configure_cli_logging(*, verbose: bool = False) -> None:
    logging.getLogger().setLevel(logging.INFO if verbose else logging.CRITICAL)


def format_text_result(result: dict[str, Any], *, show_plan: bool = False) -> str:
    public = public_turn_result(result)
    lines = [str(public.get("text") or "").rstrip()]
    if show_plan:
        plan = result.get("plan") if isinstance(result.get("plan"), dict) else {}
        intent = str(plan.get("intent") or "")
        tool = str(plan.get("tool") or "")
        lines.extend([
            "",
            f"plan: {intent or 'unknown'}{f' -> {tool}' if tool else ''}",
            f"actions: {_task_run_action_count(result)}",
            f"iterations: {result.get('iterations', 0)}",
        ])
    return "\n".join(lines).strip() + "\n"


def _task_run_action_count(result: dict[str, Any]) -> int:
    task_run = result.get("task_run")
    if not isinstance(task_run, dict):
        return 0
    actions = task_run.get("actions")
    return len(actions) if isinstance(actions, list) else 0


async def run_once(
    message: str,
    *,
    channel: str = "cli",
    session_context: str = "",
    project_root: Path | None = None,
    data_dir: Path | None = None,
    runtime: Any | None = None,
    include_debug: bool = False,
) -> dict[str, Any]:
    rt = runtime or build_runtime(
        project_root=project_root,
        data_dir=data_dir,
        logger_name="backend.cli",
    )
    try:
        if hasattr(rt, "touch_activity"):
            rt.touch_activity(source=channel)
        return await rt.commander.handle_message(
            message,
            channel=channel,
            session_context=session_context,
            include_debug=include_debug,
        )
    finally:
        if runtime is None:
            await close_runtime(rt)


async def close_runtime(runtime: Any) -> None:
    scheduler = getattr(runtime, "scheduler", None)
    if scheduler is not None and hasattr(scheduler, "stop"):
        scheduler.stop()
    llm_router = getattr(runtime, "llm_router", None)
    if llm_router is not None and hasattr(llm_router, "close"):
        await llm_router.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    message = read_message(args)
    if not message:
        parser.error("message required via arguments or stdin")
    configure_cli_logging(verbose=args.verbose)

    result = asyncio.run(
        run_once(
            message,
            channel=args.channel,
            session_context=args.session_context,
            project_root=args.project_root,
            data_dir=args.data_dir,
            include_debug=args.show_plan,
        )
    )
    if args.json:
        print(json.dumps(public_turn_result(result), ensure_ascii=False, indent=2))
    else:
        print(format_text_result(result, show_plan=args.show_plan), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
