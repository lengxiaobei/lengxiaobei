# LengXiaobei Prune Audit

Date: 2026-07-08

This document is the current pruning boundary for LengXiaobei. It replaces the
old running audit log; detailed historical notes should stay in git history, not
in the product tree.

## 2026-07-07 Core-Only Pass

- Moved Commander runtime tool registration from `backend/autonomy/tools.py` to
  `backend/core/runtime_tools.py`; normal chat/tool setup no longer imports a
  misleading autonomy module.
- Runtime construction no longer wires the MicroTask runner at all, the
  detached runner stack has been deleted, and there is no environment flag or
  internal API flag that can re-enable autonomous ticking behind the product
  runtime.
- The product FastAPI gateway no longer has an `include_internal_apis` switch
  or `ENABLE_INTERNAL_APIS` environment gate. Hidden MicroTask runners are not
  wired behind the product API, and `/api` no longer reports a fake internal
  API enabled flag.
- Product task assessment no longer contains a MicroTask-specific branch.
  Internal repair queues cannot make a user task look completed; only real
  product tools such as filesystem, shell, browser, web, or code-engineer work
  count as delivery evidence.
- Conversation FailureEvent recording no longer tries to promote failures into
  hidden MicroTask discovery. FailureEvent remains durable evidence; repair
  task generation must be rebuilt as an explicit product-visible loop, not by
  reviving a hidden queue.
- FailureEvent now lives under `backend/core/failure_event.py`; the misleading
  `backend/autonomy/` package and startup logging have been removed from the
  product tree.
- `code_engineer` now rejects writes to self-report artifacts such as
  `code_snapshot.md`, `audit.jsonl`, `state.json`, and `data/autonomy/*`
  instead of merely hiding them from `files_changed`.
- `code_engineer` now reuses `backend/core/project_checks.py` for verification
  commands instead of carrying a second hard-coded `npm run check` / pytest
  sequence.
- `code_engineer` now skips project verification when the current iteration
  produced no real edit/write file changes, records `skipped_no_changes`, and
  retries with that evidence instead of treating green checks as progress.
- Task assessment now blocks failed code verification even when files changed,
  and ignores `target_files` plus failed/self-report edit-write entries as
  code-engineer artifact evidence.
- FailureEvent stalled classification now uses `execution_stalled` and verifies
  the product execution/assessment boundary. It no longer points at the
  detached autonomy runner or nonexistent autonomy loop.
- Removed internal/debug HTTP surfaces from the product gateway:
  `/api/autonomy/v2`, `/api/skills`, `/api/trace`, `/api/crons`,
  `/api/system/tools/*`, and `/api/system/scheduler`.
- Removed user cron startup wiring and the dead `make sync` target.
- Deleted the stale RSI/autonomy API doc and replaced the root README with the
  current core boundary.
- Kept `backend/skills/*` and FailureEvent recording because they still
  protect current prompt matching and user failure feedback. Deleted the old
  MicroTask library, runner, worktree, patch, source, and ACI tests because
  they protected a detached repair subsystem rather than a usable product path.
- Removed the duplicate global `tool_traces` SQLite path. Tool execution
  evidence now belongs to run-scoped `agent_runs` / `agent_steps` /
  `tool_calls`; `Dispatcher` keeps only a small in-process recent trace list for
  immediate diagnostics.
- Removed the old `TaskRunner` manual/demo/review template layer and then
  deleted the remaining detached runner stack. Local artifact creation belongs
  to the product execution path instead.
- Split run-scoped trace schema and CRUD into `backend/storage/trace_store.py`.
  `SQLiteBackend.trace_*` remains as a compatibility facade, but trace tables
  no longer live inside the memory/session giant implementation.
- Split conversation history, FTS search, and durable chat-session CRUD into
  `backend/storage/session_store.py`. `SQLiteBackend` now keeps wrapper methods
  for compatibility instead of owning those SQL tables directly.
- Split repair failure-pattern storage and user-profile storage into
  `backend/storage/failure_pattern_store.py` and
  `backend/storage/profile_store.py`, keeping existing `SQLiteBackend` methods
  as compatibility wrappers.
- Split local artifact creation, install/open/remove, revision, and artifact
  verification tests out of the catch-all `backend/tests/test_task_contract.py`
  into `backend/tests/test_local_artifacts_flow.py`.
- Split deterministic bounded execution flow tests for direct shell, browser
  actions, progress events, project checks, and verify-previous-task checks into
  `backend/tests/test_bounded_execution_flow.py`.
- Removed the MicroTask queue and tick-history schema from new runtime
  construction. `SQLiteBackend` no longer owns or creates those tables; do not
  reintroduce a storage slice until a product-visible repair loop requires it.
- Removed the AI-news topic scoring layer from `backend/core/fast_research.py`.
  Fast research now uses feed/search relevance plus source diversity instead of
  hard-coded news-topic ranking for vendors, markets, security, ads, and other
  one-off categories.
- Removed the old `/api/status` compatibility alias and cleaned health/root API
  wording so product responses describe LengXiaobei itself, not the reference
  projects used during design.
- Removed prompt-injection previews from the profile API response and stopped
  stamping manually-added memory nodes with reference-project metadata.
- Removed the generic work-card fallback that rebuilt product UI from
  `taskAssessment` and `taskContract`; generic work summaries now render from
  the product-facing `TaskRun` contract.
- Softened LLM connection failures into user-facing "智能服务" wording and
  removed provider jargon from quota/rate-limit recovery hints.
- Outcome panels now prefer `TaskRun.presentation` and `TaskRun.failure` for
  blocked/failed work, keeping failure reason and next step on the product
  contract instead of rebuilding them from frontend-only assessment heuristics.
- Removed raw `turn.contract` and `turn.assessment` SSE emissions from
  `Commander`. The foreground stream now exposes product progress and
  `turn.task_run`, not internal contract/assessment payloads.
- Removed the frontend streaming tool-detail panel and its dead CSS. The
  in-flight chat surface now shows product progress and completed-step counts,
  not per-tool labels or tool status cards.
- Redacted `turn.tool` SSE payloads to a boolean completed-step signal, then
  projected the public SSE event name to `step`. Chat streaming state stores
  only `completedSteps`, not tool names, arguments, timings, or result
  previews.
- Removed plan intent from `turn.progress` payloads and frontend streaming
  state. Progress events now carry only stage, status, label, and user-facing
  detail.
- Removed `turn.iteration` from the foreground SSE stream and dropped frontend
  phase/round streaming state. The chat surface now uses product progress,
  completed-step counts, and elapsed-time hints instead of LLM loop internals.
- Renamed frontend task action button styling from the old `trace-link` debug
  concept to `task-action-link`, with an architecture-boundary guard so user
  actions are not named after internal trace plumbing.
- Changed conversation-route automatic failure learning to use `TaskRun`
  only. Legacy `task_assessment` no longer drives FailureEvent source
  selection or reason text at the product route boundary.
- Changed CLI debug plan output to count `TaskRun.actions`, not raw
  `tool_calls`, so adapters keep depending on the product execution contract
  even when a debug summary is requested.
- Added an explicit Commander `include_debug` boundary. Normal API and CLI
  calls request non-debug results, while CLI `--show-plan` is the explicit
  debug path for plan summaries.
- Removed plan-based inline-answer inference from the public turn-result
  adapter. Plain-answer task surfaces are now controlled only by Commander's
  explicit `inline_answer` field.
- Moved top-level `run_id` out of normal non-debug Commander results. Product
  adapters use `TaskRun.id`; trace run ids stay on the explicit debug path.
- Removed `iterations` and `elapsed_ms` from public turn results, session
  metadata, and frontend message state. LLM loop metrics stay on the explicit
  debug path instead of becoming user-facing product data.
- Changed the manual failure feedback endpoint to return only `{ ok: true }`.
  The durable `FailureEvent` is still written and emitted internally, but
  public callers no longer receive source, suspected area, severity, owner, or
  classification fields.
- Removed internal automatic failure sources (`tool_error` and `no_tool_call`)
  from the public feedback schema and frontend feedback type. They remain
  internal classifications derived from `TaskRun`, not user-facing inputs.
- Deleted the standalone `backend/core/static_intents.py` file. The only
  remaining deterministic system-control gate, gateway restart protection, now
  lives inside `intent_router`, and the reply sanitizer no longer owns a second
  gateway-specific fallback.
- Changed the frontend failed-task outcome panel to derive plain user wording
  from structured `TaskRun.failure.category` / `layer` instead of bucketizing
  raw failure text by technical keywords such as API, JSON, or tool.
- Removed memory-curator runtime duration from user-visible memory content and
  from the manual Memory page response shape. The raw `elapsed_ms` remains in
  internal report metadata/audit paths only.
- Changed the Memory store to persist user-facing error text instead of raw
  `error.message`, keeping API/HTTP failure details out of ordinary UI state.
- Changed the Memory page to reuse the same product-facing error formatter
  instead of truncating and displaying raw API/HTTP error messages from page
  handlers.
- Changed chat delivery/open-action failures to show fixed product wording
  instead of surfacing raw JavaScript/API error messages in button status text.
- Changed the chat model switcher to use the shared API client instead of
  throwing an `Error` built from the raw HTTP response body.
- Projected `/api/system/status` and `/api/llm/status` down to product fields
  needed by the UI: active provider/model, usable flag, health flag, and model
  list. Provider base URLs, credential state, fail counts, raw last errors,
  local project/data paths, and fallback internals stay out of the normal
  frontend contract.
- Projected `/api/llm/health-check` probe output to the same product-safe
  availability shape. The chat page can still refresh usable model state, but
  provider auth/API errors remain internal diagnostics instead of frontend data.
- Removed the raw `/api/llm/test` chat probe from the product API. Model use now
  flows through the normal conversation/task path instead of a debug endpoint
  that returned provider/model/usage/error internals directly.
- Removed the duplicate `/api/llm/providers` alias. The frontend uses
  `/api/llm/status` as the single product model-status contract, so provider
  availability is not maintained through two HTTP shapes.
- Removed unused fine-grained profile editing endpoints
  (`POST/PATCH /api/profile/{target}` and `DELETE /api/profile/{target}/line`).
  The product UI owns a simpler model: read the two profile tiers, save a whole
  tier, or clear a tier.
- Removed the single-tier `GET /api/profile/{target}` alias. Profile reads use
  the single `GET /api/profile` snapshot contract; per-tier URLs are reserved
  for whole-tier save/clear operations.
- Removed unused memory-curator step endpoints
  (`consolidate`, `decay`, `prune`, and `archived`). The product Memory page
  exposes only status plus a full "organize memory" run, while step-level
  housekeeping remains an internal curator concern.
- Removed `POST /api/sessions/{session_id}/messages` from the product API.
  Chat messages enter through the conversation execution routes so they cannot
  bypass task execution, failure feedback, or result persistence.
- Removed `GET /api/sessions/{session_id}` from the product API. The frontend
  reads session summaries through the list endpoint and message content through
  `/history`, so a third per-session detail shape was redundant.
- Removed the old id-based quote/reply path from the conversation API. Product
  quoting now uses selected text inserted into the composer as normal Markdown;
  `client_id` remains only for stable chat-history round-trips, not backend
  lookup or prompt-prefix injection.
- Removed the duplicate `POST /api/memory/search` alias. The Memory page uses
  the single GET `/api/memory/search` product contract, avoiding parallel
  query-string and JSON-body search shapes.
- Removed `POST /api/memory/reindex` from the product API. Reindexing remains
  available through the internal scheduler and `memory_reindex` tool, but not
  as a public maintenance endpoint.
- Removed the root `GET /api/memory` recent-list alias. The Memory page uses
  `/api/memory/tree` for paged list state, while root `POST /api/memory` remains
  the product "save memory" action.
- Removed hidden SKILL.md management tools from `ToolRegistry`
  (`skill_list`, `skill_view`, `skill_reload`, `skill_manage`, and
  `skill_backups`). SKILL.md playbooks remain available through Commander's
  match-and-inject context path; they are no longer advertised as runtime tools
  or agent-owned CRUD actions without a product loop.
- Removed the now-unreachable SKILL.md create/edit/delete/restore/backup
  implementation and its audit log writer. `SkillLibrary` is now read/reload/
  match only; skill changes must happen as ordinary reviewed file changes, not
  as hidden agent-owned runtime mutation.
- Removed SKILL.md usage sidecar writes. Skill matching now injects playbooks
  without updating `.usage.json`, because no product loop reads that telemetry
  and each chat turn should not create self-referential runtime churn.
- Removed stale local runtime residue left by deleted mechanisms:
  `data/user_crons.json`, `data/burn_pending.json`, `data/tools/*`, and
  `data/skills/.audit.log`. Current production code must not read or recreate
  those paths; scheduler, burn, clarification/todo scratch files, and
  agent-owned skill audit mutation are not product capabilities.
- Projected `/api/local-actions/open` down to `{ ok, path, error }`. The route
  still performs the trusted local open action, but the product HTTP response no
  longer returns the shell command, raw tool result, stdout, or stderr.
- Changed empty and legacy generated session names from `session-<hex>` to the
  product title "新对话" at the session boundary, so the workbench does not use
  generated ids as visible conversation names.
- Extracted Commander's tool-call iteration into
  `backend/core/llm_loop_iteration.py`, cutting the coordinator down to about
  831 lines and moving the risky loop logic into a source-owned module.
- Rejected the restored material-analysis reply sanitizer as patch debt.  This
  class of issue belongs to interpreter, planner, executor, verifier, or
  presentation ownership, not to an expanding sanitizer phrase table.
- Added a small architecture-boundary test so this sanitizer patch family cannot
  be reintroduced as another wording-specific fallback.
- Removed the ordinary-chat scenario prompt branch table from
  `backend/core/chat_turn.py`. Plain chat now has one direct work-partner
  boundary, while tests protect behavior instead of pinning dozens of temporary
  Chinese prompt labels.
- Tightened direct-chat output budget and feedback guidance so ordinary replies
  stay short, treat user frustration as collaboration feedback, and do not ask
  for more context when the current sentence is already enough to answer.
- Moved ordinary-chat response guidance out of the synthetic user message and
  into `build_chat_turn_system_prompt()`. The model now receives the user's
  current sentence as raw user content, while reply boundaries stay in the
  dedicated system prompt.
- Rejected another ordinary-chat completion patch that matched feedback phrases
  and replaced model output with a fixed reply. The guard now blocks that
  helper family from returning.
- Reworded generic LLM empty-result failures from "智能服务链路" to plain
  "智能服务没有返回内容", keeping product error text out of implementation
  jargon.
- Guarded the project-size audit so it counts tracked source files through
  `git ls-files`, not local runtime artifacts such as `__pycache__`, build
  output, virtual environments, or node modules.
- Extended the local-artifact `TaskRun` contract so create/open/install/remove
  follow-ups keep their user-visible target paths, next actions, and delivery
  state on the product contract instead of relying on frontend inference or raw
  task assessments.
- Split the frontend-safe `TaskRun` public projection into
  `backend/core/task_run_public.py`. `task_run.py` now owns model construction,
  while the projection module owns the allowlist of public fields, evidence
  humanization, and explicit debug-field boundary.
- Split task-result assessment tests into
  `backend/tests/test_task_assessment.py` and planner routing tests into
  `backend/tests/test_task_planner.py`. `backend/tests/test_task_contract.py`
  is now limited to task-contract inference plus the remaining commander
  compaction regressions.
- Split general-task reply compaction and processing-record tests into
  `backend/tests/test_general_task_reply.py`, keeping user-facing reply
  presentation checks out of the task-contract file.
- Split task-progress label checks into `backend/tests/test_task_feedback.py`
  and code-engineer split-small recovery checks into
  `backend/tests/test_code_engineer_tool.py`; `test_task_contract.py` now owns
  contract inference only.
- Split text-only chat composition into `backend/core/chat_turn.py`, guarded by
  `backend/tests/test_chat_turn.py` and the architecture-boundary test so it
  cannot grow phrase-specific reply retry lists.
- Removed the ordinary-chat tail sanitizer from
  `backend/core/response_formatting.py`. User-visible reply shape now belongs
  to the text-turn composer and model output, while the sanitizer keeps only
  hard presentation boundaries such as internal tool markup, scaffold sections,
  and unverified local-state claims.
- Split `memory_nodes` schema, CRUD, archive/search helpers, and legacy
  iteration/prune paths into `backend/storage/memory_node_store.py`.
  `SQLiteBackend` now stays a compatibility facade for memory-node callers
  instead of owning that table directly.
- Removed the obsolete `SQLiteMemoryBackend` / `MemoryNode` flat-memory
  adapter from `backend/memory/sqlite_backend.py`. Current production memory
  writes go through `MemoryTree(SQLiteBackend)`.
- Moved `MemoryTree.count()` and `MemoryTree.prune()` off direct
  `memory_nodes` SQL and back onto the storage facade.
- Split local HTML/Markdown artifact templates into
  `backend/core/local_artifact_templates.py`. `local_artifacts.py` now owns
  the create-artifact execution loop: write, verify, preview, optional open,
  optional desktop launcher, and artifact path helpers.
- Split recent artifact follow-up actions into
  `backend/core/local_artifact_actions.py`: open existing artifact, install a
  launcher for it, remove it, and compute deletion targets.
- Split task-result evidence collection and completion assessment into
  `backend/core/task_assessment.py`. `backend/core/task_contract.py` now owns
  task-contract inference and prompt-facing contract formatting only; result
  verification has its own source owner and architecture-boundary guard.
- Split deterministic task interpretation into `backend/core/task_interpreter.py`.
  `backend/core/task_contract.py` now keeps only the contract dataclass, prompt
  formatting, and a compatibility wrapper. Static wording markers have one
  owner while they are being replaced by capability-family interpretation.
- Added a `TaskSignals` boundary inside `backend/core/task_interpreter.py`.
  Signal extraction now happens in `_collect_task_signals()`, while
  `infer_task_contract()` only turns those signals into the contract. This
  prevents the main interpreter path from regrowing ad hoc `wants_*` variables.
- Centralized marker matching in `backend/core/task_interpreter.py` through
  `_has_any_marker()`, `_has_compact_marker()`, and `_has_lowered_marker()`.
  Raw `any(marker in ...)` and whitespace compaction are now guarded so new
  wording rules do not copy/paste their own matcher.
- Collapsed simple marker-backed task signals into the declarative
  `SignalMarkerRule` table in `backend/core/task_interpreter.py`; weather,
  browser, memory, status, artifact, delete, and local-file signals no longer
  add direct marker checks inside `_collect_task_signals()`.
- Centralized `TaskContract` construction in `backend/core/task_interpreter.py`
  through `_contract()`. Interpreter branches now state capability intent
  instead of repeating the full product contract shape.
- Added `TaskContractDraft` in `backend/core/task_interpreter.py` so execution
  contract assembly no longer uses scattered local `kind`, `capabilities`,
  `checks`, tool, and verification variables inside `infer_task_contract()`.
- Collapsed simple capability-family application into the declarative
  `CapabilityRule` table in `backend/core/task_interpreter.py`.
  `infer_task_contract()` now orchestrates signal flow without repeated
  research/weather/browser/memory/status/reflection branches.
- Moved context compression out of `backend/autonomy/` into
  `backend/core/context_compression.py` and moved conversation fact extraction
  into `backend/memory/fact_extractor.py`. These are product runtime and memory
  capabilities, not autonomy experiments.
- Moved the memory curator audit log from `data/autonomy/curator_audit.jsonl`
  to `data/memory/curator_audit.jsonl` for new runtimes so memory maintenance
  evidence no longer lands under the autonomy namespace.
- Removed reference-project naming from backend runtime source comments and
  docstrings. Product code now describes LengXiaobei-owned boundaries directly;
  comparison language belongs in architecture docs or test fixtures only.
- Removed the `send_message` tool stub. It only returned a queued preview for
  a deleted channel/cron surface and did not deliver, persist, or expose a real
  product result.
- Removed the MCP wrapper from the product runtime. It was configurable and
  attempted startup registration, but the discovered tools were not exposed
  through the Commander execution loop as a verified product capability.
- Removed the hidden JSON `todo` tool. The product path for a user asking for a
  todo app is the local HTML artifact generator, which creates a visible,
  openable result; the tool only wrote private JSON that no foreground surface
  consumed.

## Current Size

Measured from tracked source files, excluding dependencies, virtualenvs,
`node_modules`, build output, and package lockfiles:

- Total tracked source/docs/scripts: about 45.8k lines.
- Production backend code: about 21.3k lines.
- `backend/tests`: about 15.5k lines.
- `frontend/src`: about 7.7k lines.
- `docs` and `scripts`: about 1.3k lines after keeping only current boundary
  docs.

Largest current files:

- `frontend/src/styles.css`: about 2.1k lines after removing the obsolete
  streaming tool-detail styles.
- `frontend/src/stores/chatStore.ts`: about 0.9k lines.
- `frontend/src/pages/ChatPage.tsx`: about 0.8k lines after extracting the
  model switcher and streaming draft components.
- `backend/memory/sqlite_backend.py`: about 0.47k lines after splitting
  memory-node storage and deleting the obsolete flat-memory adapter.
- `backend/storage/memory_node_store.py`: about 0.5k lines.
- `backend/core/task_contract.py`: about 0.07k lines after moving
  interpretation and result assessment out.
- `backend/core/task_interpreter.py`: about 0.77k lines. This is now the
  explicit owner for static wording debt, with signal collection separated from
  contract assembly, marker-backed signal extraction and marker matching
  centralized, and contract construction centralized through
  `SignalMarkerRule`, `TaskContractDraft`, `CapabilityRule`, and `_contract()`.
- `backend/core/task_assessment.py`: about 0.32k lines.
- `backend/core/commander.py`: about 0.9k lines after extracting tool
  iteration handling.
- `backend/core/context_compression.py`: about 0.1k lines; core loop context
  maintenance, not autonomy.
- `backend/memory/fact_extractor.py`: about 0.1k lines; long-term memory fact
  capture, not autonomy.
- `backend/tests/test_commander_fallback.py`: about 1.0k lines after deleting
  phrase-tail sanitizer tests.
- `backend/core/local_artifact_templates.py`: about 0.45k lines.
- `backend/core/local_artifacts.py`: about 0.33k lines after moving templates
  and recent-artifact follow-up actions out.
- `backend/core/local_artifact_actions.py`: about 0.24k lines.
- `backend/tests/test_task_contract.py`: about 0.18k lines after moving local
  artifact, bounded-execution, assessment, planner, general-task reply,
  task-feedback, and code-engineer recovery tests out.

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

## Current Coordination Boundary

The worktree may be edited by more than one Codex session.  Do not treat a
dirty file as disposable until its owner is known. If two sessions touch the
same surface, keep the source-owned implementation and delete duplicate
compatibility branches after focused tests prove the boundary.

## Current High-Value Prune Targets

1. `backend/tests/test_task_contract.py`

   This is no longer the main test-size problem and should stay focused on
   task-contract inference. Do not expand it with commander regressions again;
   route those tests to the owning module.

2. `frontend/src/styles.css`

   This is the largest frontend file. Split only when deleting or consolidating
   styles; avoid moving lines around without reducing total CSS.

3. `backend/core/commander.py`

   Commander should coordinate. Intent routing, bounded execution, direct-turn
   execution, task feedback, prompt construction, response formatting, and loop
   guardrails should stay in their extracted modules.

4. Static intent and reply-quality patches

   `backend/core/task_interpreter.py`, `backend/core/intent_router.py`, and
   `backend/core/response_formatting.py` should not keep absorbing every bad
   reply as a new phrase rule. The ordinary-chat tail sanitizer has been
   removed; keep small deterministic gates only when they protect a real tool
   boundary. Otherwise move examples into interpreter regression fixtures and
   fix the objective/planner boundary. Result assessment now belongs to
   `backend/core/task_assessment.py`; do not put evidence parsing or completion
   status logic back into `task_contract.py`. Do not put interpretation markers
   or `infer_task_contract` compatibility wrappers back into `task_contract.py`
   either. New interpreter signals must go through
   `_collect_task_signals()` instead of adding local `wants_*` variables inside
   `infer_task_contract()`, and marker checks must use the centralized matcher
   helpers. Simple marker-backed signals must go through the
   `SignalMarkerRule` table. New branches must use `_contract()` instead of
   hand-writing full `TaskContract(...)` blocks. Simple capability families
   must go through the `CapabilityRule` table; execution-path state must flow
   through `TaskContractDraft` instead of scattered local variables. Commander
   must not keep compatibility wrappers for local-document shortcuts; those
   belong to `intent_router` and `local_doc_shortcuts`.

5. Frontend task-result presentation

   Result cards now render from `TaskRun`; keep them that way. Continue by
   moving any remaining failure wording, retry prompts, and action labels toward
   structured `TaskRun.presentation`, `TaskRun.failure`, and
   `TaskRun.next_actions` fields instead of raw-text heuristics. Product
   frontend source must not name reference agents; keep comparison notes in
   architecture docs instead of comments, class names, or product selectors.
   Removed page shells must not leave CSS behind for invisible settings,
   monitor, status, agent-card, or tool-list surfaces. Keep one stylesheet
   entrypoint; do not add pass-through CSS shims for deleted layout folders.
   Do not restore id-based quote/reply controls or backend
   `referenced_message_id` lookup; selected text quotes are ordinary message
   text, and `client_id` is only a stable history id.

6. `backend/memory/sqlite_backend.py`

   Trace, session, failure-pattern, profile, and memory-node schema storage
   have been split out, the obsolete flat-memory adapter is gone, and the old
   MicroTask schema is no longer created for new runtime databases.
   Continue only by moving another clearly owned table slice; do not put new
   table DDL, direct SQL, or legacy memory facades back into this file.

7. `backend/core/local_artifacts.py`

   Template generation and recent-artifact follow-up actions have been split
   out. Keep this file limited to create-artifact execution and path helpers;
   move command parsing, preview metadata, or artifact lookup only when doing
   so gives a clearer owner.

8. `docs/`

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
- Small, bounded keyword filters when they gate a real tool path and avoid
  false positives.

## Remove When Found

- Legacy skill export/import routes.
- Deleted autonomy route tests.
- Legacy product API aliases such as `/api/status`.
- Old channel/evolution/MCP/clarify wrappers.
- Duplicate local-document or local-artifact planners.
- Unused "demo" artifact templates.
- Tests that only pin implementation history.
- Docs that repeat commit history instead of current architecture.
- Static scoring/ranking tables that encode a news taxonomy or product opinion
  instead of executing a real lookup and summarizing the retrieved evidence.
- Reference-project names in runtime source comments/docstrings. Keep those in
  architecture documents or test fixtures, not product code.
- Tool stubs that only return previews or queued placeholders without a
  product-visible delivery path, persistence path, or tests.
- External connector wrappers that are configurable but not fully wired through
  discovery, execution, user-visible progress, verification, and tests.
- Hidden working-memory tools that store private state without a foreground
  result, verification path, or user-visible management surface.

## Rule For Future Changes

Every reply-quality fix must answer two questions before merging:

1. Does this remove or simplify a source of bad replies?
2. Does it avoid increasing total project size, or does the added size replace
   something larger?

If the answer is no, do not add it.
