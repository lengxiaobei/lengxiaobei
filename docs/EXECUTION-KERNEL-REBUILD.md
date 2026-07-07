# LengXiaobei Execution Kernel

Date: 2026-07-07

This is the current execution-kernel boundary. It replaces the old long rebuild
log; the historical sequence is available in git history.

## Goal

LengXiaobei is a local work assistant, not a chat-only bot.

The core loop is:

```text
user request
-> understand the real objective
-> select a capability
-> execute with local tools / files / browser / commands
-> return a plain user-facing result
-> verify when needed
-> record real failures for repair
```

Anything that does not improve this loop should be removed, hidden, or kept out
of the product path.

## Non-Negotiables

1. Fix the source layer. Do not hide bad planner or executor behavior with UI
   copy.
2. Ordinary replies should not expose internal terms such as task contract,
   trace, tool call, microtask, reflection, or autonomy.
3. Normal chat should be direct. Do not force "理解/计划/证据/原文" scaffolding.
4. Action requests must either do real work or clearly say what blocked them.
5. If a capability is not real, the UI should not imply that it exists.
6. Tests should protect current user-visible behavior, not old implementation
   trivia.
7. New code must pay rent by deleting, replacing, or simplifying something
   larger whenever possible.

## Current Runtime Shape

- `backend/main.py` mounts the FastAPI gateway.
- `backend/gateway/server.py` wires product routes and runtime dependencies.
- `backend/core/commander.py` coordinates the turn.
- `backend/core/intent_router.py` handles deterministic routing before the LLM
  loop.
- `backend/core/bounded_execution.py` runs bounded deterministic executors.
- `backend/core/direct_turns.py` handles direct local document/file/shell/browser
  paths.
- `backend/core/task_contract.py` infers and assesses task obligations.
- `backend/core/task_run.py` stores user-facing task-run structure.
- `backend/core/task_feedback.py` formats progress and compact task replies.
- `backend/core/response_formatting.py` formats fallbacks and sanitized replies.
- `backend/tools/registry.py` registers local tools.
- `backend/skills/loader.py` loads current `SKILL.md` playbooks.

## Frontend Boundary

The product frontend is Chat plus Memory.

Chat should show:

- user and assistant messages,
- useful progress,
- deliverables,
- source/details controls only when they help,
- simple failure feedback buttons.

Chat should not default to:

- raw tool traces,
- internal contracts,
- "processing record" blocks,
- hidden real answers behind "full reply" toggles for normal research answers.

Memory should show user-understandable knowledge and conversation search, not
raw storage mechanics.

## Current Prune Pressure

The project is still too large. Biggest pressure points:

- `backend/tests/test_task_contract.py` is still a mixed contract/regression
  file, though local-artifact and bounded-execution flows now have their own
  test modules.
- `frontend/src/styles.css` is too large and should be consolidated while
  deleting unused styles.
- `backend/core/commander.py` should keep shrinking into source-owned modules.
- `backend/autonomy/task_runner.py` should stay internal-only; do not add demo,
  review, or product UI paths back into it.
- Long docs should stay concise and current.

## Verification Floor

Before claiming a kernel change works:

- run the focused backend tests that cover the changed behavior,
- run `python3 scripts/check_python_syntax.py` for touched Python files,
- run `npm run build --prefix frontend` for touched frontend files,
- when the issue is user-facing reply quality, test through the actual API or
  browser UI.

## Stop Conditions

Do not add a new abstraction, route, panel, prompt rule, or test block if it
only makes the system look more capable. Add it only when it removes a real
failure mode or replaces a larger, worse path.
