# LengXiaobei Execution Kernel

Date: 2026-07-08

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
   trace, raw tool calls, hidden task queues, reflection, or autonomy.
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
- `backend/core/chat_turn.py` owns text-only conversational turns that must not
  enter the tool loop.
- `backend/core/intent_router.py` handles deterministic routing before the LLM
  loop.
- `backend/core/bounded_execution.py` runs bounded deterministic executors.
- `backend/core/direct_turns.py` handles direct local document/file/shell/browser
  paths.
- `backend/core/task_interpreter.py` infers task obligations from the user
  request. Its current internal boundary is `SignalMarkerRule` for simple
  marker-backed signals, `TaskSignals` collection, declarative
  `CapabilityRule` application, `TaskContractDraft` assembly, centralized
  marker helpers, and final `TaskContract` construction through `_contract()`.
- `backend/core/code_request_signals.py` owns shared code-maintenance request
  signals that need to be consumed by both interpretation and code-task
  planning, so the same maintenance intent does not grow duplicate phrase
  tables in multiple layers.
- `backend/core/task_contract.py` stores the task-contract dataclass, prompt
  formatting, and a compatibility wrapper only.
- `backend/core/task_assessment.py` collects tool evidence and assesses whether
  the requested work was completed, blocked, incomplete, or unverified.
- `backend/core/task_run.py` stores user-facing task-run structure.
- `backend/core/task_feedback.py` formats progress and compact task replies.
- `backend/core/response_formatting.py` strips internal markup/scaffolding and
  unverified local-state claims; it does not own ordinary chat style.
- `backend/core/local_artifacts.py` owns create-artifact execution: write,
  verify, preview, optional open, and optional desktop launcher creation.
- `backend/core/local_artifact_actions.py` owns follow-up actions for existing
  artifacts: open, install launcher, remove, and delete-target calculation.
- `backend/core/local_artifact_templates.py` owns built-in local HTML/Markdown
  template generation.
- `backend/storage/memory_node_store.py` owns the `memory_nodes` table and
  memory-node CRUD/search/archive operations.
- `backend/memory/tree.py` is the runtime memory facade; it should delegate
  storage operations instead of owning `memory_nodes` SQL.
- `backend/tools/registry.py` registers local tools.
- `backend/skills/loader.py` loads current `SKILL.md` playbooks.

## Target Kernel Architecture

The target system has one product path and several internal support paths.
Chat text, local tool work, browser work, file work, and code work should all
end as a `TaskRun` when they are real work.  Internal helper concepts may exist,
but they should not be the frontend contract.

```text
UserMessage
  -> ObjectiveInterpreter
  -> TaskPlanner
  -> CapabilityExecutor
  -> EvidenceCollector
  -> Verifier
  -> TaskRun
  -> ProductPresenter
  -> FailureEvent, when the run failed or the user reports failure
```

### 1. ObjectiveInterpreter

Responsibility:

- decide whether the user is chatting, asking a capability question, or asking
  for local execution;
- identify the real objective in user language;
- produce a small capability family such as `chat`, `research`, `browser`,
  `local_file`, `code`, `artifact`, `system_check`, or `repair`.

Rules:

- Do not keep adding one-off static intents for every new wording.
- Keyword rules may only gate dangerous or deterministic tool paths.
- Reply-quality fixes should become regression examples for the interpreter,
  not permanent growing phrase tables.

### 2. TaskPlanner

Responsibility:

- turn an execution objective into a short plan with expected evidence and
  acceptance checks;
- refuse fake work when tools, credentials, local access, or model quota are
  unavailable;
- make the plan executable by current local tools.

Output must include:

- objective,
- capability family,
- planned actions,
- expected artifacts,
- verification requirement,
- failure categories that can be detected.

### 3. CapabilityExecutor

Responsibility:

- execute the plan through files, shell, browser, web, memory, or code tools;
- stream plain progress labels;
- project internal tool completion as public `step` events and step counts;
- stream completed work through `TaskRun`, not raw contract or assessment
  payloads;
- keep LLM round and phase events out of the product stream;
- collect structured evidence while hiding raw implementation detail from the
  product UI.

This layer owns tool loops and retry rules.  It should not own frontend wording,
long-term repair policy, or product card layout.

### 4. EvidenceCollector And Verifier

Responsibility:

- record what actually happened: files read, files changed, commands run,
  browser/web actions, artifacts, stdout/stderr summaries, and failures;
- verify completion with the smallest meaningful check;
- mark unverifiable work as `completed_unverified`, not `completed`.

Verification examples:

- generated file exists and is non-empty;
- test command passed;
- browser page loaded and visible state matches the request;
- researched answer cites retrieved evidence;
- local cleanup reduced or removed the targeted code surface.

### 5. TaskRun Product Contract

`backend/core/task_run.py` is the product boundary.  Normal frontend code should
render only `TaskRun.to_public_dict()` plus plain message text.
Normal adapters should call Commander with `include_debug=False`; internal
debug fields are opt-in only.

Required fields for real work:

- `objective`
- `kind`
- `status`
- `plan`
- `actions`
- `evidence`
- `artifacts`
- `verification`
- `failure`
- `next_actions`
- `presentation`

Deprecated frontend dependencies:

- raw `tool_calls` as the primary task display;
- `task_contract` / `task_assessment` as product cards;
- `turn.contract` / `turn.assessment` SSE events;
- public `event: tool` SSE events; internal `turn.tool` is projected to
  `event: step`;
- `turn.iteration`, LLM phase, or LLM round counters as product progress;
- `plan.intent` as UI behavior;
- skill hits, trace IDs, hidden task IDs, reflection names, and other internal
  labels.

### 6. ProductPresenter

Responsibility:

- show what is happening, what finished, where the result is, and what the user
  can do next;
- translate failed work into plain cause and next step;
- hide internal concepts unless the user explicitly opens a debug surface.

The normal user surface is Chat plus Memory.  Debug surfaces may exist behind
developer-only routes or logs, but they must not be part of the ordinary chat
experience.

### 7. FailureEvent Loop

Every real failure should be representable as:

```text
FailureEvent {
  user_goal,
  signal,
  failed_layer,
  category,
  evidence,
  expected_behavior,
  repair_task,
  regression_test
}
```

`repair_task` says what to change; `regression_test` says which runnable gate
proves the same failure class is not back.  Both are persisted with the event.

Sources:

- explicit user feedback such as retry, cancel, edit-and-resend, or "答非所问";
- verifier failure;
- tool failure;
- model promise without action;
- no artifact for artifact-required work.

Public feedback routes record the event and return only acknowledgement.  They
must not expose `FailureEvent.source`, suspected area, severity, owner, or
classification details to the frontend.  Internal auto-failure sources such as
`tool_error` and `no_tool_call` stay inside the task-run assessment path, not
the public feedback schema.

The repair loop is:

```text
FailureEvent -> classify layer -> create small repair task -> run focused test
-> commit only if the failure is prevented -> keep the regression test
```

Do not use FailureEvent as an excuse to add another prompt patch.  The preferred
fix order is interpreter boundary, planner contract, executor behavior,
verifier, then UI wording.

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
- streaming tool-detail panels,
- internal contracts,
- "processing record" blocks,
- hidden real answers behind "full reply" toggles for normal research answers.

Generated follow-up actions such as "verify this result", "split into a
smaller task", or "open/install/remove this local artifact" may send a detailed
execution prompt to the backend, but the chat row must restore from a short
`display_text` metadata field instead of parsing the prompt text or showing
internal labels such as "原目标" and "要求".

Memory should show user-understandable knowledge and conversation search, not
raw storage mechanics.

## Product Acceptance Gate

`scripts/product_acceptance.py` is the product gate for the rebuild.  It is
scenario-based, not line-count-based.  A change is not meaningful merely because
it adds code, deletes code, or makes one unit test green; it must keep these
product promises true:

| Scenario | Product Promise |
| --- | --- |
| `startup_workbench` | dev startup produces a usable backend/frontend workbench |
| `session_isolation` | one session cannot drain or pollute another session |
| `archive_recovery` | archived sessions hide from the normal list and restore with history intact |
| `memory_workbench` | memory search and care stay usable without exposing storage internals |
| `plain_chat` | ordinary replies stay direct and do not expose tool-loop terms |
| `local_execution` | local commands and project checks execute, verify, and report evidence |
| `code_change_verification` | code-change requests produce real source changes or a verified failure |
| `browser_artifact_delivery` | browser work and local artifacts produce user-openable results |
| `research_evidence` | latest-news requests run real web evidence paths instead of stale generic answers |
| `model_availability` | only verified usable models are selectable on the workbench |
| `frontend_product_boundary` | the workbench renders product state without internal implementation noise |
| `failure_learning` | failed work is journaled as repair evidence without leaking internals |

When a real user failure appears, add or tighten the smallest scenario that
would have caught it.  Do not add broad fake coverage; each acceptance test must
point at a product promise the user can feel.

## Keep / Refactor / Delete Boundary

Keep:

- FastAPI gateway and current product routes.
- Chat and Memory as the normal product surface.
- `TaskRun` as the frontend execution contract.
- local tools that actually read, write, browse, run commands, or verify.
- FailureEvent and user feedback capture.
- tests that pin a real user-visible behavior.

Refactor:

- `commander.py`: keep only turn coordination; move interpretation, planning,
  loop iteration, verification, and presentation into owned modules.
- `chat_turn.py`: keep text-only turns out of the tool loop without adding
  phrase-specific reply-quality filters.
- `task_interpreter.py`: shrink from phrase accumulation into capability-family
  classification plus regression fixtures.
- `task_contract.py`: keep as the contract model and prompt formatter; do not
  put interpretation markers or assessment logic back into it.
- `task_assessment.py`: keep result evidence collection and completion
  assessment here; do not merge it back into contract inference.
- `chatStore.ts` and chat components: render from `TaskRun` first; keep legacy
  task assessment only as temporary history compatibility.
- `sqlite_backend.py`: keep as a compatibility facade; new storage tables belong
  in explicit stores.
- `local_artifacts.py`: split parsing, file IO, preview metadata, and verify
  logic only when doing so reduces code or clarifies ownership.

Delete or hide:

- product routes for autonomy, trace, skill admin, crons, scheduler, and system
  tool debug.
- demo/review templates that do not run a real user task.
- duplicate evidence tables or UI panels that rebuild the same outcome from
  old contracts.
- tests for deleted routes or implementation history.
- static scoring tables and phrase patches that do not protect a current
  capability boundary.

## Boundary Audit

Measured on 2026-07-08 from tracked source/docs/scripts, excluding `.venv`,
`node_modules`, build output, and package lockfiles:

- backend production code: about 21.3k lines;
- backend tests: about 15.5k lines;
- frontend source: about 7.7k lines;
- docs and scripts: about 1.3k lines;
- total source/docs/scripts surface: about 45.8k lines.

This is still too large for the current product value.  The reduction target is
not a vanity line-count target; it is to make the execution kernel small enough
that failures have one obvious owner.

| Area | Product Role | Current Problem | Decision | Next Gate |
| --- | --- | --- | --- | --- |
| `backend/core/commander.py` | turn coordinator | still knows too much about planning and fallback flow | refactor | no new logic unless another module owns it |
| `backend/core/chat_turn.py` | text-only turn composer | new ownership boundary for non-tool chat | keep guarded | no phrase-specific retry lists |
| `backend/core/task_interpreter.py` | objective/capability inference | phrase and example accumulation now isolated in one owner; marker-backed signal extraction, declarative capability application, draft assembly, marker matching, and contract construction have explicit boundaries | refactor | capability families, not wording branches; simple marker-backed signals go through `SignalMarkerRule`; new signals go through `TaskSignals`; simple capability details go through `CapabilityRule`; execution state goes through `TaskContractDraft`; branches use `_contract()` |
| `backend/core/code_request_signals.py` | shared code-maintenance request signals | new owner for cross-layer maintenance signals such as static-intent cleanup | keep guarded | no executor choice, task contract creation, or planning text |
| `backend/core/task_contract.py` | task contract model and prompt formatting | now small; must not reabsorb interpreter or assessment logic | keep guarded | dataclass/formatting/compatibility only |
| `backend/core/task_assessment.py` | tool-evidence completion assessment | new owner for files/commands/browser/artifact/verification evidence | keep guarded | no contract inference or static intent markers |
| `backend/core/response_formatting.py` | last-mile cleanup | ordinary chat tail filters removed | keep guarded | no reply-style phrase filters |
| `backend/core/task_run.py` | product execution contract | correct boundary but not universal yet | keep and expand usage | every real-work path emits complete public fields |
| `backend/core/bounded_execution.py` | deterministic executor | useful kernel piece | keep | all actions report evidence and verification |
| `backend/core/local_artifacts.py` | desktop artifact creator | templates and follow-up actions split out; still owns file IO and preview checks | refactor | keep creation evidence and verification explicit |
| `backend/core/local_artifact_actions.py` | existing artifact actions | new follow-up action boundary | keep guarded | no template generation or artifact creation |
| `backend/core/local_artifact_templates.py` | built-in artifact templates | intentionally template-only | keep guarded | no tool execution or filesystem writes |
| `backend/core/failure_event.py` | failure evidence | old repair runner was not product-ready and `backend/autonomy/` has been deleted | keep narrow | no hidden runner, route, or scheduled tick |
| `backend/skills/*` | current `SKILL.md` playbooks | useful but must not become second planner | keep guarded | tool registration stays explicit and test-covered |
| `backend/storage/*` | storage boundaries | moving in the right direction | keep/refactor | storage slices own tables, `SQLiteBackend` stays facade |
| `frontend/src/pages/ChatPage.tsx` | main product UI | still too large | refactor | render `TaskRun`, not internal contracts |
| `frontend/src/stores/chatStore.ts` | chat state | mixes transport, queue, task state, UI affordances | refactor | separate transport/result shaping from UI state |
| `frontend/src/styles.css` | visual system | largest frontend file | shrink | delete unused styles before splitting |
| `frontend/src/components/Chat/TaskResultCards.tsx` | work result rendering | renders from `TaskRun` | keep guarded | no task assessment/contract fallback |
| test files over 700 lines | regression coverage | mixed ownership hides obsolete tests | split/delete | tests map to source owner and user-visible contract |

### Reply-Layer Red Line

The reply sanitizer may remove leaked tool-call syntax, scaffolding headings, or
generic pushy follow-up tails.  It must not:

- infer task meaning from pasted material;
- replace model answers with canned analysis;
- add a new regex for every awkward sentence;
- become the place where planner, executor, or verifier failures are hidden.

When a bad reply appears, the default fix order is:

1. interpreter boundary;
2. planner requirements;
3. executor behavior;
4. verifier evidence;
5. product presentation.

Only after those layers are ruled out may a sanitizer rule be added, and it must
delete or replace a larger broken rule.

## Next Execution Batches

Batch 1: stop reply-patch rebound.

- remove the restored material-analysis sanitizer and its tests;
- keep only broad sanitizer behavior that prevents leaked internals;
- add no replacement wording table.

Batch 2: make the boundary executable.

- add a small architecture guard test that rejects known reply-patch symbols and
  product UI dependencies on `task_contract` / `task_assessment`;
- use it as a tripwire, not as a new runtime feature.

Batch 3: move one real path to `TaskRun`.

- pick one user-visible execution path, preferably local artifact creation or
  browser/search work;
- require objective, actions, evidence, artifacts, verification, failure, and
  next actions;
- remove the matching frontend fallback once the path is complete.

Batch 4: prune by ownership.

- split or delete mixed tests only when each new file maps to a source owner;
- avoid mechanical extraction that leaves total code larger.

## Implementation Phases

### Phase 0: Freeze Product Surface

Goal:

- stop adding new panels and static intent branches;
- keep the UI to Chat, Memory, Settings/model config if needed, and developer
  debug only when explicitly opened.

Gate:

- no user-facing route or component exposes trace, skill hits, hidden queues,
  contracts, or raw tool payloads by default.

### Phase 1: Canonical TaskRun

Goal:

- every real execution path emits a complete `TaskRun`;
- frontend task cards render from `TaskRun.presentation`, artifacts, failure,
  verification, and next actions.

Gate:

- no new product UI reads `plan.intent`, `task_contract`, or `task_assessment`;
- legacy fields are read only for old history compatibility.

### Phase 2: Interpreter And Planner Boundary

Goal:

- replace scattered static-intent patches with one interpreter contract and
  regression fixtures;
- planner produces executable plans with expected evidence and verification.

Gate:

- adding a new wording example does not require a new product branch unless it
  introduces a real capability family.

### Phase 3: Executor And Verifier

Goal:

- tool loops produce structured actions and evidence;
- every completed work item has verification or is explicitly unverified.

Gate:

- artifact tasks prove artifact existence;
- code tasks run focused checks;
- browser tasks prove visible state;
- research tasks cite retrieved evidence.

### Phase 4: FailureEvent Repair Loop

Goal:

- real user failures become classified repair tasks and regression tests;
- stalled repair attempts stop instead of spending cycles.

Gate:

- a repeated failure has a durable event, a layer/category, and a regression
  test or an explicit reason it cannot be tested yet.

## Risk And Rollback

- Keep commits small and source-owned: one boundary change per commit.
- Prefer deleting public exposure before deleting internal storage.
- Preserve compatibility facades until callers are removed by search.
- For each removal, run focused tests plus the relevant frontend build.
- Rollback is a normal git revert of the small commit; do not mix cleanup,
  behavioral changes, and large file moves in one commit.

## Current Prune Pressure

The project is still too large. Biggest pressure points:

- `backend/tests/test_task_contract.py` is now much smaller, but it should stay
  limited to task-contract inference and must not become a new catch-all file.
- `backend/core/task_interpreter.py` is the concentrated static wording debt.
  The next cut should replace groups of markers with capability-family
  interpretation or planner fixtures, not add new branches or local `wants_*`
  variables in `infer_task_contract()`. New marker checks must use the
  centralized helpers, simple marker-backed signals must use
  `SignalMarkerRule`, execution-path state must use `TaskContractDraft`, and
  simple capability families must use `CapabilityRule`; any remaining custom
  interpreter branch must use `_contract()`. Maintenance request signals that
  feed both interpreter and code-task planning belong in
  `code_request_signals.py`, not duplicated private helpers.
- `frontend/src/styles.css` is too large and should be consolidated while
  deleting unused styles.
- `backend/core/commander.py` should keep shrinking into source-owned modules.
- Do not reintroduce the deleted MicroTask/TaskRunner repair runtime unless it
  is rebuilt behind a complete product-visible loop with task evidence,
  verification, and rollback tests.
- Long docs should stay concise and current.

## Immediate Execution Order

The next work must follow this order.  Do not skip ahead to feature polish.

1. Stabilize the editing boundary.
   - Only one coding agent may modify a source owner at a time.
   - Before changing source, `git status --short` must show either a clean
     tree or explicitly named unrelated files.
   - If another agent is actively changing the same source owner, do not fight
     it with repeated patches. Either hand the owner off or work on a different
     owner and leave the dirty files untouched.
   - Current split: ordinary chat final-exit work belongs to the chat-reply
     session; execution kernel, TaskRun, frontend boundary, and pruning belong
     to this session unless explicitly reassigned.

2. Enforce anti-patch guardrails.
   - Reply-quality fixes must not add phrase-specific retry functions,
     backup replies, or LLM self-edit passes.
   - The architecture-boundary test owns the red lines.  When a patch family is
     rejected, add the forbidden symbol there instead of carrying another
     runtime branch.

3. Finish one complete execution path.
   - Pick one user-visible local-work path.
   - Require `TaskRun` fields for objective, actions, evidence, artifacts,
     verification, failure, and next actions.
   - Remove the matching frontend inference/fallback after the path is complete.

4. Prune the owner that was touched.
   - Every implementation batch should delete or simplify a larger stale path
     in the same ownership area.
   - Do not count generated reports, cache files, or self-audits as progress.

Current first target after the editing boundary is stable:

| Target | Reason | Completion Gate |
| --- | --- | --- |
| `backend/core/chat_turn.py` | active external patch source keeps adding static chat repair logic | clean diff, guard test rejects known repair symbols, no phrase-specific second LLM pass |
| `backend/core/task_interpreter.py` | concentrated static wording debt | new examples go through capability-family fixtures, not new local `wants_*` branches |
| `frontend/src/ChatPage.tsx` and `chatStore.ts` | main surface still mixes transport, queue, and rendering | work results render from `TaskRun`; raw/debug state stays out of product UI |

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
