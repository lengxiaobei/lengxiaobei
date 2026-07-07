# LengXiaobei Prune Audit

Date: 2026-07-07

This document is the current pruning boundary for LengXiaobei. It replaces the
old running audit log; detailed historical notes should stay in git history, not
in the product tree.

## 2026-07-07 Core-Only Pass

- Moved Commander runtime tool registration from `backend/autonomy/tools.py` to
  `backend/core/runtime_tools.py`; normal chat/tool setup no longer imports a
  misleading autonomy module.
- Default runtime no longer wires the MicroTask runner. It is only constructed
  for internal runtime mode or explicit `AUTONOMY_V2_AUTO_TICK=1`.
- Removed internal/debug HTTP surfaces from the product gateway:
  `/api/autonomy/v2`, `/api/skills`, `/api/trace`, `/api/crons`,
  `/api/system/tools/*`, and `/api/system/scheduler`.
- Removed user cron startup wiring and the dead `make sync` target.
- Deleted the stale RSI/autonomy API doc and replaced the root README with the
  current core boundary.
- Kept `backend/skills/*`, FailureEvent recording, and MicroTask library tests
  because they still protect current prompt matching, user failure feedback, or
  internal repair primitives.
- Removed the duplicate global `tool_traces` SQLite path. Tool execution
  evidence now belongs to run-scoped `agent_runs` / `agent_steps` /
  `tool_calls`; `Dispatcher` keeps only a small in-process recent trace list for
  immediate diagnostics.
- Removed the old `TaskRunner` manual/demo/review template layer. The remaining
  runner is limited to internal MicroTask discovery, patch attempts,
  verification, failure-outcome evidence, and stale-state cleanup; local
  artifact creation belongs to the product execution path instead.
- Split run-scoped trace schema and CRUD into `backend/storage/trace_store.py`.
  `SQLiteBackend.trace_*` remains as a compatibility facade, but trace tables
  no longer live inside the memory/session giant implementation.

## Current Size

Measured from tracked source files, excluding dependencies, virtualenvs,
`node_modules`, and build output:

- Total tracked source/docs: about 46.5k lines.
- `backend`: about 36.8k lines.
- `backend/tests`: about 12.8k lines.
- Production backend code: about 25k lines.
- `frontend/src`: about 9.1k lines.
- `docs`: about 236 lines after deleting stale RSI docs and keeping only
  current boundary docs.

Largest current files:

- `frontend/src/styles.css`: about 2.6k lines.
- `backend/tests/test_task_contract.py`: about 2.2k lines.
- `backend/memory/sqlite_backend.py`: about 1.6k lines.
- `backend/autonomy/task_runner.py`: about 1.6k lines.
- `backend/core/commander.py`: about 1.3k lines.
- `frontend/src/pages/ChatPage.tsx`: about 1.1k lines.
- `backend/core/local_artifacts.py`: about 1.0k lines.
- `frontend/src/stores/chatStore.ts`: about 1.0k lines.

## Product Boundary

Keep code that directly supports the local work loop:

1. Receive a natural-language request.
2. Identify the real objective.
3. Choose a local capability.
4. Use tools, files, browser, or commands.
5. Return a user-readable result.
6. Verify when verification matters.
7. Record real failures as repair signals.

Delete or isolate code that only exists as:

- historical autonomy experiments,
- debug-only API surfaces,
- stale migration notes,
- duplicate skill systems,
- status panels without real data,
- tests for deleted routes,
- generated artifacts accidentally committed as source.

## Current High-Value Prune Targets

1. `backend/tests/test_task_contract.py`

   This is the biggest test smell. It mixes routing, task assessment, fast
   research, browser action, local artifacts, recent-artifact operations,
   project checks, and code-engineer tests. It should be split by ownership and
   stale examples should be deleted, not expanded.

2. `frontend/src/styles.css`

   This is the largest frontend file. Split only when deleting or consolidating
   styles; avoid moving lines around without reducing total CSS.

3. `backend/core/commander.py`

   Commander should coordinate. Intent routing, bounded execution, direct-turn
   execution, task feedback, prompt construction, response formatting, and loop
   guardrails should stay in their extracted modules.

4. `backend/autonomy/task_runner.py`

   Keep only the queue behavior that produces verifiable code or artifacts.
   Remove demo templates and internal review flows that are not reachable from
   the product loop.

5. `docs/`

   Docs should describe current boundaries. Long audit diaries belong in git
   history.

## Keep

- FastAPI gateway and product routes.
- Chat and Memory frontend surfaces.
- Skill loader for current `SKILL.md` playbooks.
- FailureEvent journal and feedback capture.
- SQLite memory/session storage used by current product paths.
- Tests that protect a real user-visible behavior or a current execution
  contract.

## Remove When Found

- Legacy skill export/import routes.
- Deleted autonomy route tests.
- Old channel/evolution/MCP/clarify wrappers.
- Duplicate local-document or local-artifact planners.
- Unused "demo" artifact templates.
- Tests that only pin implementation history.
- Docs that repeat commit history instead of current architecture.

## Rule For Future Changes

Every reply-quality fix must answer two questions before merging:

1. Does this remove or simplify a source of bad replies?
2. Does it avoid increasing total project size, or does the added size replace
   something larger?

If the answer is no, do not add it.
