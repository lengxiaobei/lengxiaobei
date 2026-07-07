"""LLM-backed patch generator for the v2 autonomy runner.

Plugs into ``TaskRunner.patch_generator``.  The prompt is intentionally
minimal: hand the model the task, the error, and the target file
(plus the test file when the target *is* the test, since the impl
file is usually a one-line import away).  Demand a unified diff back.
Strip any markdown fencing and return it.

Anything we can do to keep the model from emitting prose lives in
``_extract_diff``: most reliability bugs we've seen in practice are not
about reasoning, they're about wrapper noise.
"""

from __future__ import annotations

import logging
import re
from typing import Awaitable, Callable

from .microtask import MicroTask
from .task_runner import PatchContext


logger = logging.getLogger(__name__)


LLMCompleter = Callable[..., Awaitable[str]]


_FENCE_RE = re.compile(r"```(?:diff|patch)?\s*\n(.*?)```", re.DOTALL)
_FIRST_DIFF_RE = re.compile(r"(diff --git .+)", re.DOTALL)


PROMPT = """You are a precise senior engineer fixing one failure at a time.

TASK
- id: {task_id}
- source: {source_type}
- target_file: {target_file}
- target_exists: {target_exists}
- verifiable_by: {verifiable_by}
- acceptance: {acceptance}
- error: {error_message}

TARGET FILE ({target_file})
```
{target_content}
```
{extra_context}{failure_event_context}{history}
INSTRUCTIONS
- Produce a MINIMAL unified diff that makes `{verifiable_by}` pass.
- Satisfy this acceptance rule: {acceptance}
- Output ONLY the diff.  No commentary, no markdown fences, no explanation.
- Start with `diff --git a/<path> b/<path>` or `--- a/<path>` / `+++ b/<path>`.
- The diff must apply cleanly with `git apply` against the worktree.
- If target_exists is false, create the file with a valid new-file diff:
  `diff --git a/<path> b/<path>`, `new file mode 100644`,
  `--- /dev/null`, `+++ b/<path>`, then one `+`-prefixed line for
  every new content line.
- Keep the change small.  One concept per patch.  Do not refactor.
- If a previous attempt is shown above, do NOT repeat the same diff.
  Use the failure output to inform a different fix.
- If you cannot fix it, output nothing.

DIFF:
"""


def make_llm_patch_generator(
    llm_completer: LLMCompleter,
    *,
    extra_file_reader: Callable[[MicroTask, PatchContext], str] | None = None,
):
    """Return a sync ``PatchGenerator`` backed by an async LLM completer.

    ``llm_completer`` is the same callable wired into commander —
    ``async def(prompt: str, system: str = "", history: list | None = None) -> str``.
    ``extra_file_reader`` lets the caller append additional context (e.g.
    the impl file when the target is a test).  Default behaviour reads
    the impl file from a ``from <impl> import`` line.
    """
    extra_file_reader = extra_file_reader or _default_extra_context

    def _generator(task: MicroTask, ctx: PatchContext) -> str:
        prompt = _build_prompt(task, ctx, extra_file_reader(task, ctx))
        try:
            raw = _run_coro(llm_completer(prompt))
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM patch generation failed for %s: %s", task.id, exc)
            return ""
        return _extract_diff(raw or "")

    return _generator


# ── Helpers ─────────────────────────────────────────────────────


def _build_prompt(task: MicroTask, ctx: PatchContext, extra_context: str) -> str:
    return PROMPT.format(
        task_id=task.id,
        source_type=task.source_type,
        target_file=task.target_file,
        target_exists=str(ctx.target_file_exists).lower(),
        verifiable_by=task.verifiable_by,
        acceptance=task.acceptance,
        error_message=(task.error_message or "(no error message)")[:1500],
        target_content=(ctx.target_file_content or "(empty file)")[:8000],
        extra_context=extra_context,
        failure_event_context=_failure_event_context(task),
        history=_format_history(ctx.previous_attempts),
    )


def _failure_event_context(task: MicroTask) -> str:
    if task.source_type != "failure_event":
        return ""
    return (
        "\nREGRESSION REQUIREMENT\n"
        "- This task came from a real user-visible failure event.\n"
        "- Add or update a focused regression test or smoke check whenever the verification target allows it.\n"
        "- Do not only soften wording or hide the failure in UI; fix the failing owner path.\n"
    )


def _format_history(attempts) -> str:
    """Inline the Ralph inner-loop attempts as continuation context."""
    if not attempts:
        return ""
    lines = ["\nPREVIOUS ATTEMPTS (this run, in order — do NOT repeat them)"]
    for a in attempts:
        lines.append(f"--- attempt #{a.iteration} ---")
        if not a.apply_ok:
            lines.append(f"apply: FAILED — {a.apply_error}")
            if a.diff:
                snippet = a.diff if len(a.diff) <= 1200 else a.diff[:1200] + "\n…(truncated)"
                lines.append("diff that failed to apply:")
                lines.append(snippet)
        else:
            lines.append(f"apply: OK · test: {a.test_status}")
            if a.test_output:
                lines.append("test output (tail):")
                tail = a.test_output if len(a.test_output) <= 800 else a.test_output[-800:]
                lines.append(tail)
    lines.append("")
    return "\n".join(lines) + "\n"


def _default_extra_context(task: MicroTask, ctx: PatchContext) -> str:
    """If the target is a test, also pull in any impl file the test imports.

    Looks for ``from <module> import`` and ``import <module>`` lines at
    the top of the test and inlines that file's contents.  Keeps the
    prompt budget reasonable by capping at the first matched module.
    """
    if not ctx.target_file_content:
        return ""
    if "test" not in task.target_file:
        return ""
    impl_module = _first_local_import(ctx.target_file_content)
    if not impl_module:
        return ""
    impl_path = ctx.worktree_root / f"{impl_module}.py"
    if not impl_path.is_file():
        return ""
    try:
        impl_content = impl_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    return (
        f"\nIMPL FILE ({impl_module}.py)\n"
        f"```\n{impl_content[:8000]}\n```\n"
    )


def _first_local_import(content: str) -> str | None:
    for line in content.splitlines()[:30]:
        s = line.strip()
        m = re.match(r"^from\s+([A-Za-z_][A-Za-z0-9_.]*)\s+import", s)
        if m:
            return m.group(1).split(".")[0]
        m = re.match(r"^import\s+([A-Za-z_][A-Za-z0-9_.]*)", s)
        if m:
            return m.group(1).split(".")[0]
    return None


def _extract_diff(raw: str) -> str:
    """Pull a unified diff out of arbitrary model output.

    Tries (in order): a fenced code block tagged ``diff``/``patch``,
    a ``diff --git`` blob, the whole string if it starts with ``---``.
    Returns ``""`` if no diff is recognisable.
    """
    if not raw:
        return ""
    text = raw.strip()

    # 1) Strip markdown fence wrapper.
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()

    # 2) Already starts with a diff header.
    if text.startswith("diff --git ") or text.startswith("--- "):
        return text

    # 3) Pull the first ``diff --git ...`` blob out of mixed prose.
    blob = _FIRST_DIFF_RE.search(text)
    if blob:
        return blob.group(1).strip()

    return ""


def _run_coro(coro: Awaitable[str]) -> str:
    """Drive an awaitable to completion from a sync caller.

    The runner is invoked from FastAPI workers (already in a loop) and
    from the scheduler (no loop).  Use ``asyncio.run`` when no loop is
    active, else schedule on the current loop.
    """
    import asyncio

    try:
        loop = asyncio.get_event_loop()
        is_running = loop.is_running()
    except RuntimeError:
        loop = None
        is_running = False

    if not is_running:
        return asyncio.run(coro)  # type: ignore[arg-type]
    # We're inside a running loop — push to a dedicated thread so we
    # don't deadlock waiting on ourselves.
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, coro).result()
