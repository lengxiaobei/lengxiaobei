# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Common commands

Install development dependencies:

```bash
make setup
```

Run the backend API gateway on `127.0.0.1:8000`:

```bash
make backend
```

Run the frontend dev server on `127.0.0.1:5173`:

```bash
make frontend
```

Run both local services and wait for readiness:

```bash
make dev
```

This writes logs to `data/logs/dev-backend.log` and
`data/logs/dev-frontend.log`; stop processes started this way with:

```bash
make dev-stop
```

Run the frontend only through npm:

```bash
npm run dev --prefix frontend
```

Build the frontend:

```bash
npm run build --prefix frontend
```

Run the repository test command:

```bash
make test
```

Run a single backend test file:

```bash
python3 -m pytest backend/tests/test_memory_tree.py -q
```

Run a single backend test by name:

```bash
python3 -m pytest backend/tests/test_memory_tree.py::test_name -q
```

Run backend compile and frontend type/build checks:

```bash
make check
```

Synchronize configured external services into memory:

```bash
make sync
```

Clean generated caches and frontend build output:

```bash
make clean-generated
```

Docker Compose starts the backend and Redis, but not the frontend dev server:

```bash
docker compose up -d
```

## Environment and local services

Copy `.env.example` to `.env` before running locally. The backend reads the root `.env` through `backend/config.py`. Key local defaults are `BACKEND_HOST=127.0.0.1`, `BACKEND_PORT=8000`, `BACKEND_CORS_ORIGINS=http://127.0.0.1:5173,http://localhost:5173`, `DATA_DIR=data`, and `DATABASE_URL=sqlite:///data/sqlite/agent.db`.

The frontend is a Vite app in `frontend/`. `frontend/vite.config.ts` binds the dev server to `127.0.0.1:5173` and proxies `/api` requests to `http://127.0.0.1:8000`. Frontend code also supports `VITE_API_BASE` and `VITE_WS_URL`; when those are unset, HTTP calls use relative `/api/...` paths through the Vite proxy and WebSocket calls default to `ws://127.0.0.1:8000/ws`.

If the UI shows `连接失败：Failed to fetch`, first verify both local services are running: the frontend at `http://127.0.0.1:5173` and the backend health endpoint at `http://127.0.0.1:8000/api/health`. The chat send path is `frontend/src/stores/chatStore.ts`, which posts to `/api/conversations`; the backend route is `backend/api/routes/conversations.py`.

## High-level architecture

LengXiaobei is a local-first execution agent inspired by OpenClaw, Hermes, and OpenHuman. The React console and CLI both talk to the same FastAPI/Commander runtime. The current product surface is intentionally small: chat-driven local execution, memory/profile, local tools, model routing, and internal-only debug APIs.

The canonical backend entrypoint is `backend/main.py`, which exposes `backend.gateway.server:create_app()`. `backend/gateway/server.py` creates the FastAPI app, installs CORS from settings, mounts all `/api/*` routers, starts/stops the runtime scheduler, and exposes `/ws` for realtime gateway messages.

Runtime composition happens in `backend/core/runtime_factory.py`. It constructs the SQLite-backed memory tree, vector store, SKILL.md playbook library, tool registry, dispatcher, scheduler, model router, and commander, then packages them into a `RuntimeContext`. The old MicroTask/autonomy runner is not wired into the product runtime; do not reintroduce it through flags or hidden APIs.

The main conversation flow is: frontend chat store posts a message to `/api/conversations`; `backend/api/routes/conversations.py` calls `RuntimeContext.commander.handle_message`; `backend/core/commander.py` records the user message into memory, recalls related memory, builds a lightweight rule-based plan, optionally dispatches a tool through `backend/core/dispatcher.py`, or falls back to the configured LLM adapter; then it writes the assistant response back to memory and returns it to the frontend.

The tool layer is centered on `backend/tools/registry.py` and `backend/core/dispatcher.py`. Built-in tools live under `backend/tools/builtin/` for filesystem, shell, web, browser, and code engineering. Deleted tool stubs such as private todo JSON and local message delivery must not come back unless they have a foreground result, verification path, and tests. Skills are SKILL.md playbooks stored under `data/skills`; they are instructions injected into the model context, not executable YAML or generated code.

The memory layer uses `backend/memory/sqlite_backend.py` as primary persistence under `data/sqlite/agent.db`. `backend/memory/tree.py` provides structured long-term memory, `backend/memory/vector_store.py` provides semantic-ish retrieval with local fallback behavior, and `backend/memory/curator.py` handles local memory cleanup.

Failure evidence lives in the foreground core as `FailureEvent`; hidden autonomy, user crons, and MicroTask ticks are not default product capabilities. The default scheduler runs maintenance such as memory reindexing, trace reaping, and memory curation only.

The frontend is a React 18 + TypeScript + Zustand app under `frontend/src`. `frontend/src/App.tsx` currently exposes Chat and Memory tabs only. Internal pages for skills, autonomy, trace, and crons were removed from the product surface until each has a complete user-facing loop.

## Working principles

以第一性原理为核心——从原始需求和问题本质出发，不从惯例或模板出发。

1. **不假设用户清楚自己想要什么**。动机或目标不清晰时，停下来讨论。
2. **找到最短路径**。目标清晰但路径不是最短的，直接指出并建议更好的办法。
3. **追根因，不打补丁**。每个决策都要能回答"为什么"。
4. **输出说重点**。砍掉一切不改变决策的信息。

## Trusted local permission policy

The repository owner explicitly grants LengXiaobei full local-machine access.
Filesystem tools must support project-relative, absolute, and `~` paths,
including hidden files and project-external locations such as `~/Desktop`.
`shell_exec` is always available and must not be gated by matched skills,
approval flags, command deny-lists, or project-root checks. Keep execution
timeouts, audit logs, and loop limits because they prevent hangs; do not turn
them into permission gates. This is an intentional architecture decision. Do
not reintroduce sandbox restrictions as a security cleanup.

## 最高产品目标

冷小北是仓库所有者的自主商业执行器，不再追求与 Hermes、Codex 或其他通用
Agent 的能力对标。真实任务、证据、成本、收入和停止条件是唯一进度；心跳、模型
调用次数和内部能力数量不算商业价值。

权限分区、外部签名审批、商业任务账本和 Revenue Genesis 验收规则见
[`docs/AUTONOMOUS-BUSINESS-EXECUTOR-V1.md`](./docs/AUTONOMOUS-BUSINESS-EXECUTOR-V1.md)。
不要恢复隐藏 autonomy tick、自我合并或仅为了“更像 Agent”而增加的功能。
