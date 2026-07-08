# lengxiaobei

冷小北是一个本地优先的 AI 工作助手。当前核心只保留三件事：

- 聊天入口：接收任务、调用工具、返回可用结果。
- 本地执行：读写文件、运行检查、打开/预览本地产物。
- 长期记忆：保存会话、搜索记忆、维护用户画像。

不在核心里的旧入口不要加回默认产品面：Autonomy 面板、MicroTasks 面板、Skills 编辑页、Trace 页面、Cron API、多渠道外壳、旧 SkillGen/SkillStore、自我报告式进化循环。

## 快速开始

```bash
make setup
make dev
```

后端默认地址：`http://127.0.0.1:8000`

前端默认地址：`http://127.0.0.1:5173`

`make dev` 会启动前后端并等待 `/api/health` 和前端页面可访问；日志写到
`data/logs/dev-backend.log` 和 `data/logs/dev-frontend.log`。停止由它启动的进程：

```bash
make dev-stop
```

CLI 单轮调试：

```bash
python -m backend.cli "检查项目状态，告诉我最需要先修什么"
```

## 核心架构

```text
用户
-> frontend/src/pages/ChatPage.tsx
-> backend/gateway/server.py
-> backend/core/commander.py
-> backend/core/task_interpreter.py / backend/core/task_run.py
-> backend/core/bounded_execution.py 或 LLM tool loop
-> backend/tools/registry.py
-> backend/memory/sqlite_backend.py
-> TaskRun / 会话 / 记忆
```

## 默认 API

默认产品服务只挂这些路由：

- `/api/conversations`
- `/api/sessions`
- `/api/memory`
- `/api/llm`
- `/api/local-actions`
- `/api/profile`
- `/api/system/status`
- `/api/health`

已移除默认 HTTP 表面的旧入口：

- `/api/autonomy/v2`
- `/api/skills`
- `/api/trace`
- `/api/crons`
- `/api/system/tools/*`
- `/api/system/scheduler`

底层测试和内部库可以继续保护真实失败路径，但不要把这些调试控制面重新暴露成普通产品功能。

## 代码边界

保留：

- `backend/gateway/server.py`
- `backend/api/routes/conversations.py`
- `backend/api/routes/sessions.py`
- `backend/api/routes/memory.py`
- `backend/api/routes/local_actions.py`
- `backend/api/routes/llm_router.py`
- `backend/api/routes/profile.py`
- `backend/api/routes/system.py`
- `backend/core/*` 的任务规划、执行、格式化、LLM 路由和本地产物逻辑
- `backend/tools/*` 的真实工具
- `backend/memory/*` 的会话、记忆、画像和 trace 存储
- `backend/skills/*` 的 SKILL.md playbook 加载器
- `frontend/src/pages/ChatPage.tsx`
- `frontend/src/pages/MemoryPage.tsx`
- `frontend/src/components/Chat/*`
- `frontend/src/stores/chatStore.ts`
- `frontend/src/stores/memoryStore.ts`
- `frontend/src/stores/systemStore.ts`

谨慎处理：

- `FailureEvent` 是当前失败沉淀边界；不要恢复已删除的 `backend/autonomy/*`、MicroTask runner 或隐藏 tick。
- `data/` 是运行态数据，不属于代码瘦身对象；数据库不要为了降行数删除。
- `frontend/src/components/Chat/MessageList.tsx` 和 `frontend/src/stores/chatStore.ts` 这类高频文件要小步改、先读上下文再动。

## 验证

```bash
make acceptance
python3 scripts/check_project_layout.py
python3 scripts/check_python_syntax.py backend scripts
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests -q
npm run build --prefix frontend
```

`make acceptance` 是产品验收门，按真实使用场景跑启动、会话隔离、普通回复、
本地执行、浏览器/本地产物交付、失败沉淀六组检查。后续重构优先让这六组保持
可用，再谈删减或拆分。

快速后端检查：

```bash
make check
make test
```

## 数据

运行态数据在 `data/`：

```text
data/sqlite/agent.db     # 主 SQLite 数据库
data/chroma/             # 可选向量库
data/skills/             # SKILL.md playbook
data/uploads/            # 用户上传
```

这些文件默认被 `.gitignore` 排除。需要备份时复制 `data/`，需要清理代码时不要误删用户数据。

## 清理原则

- 用户能直接用到、且能形成 TaskRun/证据/结果的留下。
- 只会暴露内部名词的页面和 HTTP route 删除。
- 新增静态 intent 前，先确认有没有完整 executor、验证和失败反馈路径。
- 文档必须描述当前真实系统，不能替旧能力留入口。
