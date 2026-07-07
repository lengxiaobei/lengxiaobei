# LengXiaobei Prune Audit

Date: 2026-07-07

Purpose: stop treating the current 60k+ line worktree as if every line is
product value.  This document defines what belongs to the stable local
execution agent, what is only internal/debug scaffolding, and what should be
deleted or isolated before more features are added.

This started as a boundary document.  It now also records pruning that has
already been executed and verified, so future work does not re-open removed
surfaces by accident.

## 1. Current Size Snapshot

Measured from the current worktree, excluding dependency/runtime/build output:

- Effective repository size across `backend`, `frontend/src`, `scripts`, and
  `docs`: about 46,873 lines.
- Backend Python files: about 38,398 lines.
- Current tracked delta after the latest backend cleanup checkpoint is empty.

High-concentration files and areas:

- `backend/core/commander.py`: 1,330 lines after extracting local doc
  shortcuts, static intent patterns, direct-turn execution, project checks,
  bounded fast research/news aggregation, local artifact execution, local
  artifact planning, deterministic local action planning, desktop document
  assessment, direct-turn local document/file/shell/browser result formatting,
  prompt construction, fallback/summarize response formatting, code
  task/failure recovery planning, code task/failure recovery execution, and
  LLM-loop guardrail predicates/tool-tag stripping, plus failure reflection,
  self-activity reporting, tool-call parsing/repair, task progress/evidence
  feedback, deterministic intent routing, and bounded execution dispatch.
- `backend/core/intent_router.py`: 284 lines. It owns deterministic
  `text + session_context -> TaskPlan` routing before the LLM loop, including
  static intents, local-doc lookup, direct shell, browser action, fast research,
  project checks, local files, desktop docs, recent artifacts, local artifacts,
  code-engineer tasks, recovery tasks, verification tasks, and general
  tool-backed task fallback.
- `backend/core/task_feedback.py`: about 336 lines. It owns task assessment-contract
  adjustment, user-facing progress events, task detail labels, compact
  broad-task summaries, and evidence bullet formatting.
- `backend/core/tool_calling.py`: 72 lines. It owns parsing model-emitted
  tool calls, malformed tool-argument fallback, and tool-name alias/fuzzy
  repair.
- `backend/core/failure_reflection.py`: small helper for repeated failure
  checks and post-interaction failure records.
- `backend/core/loop_guardrails.py`: 144 lines. It owns pure LLM-loop
  guardrail helpers: tool-tag stripping, "announced action but no tool"
  detection, deferred-tool-offer detection, fallback text-only gating,
  action-verb detection, blind-batch detection, and legacy guardrail config
  mapping.
- `backend/core/response_formatting.py`: about 310 lines.  It owns LLM failure
  replies, tool-observation fallback summaries, web-search synthesis, tool
  payload unwrapping, generic tool-result summaries, capability summaries, and
  assistant reply sanitizing.
- `backend/core/prompting.py`: about 330 lines.  It owns plan-first prompts,
  model-facing tool docs, phase guidance, stable/volatile agent prompts, recall
  text, legacy system prompt, and unsafe-recall filtering.
- `backend/core/direct_turns.py`: 241 lines.  It owns deterministic direct
  execution for local document/file reads, direct shell commands, browser
  actions, and user-facing local document/file/shell/browser result
  formatting.
- `backend/core/local_artifacts.py`: 1,042 lines.  It is large but focused:
  local artifact creation, verification, preview, open/install/remove, desktop
  launcher generation, and built-in single-file tool templates now live here
  instead of inside Commander.
- `backend/core/local_artifact_planning.py`: 426 lines.  It owns local
  HTML/Markdown artifact planning, recent-artifact open/install/remove/revision
  intent extraction, title inference, and recent-artifact context parsing.
- `backend/core/local_action_planning.py`: 166 lines.  It owns deterministic
  browser, shell, project check, and fast-research request extraction.
- `backend/core/desktop_docs.py`: 370 lines.  It owns explicit local-file read
  routing and Desktop document scanning/scoring, keeping that "look at my
  desktop docs" path out of Commander.
- `backend/core/code_tasks.py`: 204 lines.  It owns code-engineer execution,
  split-small recovery execution, verification reruns, and code-task result
  summaries.
- `backend/core/code_task_planning.py`: 320 lines.  It owns code-task and
  failure-recovery planning extraction and target-file hints.
- `backend/core/text_parsing.py`: 25 lines.  It owns shared labeled-line
  parsing helpers so domain planning modules do not depend on each other.
- `frontend/src/components/Chat/MessageList.tsx`: 580 lines after extracting
  `TaskBrief`, `EvidenceChips`, `TaskDeliveryCard`, `TaskResultCards`,
  `TaskOutcomePanel`, `TaskEvidencePanel`, `MessageMetaBadges`,
  `InternalExecutionDetails`, and `taskResultUtils`.
- `frontend/src/pages/MemoryPage.tsx`: 815 lines after adding personal memory
  editing and conversation search. It is useful product surface, but now needs
  extraction rather than more inline growth.
- `frontend/src/styles.css`: 2,566 lines.
- Removed unmounted frontend pages:
  `AutonomyPage`, `MicroTasksPage`, `SkillsPage`, `TracePage`: about 3,376
  lines before deletion.
- Internal/debug API routes are gated behind explicit internal APIs. The old
  channels/evolution/MCP/clarify wrappers and legacy autonomy HTTP surface
  remain deleted.
- `backend/agents`, `backend/gateway/channels`, `backend/memory/sync`,
  `backend/memory/graph_store.py`, and `scripts/sync_all_services.py` have
  been removed from the default kernel.

Conclusion: the repository does not have 60k lines of proven product capability.
It has a small product path surrounded by tests, docs, internal surfaces,
the v2 MicroTask system, remaining skill/debug tooling, and WIP that must be
kept behind explicit boundaries.

Static-intent snapshot: `backend/core` currently has about 196 static/keyword
routing or intent-branch matches (`marker in`, `TaskPlan(...)`,
`plan.intent ==`, static-intent checks, local-doc shortcuts). Treat that as
patch pressure, not intelligence. New static branches should be rejected unless
they enter a complete executor with evidence and verification.

## 2. Product Core To Keep

These are part of the target "local execution desktop agent" and should not be
deleted during pruning.

### Frontend

- `frontend/src/App.tsx`
- `frontend/src/pages/ChatPage.tsx`
- `frontend/src/pages/MemoryPage.tsx`
- `frontend/src/components/Chat/*` that supports:
  - message input
  - streaming progress
  - task result cards
  - local artifact open/preview actions
- `frontend/src/components/Layout/Sidebar.tsx`
- `frontend/src/stores/chatStore.ts`
- `frontend/src/stores/memoryStore.ts`
- `frontend/src/stores/systemStore.ts`

Keep condition: the user can send a task, watch progress, get a usable result,
open/preview the artifact, and search/read memory without seeing internal
debug language.

### Backend

- `backend/gateway/server.py`
- `backend/api/routes/conversations.py`
- `backend/api/routes/sessions.py`
- `backend/api/routes/memory.py`
- `backend/api/routes/local_actions.py`
- `backend/api/routes/llm_router.py`
- `backend/api/routes/system.py`, but only product status fields by default.
- `backend/core/commander.py`, temporarily, until split into executors.
- `backend/core/task_contract.py`
- `backend/core/task_run.py`
- `backend/core/dispatcher.py`
- `backend/core/session.py`
- `backend/tools/registry.py`
- `backend/tools/builtin/*`
- `backend/memory/*` needed for durable conversation and memory search.
- `backend/core/llm/router.py` and provider adapters currently in use.

Keep condition: these files directly support the main loop:

```text
user request
-> task contract
-> tool-backed execution
-> TaskRun
-> user-facing result card
-> memory/session persistence
```

## 3. Formal Tests To Keep

Regression tests are not product code, but they are not trash.  They are the
guardrail preventing the same failure from returning.

Keep tests that protect:

- task contracts and evidence-based completion
- TaskRun serialization and frontend-safe shape
- local artifact create/open/verify flow
- session persistence and history restoration
- model/provider routing and usable status
- tool guardrails and no-progress loop prevention
- memory API and memory list/search behavior
- conversation streaming behavior

Deletion rule:

- Do not delete a formal regression test just because it was "used once".
- Delete only temporary scratch files, one-off scripts, generated output, or
  tests for code that has been removed.
- If a feature is removed, remove its tests in the same patch and explain which
  product path replaced it or why it is no longer part of the target system.

## 4. Hide Or Gate By Default

These areas may still be useful for developers, but they are not stable
front-stage product capability.  They should be moved behind an explicit
internal/debug flag or removed from the default app bundle.

### Frontend Pages

| Area | Current Status | Action |
| --- | --- | --- |
| `AutonomyPage.tsx` | Deleted; it was not mounted in `App.tsx`. | Do not re-add unless autonomy has a proven user-facing loop. |
| `MicroTasksPage.tsx` | Deleted; it exposed autonomy-v2 internals. | Keep MicroTask controls internal only. |
| `SkillsPage.tsx` | Deleted; it was a developer/debug surface. | Do not expose skill management to ordinary users. |
| `TracePage.tsx` | Deleted; raw trace/debug surface. | Ordinary UI uses TaskRun/evidence cards instead. |

Immediate safe action:

- Done: deleted the four unmounted pages and `frontend/src/stores/autonomyStore.ts`.
- Done: removed the MicroTask kanban CSS that only supported the deleted page.
- Done: removed the chat inline review/MicroTask card path; local artifact
  requests now stay on the direct local artifact route.
- Done: removed the empty `frontend/src/components/Agents` directory.
- Done: converted Memory page visible labels away from internal/debug language:
  memory kinds use friendly Chinese labels, import status is summarized instead
  of raw JSON, conversation search hides raw ids/ranks, match scores are shown
  as coarse relevance labels, and the personal-memory panel no longer exposes
  prompt-injection previews.

### Backend Routes

| Route | Current Status | Action |
| --- | --- | --- |
| `/api/autonomy/v2` | MicroTask runner control plane. | Gate until FailureEvent-driven tasks are proven. |
| `/api/skills` | Developer skill editor. | Gate from normal product build. |
| `/api/trace` | Debug trace API. | Gate; TaskRun replaces it for ordinary UI. |
| `/api/crons` | User cron surface; not part of core local execution loop yet. | Gate until there is a user-facing cron loop. |
| removed wrappers | `/api/channels`, `/api/evolution`, `/api/mcp`, `/api/clarify`, and legacy `/api/autonomy` were deleted. | Keep deleted unless reintroduced through a complete task loop. |

Immediate safe action:

- Done: add one gateway-level internal router flag instead of scattering
  route-level conditionals.
- Done: split `/api/system` into product status and internal debug routers.
  Default app exposes only `/api/system/status`; tool execution, scheduler,
  and reflect endpoints require internal APIs. Legacy burn endpoints were
  deleted with the old autonomy loop.
- Default product API should be:
  - conversations
  - conversations/stream
  - sessions
  - memory
  - local-actions
  - llm-router
  - system status

## 5. Candidate Deletion List

Delete only after import checks and tests prove they are no longer required.

### Strong Delete Candidates

These already appear deleted or legacy in the current dirty tree and should
stay out unless a current product path proves otherwise:

- `backend/core/llm/base.py`
- `backend/core/llm/claude_adapter.py`
- `backend/memory/sync/connectors/*`
- `backend/memory/sync/*`
- `backend/memory/graph_store.py`
- `backend/agents/*`
- `backend/gateway/channels/*`
- `backend/models/*`
- `frontend/src/api/types.ts`
- `frontend/src/components/Chat/ThinkingPanel.tsx`
- `frontend/src/stores/skillStore.ts`
- `scripts/record_development.py`
- `backend/tests/test_skill_gen.py`

Rationale: they are deleted in the current worktree or replaced by newer
boundaries.  Before finalizing, run:

```bash
rg -n "module_or_symbol_name" backend frontend/src scripts docs
```

### Done

- Generated/root clutter removed from the project tree:
  - `__pycache__`
  - `.pytest_cache`
  - `.ruff_cache`
  - `.mypy_cache`
  - `.playwright-cli`
  - `.autonomy`
  - `output`
  - empty `tmp`
  - accidental top-level `MEMORY.md`
  - accidental top-level `PARITY_ROADMAP.md`
  - stray `backend/data`
  - obsolete `data/legacy-skills`
- One-off migration/cleanup scripts removed after reference checks:
  - `scripts/cleanup_autonomy_poison.py`
  - `scripts/mark_skills_legacy.py`
  - `scripts/drop_legacy_skills.py`
- Stale implementation plan removed after reference checks:
  - `docs/merge-plan.md`
  - `docs/ARCHITECTURE-2026-06-05.md`
  - `docs/NEXT-PLAN.md`
  - `docs/PIVOT-2026-06-04.md`
  - `docs/SKILL-REBOOT.md`
  - `docs/HERMES-NOTES/skills.md`
- `frontend/src/pages/AutonomyPage.tsx`
- `frontend/src/pages/MicroTasksPage.tsx`
- `frontend/src/pages/SkillsPage.tsx`
- `frontend/src/pages/TracePage.tsx`
- `frontend/src/stores/autonomyStore.ts`
- MicroTask kanban styles in `frontend/src/styles.css`
- Chat inline review/MicroTask UI in `frontend/src/components/Chat/MessageList.tsx`
- Empty `frontend/src/components/Agents`
- Empty runtime directories:
  `data/agent_tasks`, `frontend/data/autonomy`, and `frontend/data/skills`
- Generated frontend build output `frontend/dist`
- Source `__pycache__` directories under `backend` and `scripts`
- Test-created `data/skills/.backups/e2e_*` skill backups; the active
  `SkillLibrary` skips `.backups`, and these were created by API integration
  probes rather than hand-authored skills.
- Chat message rendering now prefers public `TaskRun` cards when present:
  normal replies no longer show plan badges, tool counts, raw tool payloads, or
  evidence debug panels once the backend provides a product-facing task result.
- `frontend/src/components/Chat/ToolCallCard.tsx`; the raw JSON tool payload
  card had no remaining caller after TaskRun-first rendering.
- The `Commander -> task_runner` attachment in `backend/core/runtime_factory.py`
  has been replaced by a runtime-owned internal MicroTask queue. Normal chat
  cannot call it as a tool, but FailureEvents can be promoted into pending
  repair tasks without exposing autonomy pages.
- Duplicate legacy SKILL.md loader `backend/tools/skills_loader.py`
- Unregistered legacy `skill_list()` in `backend/autonomy/tools.py`
- Legacy SQLite/YAML skill export endpoints under `/api/skills/legacy*`
- Legacy sqlite helpers `list_legacy_skills()` / `get_legacy_skill()`
- Unused `backend/skills` read-only telemetry helpers:
  `read_audit`, `bump_view`, `get_record`, `all_records`, `forget`
- Internal tool leakage from the normal Commander runtime prompt:
  `reflect`, `skill_manage`, `skill_list`, `skill_view`, `skill_backups`,
  `skill_reload`, `memory_reindex`, and `goals`
- Commander legacy dynamic skill path:
  - post-chat LLM reflection that proposed skills
  - repeated-failure auto skill creation
  - `_register_skill_as_tool`
  - legacy skill auto-demotion from the chat loop
- `backend/evolution/brain_hooks.py` and its runtime/Commander wiring
- `backend/evolution/skill_gen.py`
- `backend/evolution/skill_store.py`
- `backend/evolution/evaluator.py`
- `backend/autonomy/agent_loop.py`; Commander owns the only conversation loop.
- Front-facing `self_evolve` / `autonomy_tick` deterministic intents and replies.
- Legacy SQLite `skills` table creation/migration/CRUD methods in
  `backend/memory/sqlite_backend.py`. Existing user databases are not dropped;
  new runtime code simply no longer manages the old table.
- Autonomy v2 desktop-doc fallback that turned vague notes into
  `docs/NEXT-PLAN.md` report-writing MicroTasks. Vague notes now produce no
  MicroTask until they name a target file and verifier.

Rationale: they had no mounted route in the product app and exposed internal
concepts rather than usable local-agent outcomes.  The deleted skill loader was
especially harmful because runtime startup still initialized it even though the
real path is `backend/skills/SkillLibrary`.

The root cleanup is intentionally conservative: `.claude`, `.env`, `.venv`,
`node_modules`, and `data` are ignored local/runtime state, not project source.
They should not be committed, but they should not be deleted as part of a code
prune unless the user asks for a local-state reset.

### Skill System File-Level Verdict

| File | Verdict | Reason |
| --- | --- | --- |
| `backend/skills/loader.py` | Keep, then later slim by API contract. | Current SKILL.md library used by Commander, ToolRegistry, `/api/skills`, and tests. |
| `backend/skills/atomic.py` | Keep. | Shared atomic write/append helper for skill writes and audit log. |
| `backend/skills/audit.py` | Keep write path only. | Mutating skill ops append audit lines; unused reader was deleted. |
| `backend/skills/usage.py` | Keep `bump_use` only. | Commander and `skill_view` record real playbook use; unused view/read/delete helpers were deleted. |
| `backend/tools/skills_loader.py` | Deleted. | Duplicate old loader; no product caller after removing runtime/context wiring. |
| `backend/autonomy/tools.py::skill_list` | Deleted. | Not registered by `register_all()` and only called the deleted legacy loader. |
| `/api/skills/legacy*` | Deleted. | Old SQLite/YAML export surface; current product has one SKILL.md path. |
| `backend/evolution/reflector.py` | Deleted. | Internal reflection recording was another half-finished debug surface; trace reflections remain in SQLite. |
| `backend/evolution/skill_store.py` | Deleted. | Runtime no longer constructs or injects the old YAML/SQLite skill bridge. |
| `backend/evolution/skill_gen.py` | Deleted. | No caller remains after removing dynamic skill generation. |
| `backend/evolution/evaluator.py` | Deleted. | Only served removed legacy skill success-rate stats. |
| Commander runtime tool prompt | Slimmed. | Normal chat no longer sees registry-only internal/debug tools. |

### Probable Delete Or Move Candidates

- remaining internal/debug paths that do not feed a visible product task loop

Rationale: they are not default product paths.  If kept, they must move to an
internal/debug boundary.

Already deleted in this cleanup pass:

- `backend/api/routes/channels.py`
- `backend/api/routes/clarify.py`
- `backend/api/routes/evolution.py`
- `backend/api/routes/mcp.py`
- `backend/api/routes/autonomy.py`
- `backend/autonomy/loop.py`
- `backend/autonomy/audit.py`
- `backend/autonomy/goals.py`
- `backend/autonomy/learner.py`
- `backend/autonomy/executor.py`
- `backend/evolution/pending_review.py`

## 6. Refactor Instead Of Delete

These are too large, but currently still carry real behavior.  Do not delete
them in one shot.

### `backend/core/commander.py`

Problem:

- 1,330 lines after the first routing/execution-boundary, planning-parser,
  direct-turn formatting, prompt-construction, and response-formatting
  extractions.
- Still mixes the main LLM loop and compatibility wrappers.
- No longer owns known local-document shortcut rules, deterministic static
  intent pattern functions, direct-turn execution branches, project-check
  command selection/formatting, bounded fast research, local action planning
  parsers, local artifact execution/templates, local artifact planning parsers,
  direct-turn local document/file/shell/browser result formatting, desktop
  document assessment, prompt construction, fallback/summarize response
  formatting, code task/failure recovery planning parsers, or code
  task/failure recovery execution inline, or LLM-loop guardrail predicates and
  tool-tag stripping, autonomy feedback/reflection/status reporting, or
  tool-call parsing and repair, task progress/evidence feedback, or
  deterministic intent routing.

Refactor target:

```text
backend/core/commander.py              thin orchestration only
backend/core/executors/local_artifact.py
backend/core/executors/research.py
backend/core/executors/code_task.py
backend/core/executors/browser_task.py
backend/core/executors/project_check.py
backend/core/failure_event.py or backend/autonomy/failure_event.py
```

First extraction candidates:

- local HTML/Markdown artifact executor
- fast research executor
- code engineer executor

Completed extractions:

- `backend/core/local_doc_shortcuts.py`
- `backend/core/static_intents.py`
- `backend/core/direct_turns.py`
- `backend/core/project_checks.py`
- `backend/core/loop_guardrails.py`
- `backend/core/failure_reflection.py`
- `backend/core/tool_calling.py`
- `backend/core/task_feedback.py`
- `backend/core/intent_router.py`
- `backend/core/bounded_execution.py`

Static-intent consolidation target:

- Keep deterministic routing only for explicit local file/doc read, direct
  shell, browser action, project check, recent artifact lifecycle, and narrow
  system control.
- Move broad requests such as "optimize this", "make me a tool", "research
  this", and user complaints into `TaskSpec` + Planner + Executor.
- Collapse duplicate capability inference between `intent_router.py` and
  `task_contract.py`; one task should have one authoritative spec.
- Keep `bounded_execution.py` on the executor registry introduced in the
  current cleanup. It is still keyed by legacy `plan.intent`; migrate that key
  to task kind after `TaskSpec` becomes the single capability source.
- Keep built-in artifact templates (`snake`, `pomodoro`, `todo`, `calculator`,
  `notes`) as implementation choices only; do not let them define product
  capability boundaries.

### Parallel Audit Findings

Three read-only subagents were used to avoid single-threaded blind spots.

- Commander audit: `intent_router.py` has now been extracted for deterministic
  `text + session_context -> TaskPlan` routing.  Do not move
  `_run_llm_loop_inner()` as one large block yet.
- Dirty/runtime audit: direct cleanup candidates are generated caches/logs and
  E2E skill backups under ignored runtime paths.  Do not delete databases,
  active worktrees, `backend/skills/*`, or formal regression tests simply to
  reduce the line count.
- Frontend audit: product navigation is only Chat and Memory. Memory page
  user-facing labels now avoid curator/profile/channel jargon; remaining raw
  retrieval fields stay inside typed state and are not rendered directly.
  Chat still needs a safer fallback label layer for unknown backend terms.

### `frontend/src/components/Chat/MessageList.tsx`

Problem:

- 545 lines after the first presentation-boundary extractions.
- Still owns the message shell, copy/regenerate/failure feedback controls,
  user edit textarea, text collapse behavior, and component composition.

Refactor target:

```text
MessageList.tsx                       list and message shell only
TaskRunCard.tsx                       product-facing result card
ArtifactActions.tsx                   open/preview/install/remove
EvidencePanel.tsx                     developer/expanded detail only
ReviewTaskCard.tsx                    internal-only or removed
```

Completed extractions:

- `TaskBrief.tsx`
- `EvidenceChips.tsx`
- `TaskDeliveryCard.tsx`
- `TaskResultCards.tsx`
- `TaskOutcomePanel.tsx`
- `TaskEvidencePanel.tsx`
- `MessageMetaBadges.tsx`
- `InternalExecutionDetails.tsx`
- `taskResultUtils.ts`

### `frontend/src/styles.css`

Problem:

- 2,606 lines global CSS.
- Product UI and internal/debug card styles are mixed.

Refactor target:

- Keep base app styles.
- Move chat/task card styles beside components.
- Delete styles for removed internal pages.

## 7. Pruning Order

Do not prune randomly.  Use this order.

### Phase P1: Lock Product Surface

- Done: ordinary frontend navigation exposes only Chat and Memory.
- Done: internal API routers are gated behind `ENABLE_INTERNAL_APIS=1`.
- Done: default API index hides autonomy/skills/trace/crons routes.
- Done: removed unused internal HTTP wrappers for channels, evolution, MCP,
  clarify, and legacy autonomy. The underlying MCP manager/channel classes can
  still be productized later, but the half-finished HTTP control surfaces are
  gone.
- Done: Commander runtime tools now use an explicit allowlist. Product chat can
  use local files, shell, browser, web, memory, code search, todo, and
  local artifact actions; internal skill/autonomy/reflection tools are not in the
  normal prompt.
- Done: removed the `clarify` tool because it no longer had a visible UI answer
  loop after the `/api/clarify` route was removed.
- Done: commander no longer receives the MicroTask runner, so normal chat
  planning cannot silently route product requests into the internal task runner.
- Done: `self_evolve` and `autonomy_tick` are no longer front-facing
  deterministic chat intents. Users cannot accidentally start the old autonomy
  loop from ordinary chat wording.
- Done: removed the legacy `AutonomyEngine`, `/api/autonomy`, and
  `/api/system/burn*` control surfaces. v2 `MicroTask` is now the only autonomy
  execution boundary.
- Done: legacy `BrainHooks` is removed from runtime/Commander wiring and the
  implementation file is deleted. The old micro-reflection/recovery/dynamic
  skill-injection path no longer has an opt-in flag.
- Done: legacy scheduled `reflection`, `daily-review`, and `weekly-cleanup`
  jobs were deleted.
- Done: `Reflector.reflect()` and `/api/system/reflect` were deleted. Trace
  reflections remain as concrete run records in SQLite.
- Done: runtime no longer constructs `SkillStore`; `RuntimeContext`,
  `ToolRegistry`, and tests no longer accept or pass `skill_store`.
- Done: the `/api/evolution` HTTP wrapper and remaining reflector are gone;
  there is no `backend/evolution` runtime package left.
- Done: local-doc shortcuts now point to current docs
  (`EXECUTION-KERNEL-REBUILD.md`, `PRUNE-AUDIT.md`) instead of stale June plans.

Expected complexity reduction:

- Reduces visible product surface without deleting risky backend code.
- Makes half-finished features impossible to mistake for shipped capability.
- Prevents the model from promising internal maintenance actions as if they were
  user-facing product features.

### Phase P1.5: Lock Project Layout

- Done: `scripts/check_project_layout.py` now validates the current product
  boundary instead of an unrelated OpenClaw skeleton.
- Done: generated caches/output and accidental top-level reports are forbidden
  by the layout gate.
- Done: the current accepted top-level shape is limited to app source,
  documentation, config, packaging, tests, and explicit local runtime state
  (`.env`, `.venv`, `node_modules`, `.claude`, `data`).

Expected complexity reduction:

- Stops the root directory from becoming a dumping ground for audit reports,
  snapshots, temporary browser output, and one-off notes.
- Makes "delete scratch output after testing" a repeatable check instead of a
  personal habit.

### Phase P2: Remove Or Move Unmounted Frontend Pages

- Done: delete `AutonomyPage`, `MicroTasksPage`, `SkillsPage`, `TracePage`.
- Done: remove styles that only supported those pages.
- Keep formal tests only if backend API remains internal.

Expected complexity reduction:

- Removes 3,376 lines from the frontend product bundle area.
- Reduces UI confusion immediately.

### Phase P3: Gate Or Remove Internal Backend Routes

- Done: default gateway mounts only product APIs.
- Done: internal routers require `ENABLE_INTERNAL_APIS=1`.
- Done: legacy self-reflection/review jobs were deleted.
- Done: `/api/system/tools/{name}` and scheduler/debug endpoints are
  internal-only; `/api/system/reflect` and `/api/system/burn*` were deleted
  with the legacy reflection/autonomy loops.

Expected complexity reduction:

- Normal app no longer advertises autonomy/skills/trace/crons as user product.
- Keeps rollback cheap because code can still exist behind the flag.
- Prevents background reflection/review loops from writing self-referential
  memory or deleting old conversation memories during normal product use.

### Phase P4: Split Commander

- Done: extract local artifact executor.
- Done: extract bounded research executor.
- Done: extract project-check executor.
- Done: extract desktop document assessment and explicit local-file read
  routing.
- Done: extract code task / failure recovery execution.
- Done: extract code task / failure recovery planning parsers.
- Done: extract local artifact planning parsers.
- Done: extract browser/shell/project-check/fast-research planning parsers.
- Done: extract direct-turn shell/browser result formatting.
- Done: extract direct-turn local document/file result formatting.
- Done: extract prompt construction.
- Done: extract fallback/summarize response-formatting helpers.
- Done: extract LLM-loop guardrail helpers and tool-tag stripping.
- Done: extract autonomy feedback, post-interaction reflection, stuck
  exploration formatting, and self-activity status reporting.
- Done: extract tool-call parsing, malformed args fallback, and tool-name
  alias/fuzzy repair.
- Done: extract task progress events, broad-task compact summaries, and
  evidence bullet formatting.
- Done: extract deterministic intent routing.
- Done: extract bounded foreground execution dispatch into
  `backend/core/bounded_execution.py` and make it call the concrete executor
  modules directly instead of bouncing through Commander private adapter
  methods.
- Done: replaced the long bounded-execution `if/elif plan.intent` chain with a
  fixed executor registry and a regression test that keeps `chat` /
  `general_task` out of bounded execution.
- Done: removed legacy `backend/autonomy/tools.py::register_all`, the
  `memory_recall` Commander tool, and the old `code_quality` Commander tool.
  Memory recall now uses `memory_search`; project verification uses the
  bounded `project_check` loop instead of a second autonomy quality module.
- Done: removed the non-executing `terminal_interaction` plan kind. Follow-up
  questions about terminal interaction now stay in the normal model chat path
  instead of creating a plan that had no dedicated execution loop.
- Done: removed the legacy `should_keep_chat_plan_for_tool_loop` exception.
  Memory search and system-status requests are now `TaskContract`
  foreground tasks with preferred tools instead of plain-chat special cases.
- Done: frontend stream/request connection failures no longer render raw
  `连接失败：...` strings; they show a recoverable user-facing blocker and
  next action.
- Done: foreground chat/code-improvement planning now caps target files by
  surface family, following the Claude Code-style discipline of narrow
  context plus runnable verification instead of broad cross-stack prompts.
- Done: removed the unused CodeEngineer `_fallback_plan`; no concrete
  edit/write plan now fails loudly instead of producing read/run busywork.
- Done: removed the legacy `backend/core/llm/ollama.py` compatibility shim;
  `backend/core/llm/router.py` is the single LLM runtime entry.
- Done: user-facing fallback/error replies now hide internal terms such as
  `stalled`, provider/model identifiers, raw tool names, return codes, and
  "processing record" language by default.
- Next: continue thinning Commander around the LLM inner loop; do not add new
  user-facing features until the visible product path is non-technical and the
  orchestration shell is small enough to reason about.
- Next source cut: freeze new static-intent growth and route broad work through
  `TaskSpec`/executor registry instead of more keyword branches.
- Each extraction must preserve existing tests.

Expected complexity reduction:

- Reduces the main orchestration file from "everything file" toward a thin
  execution kernel.
- Makes future source-level fixes possible without patching random branches.

### Phase P5: FailureEvent Path

- Add append-only FailureEvent storage.  Status: minimal journal + API + chat
  feedback buttons are implemented.
- Generate events from failed/blocked/unverified TaskRun.  Status: conversation
  POST/SSE completion now auto-journals failed, blocked, and unverified runs.
- Consume FailureEvent into ImprovementTask.  Status: runtime wires the
  MicroTask queue by default, uses the configured `data_dir` for journals, and
  conversation feedback triggers failure-event-only discovery into pending
  repair tasks without auto-running patches.
- Done: `autonomy_stalled` verification points at current v2/MicroTask tests
  (`test_task_runner.py`, `test_task_source.py`, `test_autonomy_v2_api.py`)
  instead of deleted legacy autonomy/impact tests.

Expected complexity reduction:

- Replaces vague autonomy reflection with concrete failure records.
- Prevents "self-improvement" from becoming background report writing.

Runtime cleanup completed:

- Removed ignored `.claude/worktrees/.../node_modules` cache (about 101 MB).
- Removed old `data/autonomy` self-report artifacts
  (`analysis_*.md`, `capability_*.md`, `code_snapshot.md`, `audit.jsonl`,
  `state.json`, `archived_goals.json`, roadmap/changelog).
- Kept `data/autonomy/curator_audit.jsonl`; it belongs to memory curation,
  not the removed self-report loop.

Root-pollution fixes:

- Pytest cache is redirected to ignored `data/pytest_cache` in
  `pyproject.toml`, so test runs do not recreate top-level `.pytest_cache`.
- Project test/check entrypoints set `PYTHONDONTWRITEBYTECODE=1` or use
  `scripts/check_python_syntax.py`, so verification does not recreate
  `__pycache__` in source directories.
- `make clean-generated` removes source `__pycache__`, top-level pytest/ruff
  caches, `data/pytest_cache`, and `frontend/dist`.
- Runtime-created MicroTask worktrees now go under `data/autonomy/worktrees`
  instead of top-level `.autonomy/worktrees`.

## 8. Verification Gates

Every prune patch must include the smallest relevant verification set.

Frontend-only prune:

```bash
npm run build --prefix frontend
```

Backend route gate:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_api_integration.py backend/tests/test_conversations_route.py backend/tests/test_conversations_stream.py -q
```

Commander extraction:

```bash
python3 scripts/check_python_syntax.py backend/core/commander.py backend/core/intent_router.py backend/core/task_feedback.py backend/core/tool_calling.py backend/core/failure_reflection.py backend/core/loop_guardrails.py backend/core/response_formatting.py backend/core/prompting.py backend/core/direct_turns.py backend/core/fast_research.py backend/core/local_action_planning.py backend/core/local_artifacts.py backend/core/local_artifact_planning.py backend/core/desktop_docs.py backend/core/code_tasks.py backend/core/code_task_planning.py backend/core/text_parsing.py
.venv/bin/python3 -m pytest backend/tests/test_task_contract.py -q
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_task_contract.py backend/tests/test_commander_fallback.py backend/tests/test_unified_loop.py -q
```

Whole backend safety pass:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests -q
```

Python syntax hygiene without bytecode:

```bash
python3 scripts/check_python_syntax.py backend scripts
```

Whitespace/syntax hygiene:

```bash
git diff --check
```

Project layout hygiene:

```bash
python3 scripts/check_project_layout.py
```

## 9. Rollback Strategy

- Prefer moving/gating before deleting for risky backend surfaces.
- Frontend unmounted pages are lower risk than backend executor code.
- Delete in small groups with one verification gate per group.
- Keep commits scoped:
  - `prune: gate internal api routes`
  - `prune: remove unmounted debug pages`
  - `refactor: extract local artifact executor`
  - `feat: add failure event journal`

## 10. Decision Defaults

- If a feature cannot complete the standard execution loop, it is not
  product-facing.
- If a route/page exposes internal concepts (`trace`, `microtask`, `autonomy`,
  `skill`, `reflection`) it is internal by default.
- If a module only writes audit/state/reflection without improving user-visible
  task completion, it is a deletion or rewrite candidate.
- If a test protects a real user failure from recurring, keep it.
- If a file was only used for one-off verification, delete it.
- New code is not progress unless it replaces complexity or completes a
  verified loop.
- A new static intent is rejected by default unless it has a complete executor,
  evidence ledger, verifier, failure reason, and next action.
