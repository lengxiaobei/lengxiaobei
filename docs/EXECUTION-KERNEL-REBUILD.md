# LengXiaobei Execution Kernel Rebuild

Status: design gate plus current boundary audit
Date: 2026-07-07

## 1. Goal

LengXiaobei is being repositioned from a chat-centered console with many
unfinished surfaces into a local desktop execution agent.

Chat remains the input surface, but the product value is real work:

```text
natural-language request
-> identify the real objective
-> plan executable work
-> use local tools/browser/files/commands
-> show user-readable progress
-> produce a usable result
-> verify completion
-> explain failure and next step
-> preserve failure lessons as rules/tests/memory
```

New code is only aligned when it makes this loop more true. More pages,
more rules, more status cards, or more internal telemetry are not progress
unless they improve a verified execution loop.

## 2. Non-Negotiable Principles

1. Architecture first. No more patch-by-patch behavior growth in large files.
2. Fix the source layer. Do not hide planner/executor/verifier failures with UI text.
3. Cut half-finished surfaces. User-visible UI only shows usable capabilities.
4. Every task must track objective, plan, action, evidence, artifact,
   verification, failure reason, and next step.
5. Self-improvement is built from real failures:
   `FailureEvent -> classification -> small fix task -> test -> regression`.
6. The frontend is non-technical: no `contract`, `tool_call`, `microtask`,
   `trace`, `pending_review`, `reflection`, or `autonomy` language in the
   ordinary user path.
7. Keep the development floor: verify before claiming, confirm uncertain
   decisions, reuse existing capability, test actively, follow architecture,
   admit unknowns, and refactor cautiously.
8. For uncertain external tools, APIs, frameworks, or mature patterns, search
   current official/mature sources. Do not use web search to replace facts from
   this repository.

## 3. Current Boundary Audit

The current committed backend baseline reflects the latest pruning commits.
There may be a separate frontend WIP in `frontend/src/pages/ChatPage.tsx`;
do not mix that WIP into backend/kernel cleanup commits.

- Current tracked backend/docs cleanup state is clean apart from the known
  `ChatPage.tsx` WIP.
- `git ls-files --deleted | wc -l` reports 0 tracked deletions.
- `git ls-files --others --exclude-standard | wc -l` reports 0 untracked
  source paths.
- Effective repository size across `backend`, `frontend/src`, `scripts`, and
  `docs`, excluding dependency/runtime/build output: about 46,873 lines.
- Backend Python files: about 38,398 lines.
- Current oversized files:
  - `backend/core/commander.py`: 1,330 lines after the first executor,
    planning-parser, direct-turn formatting, prompt-construction,
    response-formatting, loop-guardrail, autonomy-reporting, and tool-calling
    extractions, plus task-feedback, intent-router, and bounded-execution
    extractions.
  - `frontend/src/components/Chat/MessageList.tsx`: about 580 lines after the
    presentation-component extractions.
  - `frontend/src/pages/MemoryPage.tsx`: 815 lines after personal memory
    editing and conversation search; keep it as product surface, then split
    components before adding more behavior.
  - `frontend/src/styles.css`: 2,566 lines.
- Frontend product navigation currently mounts only Chat and Memory.
- Memory page has been partially de-technicalized: no raw sync JSON, no raw
  session id/rank display, no prompt preview, no match percentage/keyword
  leakage, and no tree/node wording in ordinary labels.
- Confirmed generated/runtime clutter removed or isolated in this pass:
  source `__pycache__`, `frontend/dist`, empty runtime directories,
  `data/skills/.backups/e2e_*` test backups, and real `data/skills`
  pollution from API integration tests.
- Removed unused internal HTTP wrappers for channels, evolution, MCP, and
  clarify; also removed the no-UI-loop `clarify` tool and legacy YAML/JSON
  skill artifacts.
- Removed the default-runtime external agent, channel adapter, graph-store,
  and sync-manager shells. Pasted memory import now writes directly through
  `/api/memory/import`.
- The FastAPI gateway mounts product APIs by default. Internal/debug routers
  require `ENABLE_INTERNAL_APIS=1`.
- The MicroTask runner is wired in the default runtime as an internal queue,
  but it does not auto-run code changes unless `AUTONOMY_V2_AUTO_TICK=1`.
  Internal/debug HTTP routes still require `ENABLE_INTERNAL_APIS=1`.
- Removed the legacy Commander direct tool registration path
  (`register_all`, `memory_recall`, and `code_quality`). Default chat tools now
  come from the explicit ToolRegistry allowlist instead of a second autonomy
  tool entrance.
- Removed the legacy `backend/core/llm/ollama.py` compatibility shim. The only
  LLM runtime entry is now `backend/core/llm/router.py`.
- Removed the unused CodeEngineer `_fallback_plan`; code-engineer must now
  produce a concrete edit/write plan or fail loudly.
- Updated `autonomy_stalled` failure-event verification to current MicroTask/v2
  tests instead of deleted `test_autonomy_engine.py` / `test_autonomy_impact.py`.
- Removed empty local module/runtime directories that made deleted surfaces
  appear to still exist.

### 3.1 Keep And Reuse

These pieces contain useful work and should be folded into the new kernel:

- `backend/core/task_contract.py`
  - Seed for task specification and evidence assessment.
- `backend/core/tool_guardrails.py`
  - Guardrails for repeated or unproductive tool loops.
- `backend/core/stream_events.py`
  - Per-request progress event channel.
- `backend/tools/registry.py`
  - Existing local tool registry: filesystem, shell, browser, web, memory,
    skills and code engineering.
- `backend/core/llm/router.py`
  - Multi-provider routing and usable-provider/model selection.
- `backend/api/routes/local_actions.py`
  - UI-safe local open/preview actions.
- `backend/autonomy/task_runner.py`
  - Candidate internal executor for verified self-improvement tasks.

### 3.2 Patch Pollution

These areas show patch accretion and should not grow further:

- `backend/core/commander.py`
  - It mixes conversation handling, intent routing, deterministic replies,
    LLM tool loop, HTML artifact generation, local document shortcuts,
    news aggregation, recent artifact lifecycle, prompts, fallback replies,
    failure reflection, and UI-facing wording.
- `frontend/src/components/Chat/MessageList.tsx`
  - It parses internal plan/task/evidence/review/microtask structures and
    creates follow-up prompts. The frontend is acting as a second execution
    controller.
- `frontend/src/App.tsx` and sidebar state
  - Product navigation has been reduced to Chat and Memory. Keep this locked;
    do not re-add internal pages without a completed task loop.
- Legacy autonomy removed
  - The old `AutonomyEngine`, `/api/autonomy`, and `/api/system/burn*`
    control surfaces have been deleted. v2 `MicroTask` is now the only
    autonomy execution boundary.

### 3.3 Half-Finished User Entrances

These should be removed from ordinary navigation until they satisfy the same
task loop as the main product:

- `AutonomyPage`
- `MicroTasksPage`
- `TracePage`
- `SkillsPage`
- remaining crons/debug management surfaces; the channels/evolution/MCP HTTP
  wrappers have already been removed
- old burn/autonomy endpoints; these are deleted and should not return without
  a complete task loop

They may remain available as internal debug surfaces if explicitly separated
from the product UI and API.

### 3.4 Verified Delete / Keep / Refactor State

Verified keep-deleted candidates:

- `backend/autonomy/agent_loop.py`
- `backend/autonomy/evolver.py`
- `backend/evolution/brain_hooks.py`
- `backend/evolution/skill_gen.py`
- `backend/evolution/skill_store.py`
- `backend/evolution/evaluator.py`
- `backend/tools/skills_loader.py`
- `backend/core/llm/base.py`
- `backend/core/llm/claude_adapter.py`
- `backend/models/*`
- `backend/memory/sync/connectors/*`
- `backend/memory/sync/*`
- `backend/memory/graph_store.py`
- `backend/autonomy/code_quality.py`
- `backend/agents/*`
- `backend/gateway/channels/*`
- `frontend/src/pages/AutonomyPage.tsx`
- `frontend/src/pages/SkillsPage.tsx`
- `frontend/src/pages/TracePage.tsx`
- `frontend/src/components/Chat/ThinkingPanel.tsx`
- `frontend/src/components/Chat/ToolCallCard.tsx`
- `frontend/src/stores/autonomyStore.ts`
- `frontend/src/stores/skillStore.ts`
- `frontend/src/api/types.ts`

Evidence:

- `rg` over `backend`, `frontend/src`, and `scripts` found no source callers
  for the deleted backend modules, deleted frontend pages, deleted stores, or
  deleted chat debug components.
- `legacy_skills` remains only in a defensive comment and one regression test
  that proves legacy skills are not executed or promoted.

Keep as internal for now:

- `backend/autonomy/task_runner.py`, `microtask.py`, `task_source.py`,
  `aci.py`, `worktree.py`, `llm_patch.py`, and `failure_event.py`.
  These implement the failure-driven self-improvement path and stay internal
  until product loops are stable.
- `backend/skills/*`.
  This is the active SKILL.md playbook library, not the deleted legacy
  SQLite/YAML skill generator.
- legacy `backend/evolution/reflector.py` was deleted; trace reflections stay
  in SQLite run records.

Refactor, do not delete:

- `backend/core/commander.py`
- `frontend/src/components/Chat/MessageList.tsx`
- `frontend/src/styles.css`

These are too large and mixed, but they still carry product behavior. The
correct action is extraction behind stable contracts, not removal.

### 3.5 Source Problems To Refactor

1. No authoritative task-run model.
   - Current concepts (`plan`, `task_contract`, `task_assessment`, trace,
     microtask, review artifact) overlap and leak into the frontend.
2. Commander is the execution kernel by accident.
   - It should become a thin conversation entrypoint, not the place where
     every behavior lands.
   - `intent_router.py` still owns many pre-LLM task branches. Keep branches
     only when they route into a closed execution loop with evidence and
     verification; remove plan names that only change wording or metadata.
   - Current `backend/core` has about 196 static/keyword routing or
     intent-branch matches (`marker in`, `TaskPlan(...)`, `plan.intent ==`,
     static intent checks, and local-doc shortcuts). That is not capability;
     it is a warning that a second rule engine has grown beside the model and
     `TaskContract`.
   - Tool-shaped user requests such as memory search or system status should
     be classified by `TaskContract` and enter foreground task handling; they
     should not be kept in plain chat by router exceptions.
   - Claude Code's official guidance emphasizes runnable verification and
     aggressive context management. For code-engineer tasks, target files must
     be bounded to the specific surface being repaired instead of sending the
     model a broad cross-stack file list.
3. The frontend re-infers backend semantics.
   - UI should render a user-facing result model, not decode internal agent
     machinery.
4. Product API and internal debug API are mixed.
   - The gateway needs clear route boundaries.
5. Failure learning is not a first-class product loop.
   - Failures appear in traces/tests/audits, but not as a consistent
     `FailureEvent` that can generate a small verified improvement task.

### 3.6 Static Intent Boundary

Static routing is allowed only for narrow, low-ambiguity entrypoints whose
executor already closes the full loop:

- explicit local document/file read
- explicit direct shell command
- explicit browser open/search action
- project check/test command
- recent artifact open/install/remove
- system-control intents such as gateway restart

Static routing is not allowed for broad product understanding, user
complaints, design judgement, topical news categories, or "optimize this"
requests. Those must enter `TaskSpec`/Planner/Executor and prove completion
through evidence.

Next reduction target:

- stop adding new keyword categories to `intent_router.py`,
  `task_contract.py`, `local_artifact_planning.py`, `local_action_planning.py`,
  `code_task_planning.py`, or `fast_research.py`;
- collapse overlapping capability inference into one `TaskSpec` source of
  truth;
- keep `bounded_execution.py` on an executor registry. It is currently keyed
  by legacy `plan.intent`; migrate the key to `TaskSpec.kind` after capability
  inference is collapsed into one source of truth;
- keep hardcoded local artifact templates (`snake`, `pomodoro`, `todo`,
  `calculator`, `notes`) as implementation templates, not as the product's
  definition of what "create a local tool" means.

## 4. Target Architecture

```text
User Request
  -> TaskIntake
  -> TaskSpec
  -> Planner
  -> Executor
  -> EvidenceLedger
  -> ArtifactManager
  -> Verifier
  -> FailureJournal
  -> PresentationAdapter
  -> Frontend
```

### 4.1 Module Responsibilities

`TaskIntake`

- Accepts raw user text plus session context.
- Determines whether the request is conversation, research, local artifact,
  file operation, shell/check, browser operation, code change, or clarification.
- Does not execute tools.

`TaskSpec`

- Canonical contract for one task.
- Contains objective, task kind, expected artifacts, required capabilities,
  risk level, and acceptance checks.
- Evolves from `backend/core/task_contract.py`.

`Planner`

- Converts `TaskSpec` into executable steps.
- Keeps deterministic shortcuts out of Commander.
- Produces a plan that can be shown to a user in plain language.

`Executor`

- Runs steps through the existing `ToolRegistry` and `Dispatcher`.
- Owns sequencing, cancellation, timeouts, and safe parallelism.
- Emits progress events in user terms.

`EvidenceLedger`

- Records what actually happened:
  files read, files changed, commands run, web queries, browser actions,
  artifacts produced, verification commands, failures.
- Completion claims must be based on this ledger, not model prose.

`ArtifactManager`

- Normalizes local artifact paths.
- Owns preview/open/install/remove actions.
- Uses `local_actions.py` for UI-safe local operations.

`Verifier`

- Runs appropriate checks:
  file exists, file non-empty, command exit code, screenshot/render check,
  backend tests, frontend build, or task-specific verifier.
- Returns structured verification status and user-readable summary.

`FailureJournal`

- Creates a `FailureEvent` when a task stalls, fails, produces no artifact,
  lacks verification, hits a tool loop, or receives negative user feedback.
- Classifies failure by source layer:
  intake, planning, execution, verification, model, tool, UI, environment.
- Can spawn a small internal improvement task through MicroTask runner later.

`PresentationAdapter`

- Converts `TaskRun` into frontend-safe data:
  progress label, result headline, evidence summary, artifact actions,
  verification status, failure explanation, next actions.
- Hides internal technical vocabulary.

## 5. Canonical Data Model

All product task paths converge on `TaskRun`.

```text
TaskRun
- id
- session_id
- objective
- kind
- status
- plan
- actions
- evidence
- artifacts
- verification
- failure
- next_actions
- user_result
- internal
```

`status` values:

- `planned`
- `running`
- `completed`
- `completed_unverified`
- `blocked`
- `failed`
- `cancelled`

`user_result` is the only rich text body the ordinary chat UI should render.

`internal` may contain trace IDs, raw tool payloads, microtask IDs, or debug
fields. It is not part of the normal frontend contract.

## 6. Frontend Product Contract

The ordinary user UI may show:

- what is happening now
- what was completed
- where the result is
- whether it was verified
- what the user can do next

The ordinary user UI must not show these as product concepts:

- contract
- tool_call
- microtask
- trace
- pending_review
- reflection
- autonomy
- phase names such as diagnose/execute/verify unless translated

Initial navigation should be:

- Chat
- Memory

Settings/status can be added later only after the three initial loops are
stable. Internal debug pages can exist behind explicit developer-only routes,
but not in the main user rail.

## 7. First Implementation Phase

Do not start by splitting the entire Commander in one shot. Start by inserting
an architectural boundary and proving one vertical path.

### Phase 1A: Documentation And Gates

Deliverables:

- This design document.
- A dirty-worktree inventory before each code phase.
- A rule that product UI cannot introduce new internal surfaces without a
  completed task loop.

Verification:

- Document exists.
- It names module boundaries, verification methods, risk, rollback, and
  complexity reduction.

### Phase 1B: User-Facing TaskRun Shell

Deliverables:

- Add a small backend `TaskRun` model.
- Adapt one existing direct path to produce `TaskRun`.
- Frontend consumes `user_result`, `progress`, `artifacts`, and `next_actions`
  instead of parsing internal concepts for that path.
- Status: `TaskRun.presentation` now provides frontend-ready headline, detail,
  status label, progress label, evidence summary, artifact summary, and primary
  action. Normal chat rendering can prefer this public presentation over raw
  plan/evidence/tool details.
- Status: Chat rendering has started moving behind frontend presentation
  components:
  - `TaskBrief.tsx` renders compact public task summaries.
  - `EvidenceChips.tsx` renders command/path/web/browser evidence chips.
  - `TaskDeliveryCard.tsx` renders local artifact delivery, preview, and
    open/install/remove/verify actions.
  - `TaskResultCards.tsx` renders code/research/general work result cards.
  - `TaskOutcomePanel.tsx` renders failed/unverified task recovery actions and
    owns follow-up prompt builders for verify/split-small flows.
  - `TaskEvidencePanel.tsx` renders files, commands, web queries, browser
    actions, verification, and failures without leaking that parsing back into
    the message shell.
  - `MessageMetaBadges.tsx` owns plan/task/status labels and keeps intent/status
    translation out of the message shell.
  - `InternalExecutionDetails.tsx` owns the expandable raw tool execution log.
  - `taskResultUtils.ts` keeps shared status normalization and de-duplication
    helpers out of the message shell.
  - `MessageList.tsx` dropped from about 2,554 lines to about 580 lines and
    no longer owns compact summaries, evidence chips, local artifact delivery,
    code/research/work result cards, failure recovery actions, or evidence
    panel/internal execution detail implementations.
- Status: Commander decomposition has started with pure routing boundaries:
  - `bounded_execution.py` owns non-LLM-loop foreground task dispatch and calls
    concrete executor modules directly instead of routing through Commander
    private adapter methods.
  - Fixed foreground executors are now registered through
    `bounded_plan_executor_intents()` / `_PLAN_EXECUTORS` instead of a long
    `if/elif plan.intent` chain. This keeps `chat` and `general_task` out of
    bounded execution and gives the next phase a single registry to migrate to
    `TaskSpec.kind`.
  - `local_doc_shortcuts.py` owns known local-document shortcut matching.
  - `static_intents.py` owns deterministic static intent patterns.
  - `direct_turns.py` owns deterministic direct execution for local document
    lookup, explicit local file reads, direct shell commands, and browser
    actions, plus user-facing local document/file, shell, and browser result
    formatting.
  - `project_checks.py` owns bounded project verification command selection,
    execution, and output summarization.
  - `fast_research.py` owns bounded fast research/news feed collection,
    RSS parsing, source diversity, and research summary formatting.
  - `local_artifacts.py` owns local HTML/Markdown artifact creation,
    verification, screenshot preview, open/install/remove actions, desktop
    launcher generation, and the built-in single-file tool templates.
  - `local_artifact_planning.py` owns local HTML/Markdown artifact planning,
    recent-artifact open/install/remove/revision intent extraction, title
    inference, and recent-artifact context parsing.
  - `local_action_planning.py` owns deterministic browser, shell, project
    check, and fast-research request extraction.
  - `prompting.py` owns plan-first prompts, model-facing tool docs, phase
    guidance, stable/volatile agent prompts, recall text, legacy system prompt,
    and unsafe-recall filtering.
  - `response_formatting.py` owns LLM failure replies, tool-observation
    fallback summaries, web-search synthesis, tool payload unwrapping,
    generic tool-result summaries, capability summaries, and assistant reply
    sanitizing.
  - `loop_guardrails.py` owns pure LLM-loop guardrail predicates, tool-tag
    stripping, fallback text-only gating, blind-batch detection, and legacy
    guardrail config mapping.
  - `failure_reflection.py` owns repeated failure checks and post-interaction
    failure records.
  - `tool_calling.py` owns model tool-call parsing, malformed argument
    fallback, and tool-name alias/fuzzy repair.
  - `task_feedback.py` owns user-facing task progress events, assessment
    contract adjustment, compact broad-task summaries, and evidence bullet
    formatting.
  - `intent_router.py` owns deterministic `text + session_context -> TaskPlan`
    routing before the LLM loop.
  - `desktop_docs.py` owns explicit local-file read routing plus Desktop
    document scanning, safe text-only reads, scoring, and user-facing
    usefulness summaries.
  - `code_task_planning.py` owns code-task and failure-recovery planning
    extraction and target-file hints.
  - `text_parsing.py` owns shared labeled-line parsing helpers.
  - `code_tasks.py` owns code-engineer execution, failure-recovery split-small
    execution, verification reruns, and code-task result summaries.
  - `commander.py` keeps compatibility wrappers but no longer stores those
    matching rules, direct-turn execution branches, project-check executor
    logic, fast-research feed/news formatting, or local-artifact execution and
    template logic, local-artifact planning parsers, browser/shell/project
    check/fast-research planning parsers, direct-turn local document/file,
    shell, and browser result formatting, desktop-document assessment,
    prompt construction, fallback/summarize response formatting,
    code-task/failure-recovery planning parsers, or code-task/failure-recovery
    execution inline, LLM-loop guardrail predicates/tool-tag stripping, or
    failure reflection/status reporting, tool-call parsing and repair, task
    progress/evidence feedback, or deterministic intent routing.

Verification:

- Unit tests for `TaskRun` serialization and presentation mapping.
- No new user-visible debug terms.

### Phase 1C: Local Artifact Loop

First vertical slice:

```text
"make a small local tool/document"
-> create file
-> verify file exists/non-empty
-> optionally render/open
-> return path and actions
```

Why first:

- The existing system already has local filesystem, shell, browser screenshot,
  and local actions.
- It demonstrates "real work" better than chat.
- It can be verified without relying on vague model judgement.

Verification:

- Backend test: creates a temporary artifact and verifies evidence/artifact
  fields.
- Frontend build passes.
- Manual browser smoke: generated artifact appears as user-readable result
  with open/preview action and no internal terms.

### Phase 1D: Research Loop

```text
"search current AI news"
-> web search/fetch
-> source evidence
-> conclusion
-> failure reason if source unavailable
```

Verification:

- Test with mocked web results.
- Manual run with real network when needed.
- Response includes source names/links and plain-language conclusion.

### Phase 1E: Local Check Loop

```text
"run tests/check project"
-> execute command
-> summarize pass/fail
-> suggest next action
```

Verification:

- Unit test with mocked command result.
- Manual `make check` or scoped equivalent when code is touched.

## 8. Self-Improvement Path

Self-improvement does not mean background looping or self-reporting.

Minimum design:

```text
FailureEvent
- id
- task_run_id
- user_signal
- layer
- category
- summary
- evidence
- reproduction
- suggested_small_task
- regression_test_hint
- status
```

Allowed triggers:

- task required tools but no tools ran
- artifact expected but none created
- verification required but missing
- tool loop or repeated no-progress call
- stream truncated
- user cancels/regenerates/marks bad answer
- model/provider unavailable

MicroTask runner may consume `suggested_small_task` later, but only after the
main product loops are stable.

## 9. API Boundary

Product API:

- conversations/stream
- task-runs
- local artifact actions
- memory search/list
- model usable status/select

Internal debug API:

- trace
- autonomy
- autonomy v2/microtasks
- skills management
- crons
- system debug endpoints

The gateway may still mount internal routers temporarily, but the frontend
must not make them product navigation until they have a closed user loop.

## 10. Risk And Rollback

Risks:

- The worktree already contains many unrelated changes.
- Hiding pages can obscure useful debug information if no internal access path
  remains.
- Introducing `TaskRun` beside old structures can temporarily duplicate data.
- Moving too much out of Commander in one pass can break existing tests.

Rollback strategy:

- Make small commits by boundary:
  docs, route visibility, model shell, one vertical loop.
- Do not delete debug pages in the first code pass; hide them from product nav.
- Keep old response fields while adding `TaskRun`, then migrate frontend path
  by path.
- If a loop fails verification, revert that loop's adapter rather than
  changing the whole architecture.

## 11. Complexity Reduction Metrics

Progress is measured by removed ambiguity, not code volume.

Good signs:

- Main navigation has only usable surfaces.
- Commander stops gaining new behavior branches.
- MessageList stops importing or branching on internal autonomy/review terms.
- Each task reply has evidence and verification status.
- Failed tasks produce `FailureEvent`.
- New behavior can be tested without a live model where possible.

Bad signs:

- New page without a completed task loop.
- More UI labels for internal states.
- Another deterministic shortcut inside Commander.
- "Looks better" reply with no evidence.
- Autonomy or MicroTask exposed as a product before it works end to end.

## 12. Stop Conditions

Stop the current implementation phase immediately if any of these occur:

- A change only improves wording and adds no evidence or verification.
- A new user-visible feature has no artifact/result/verification path.
- Commander or MessageList grows as the primary way to add behavior.
- A task requires tools but can still end as a pleasant text-only reply.
- A code change touches many unrelated modules without making one vertical
  loop more stable.
- Frontend product UI displays internal technical terms.

## 13. Decision Defaults

Unless the user explicitly changes them, use these defaults:

- Product navigation: Chat and Memory only.
- Legacy Autonomy: frozen as product, internal only.
- MicroTask: internal self-improvement executor only.
- Skills: context playbooks only, not a frontstage product.
- First vertical slice: local artifact loop.
- New static intent: reject by default unless it points at a complete executor
  with objective, actions, evidence, artifact/result, verification, failure
  reason, and next action.
