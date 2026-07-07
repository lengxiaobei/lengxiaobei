# lengxiaobei

> 一个吸收 OpenClaw、Hermes、OpenHuman 能力思想的自主进化智能体框架  
> 专为本地部署设计，支持多渠道接入、长期记忆树和自我技能进化

## 目录

- [项目概述](#项目概述)
- [设计哲学](#设计哲学)
- [整体架构](#整体架构)
- [快速开始](#快速开始)
- [后端模块详解](#后端模块详解)
- [前端模块详解](#前端模块详解)
- [数据与存储](#数据与存储)
- [开发与扩展](#开发与扩展)
- [FAQ](#faq)

## 项目概述

**lengxiaobei** 是一个面向个人和团队的自主 AI 智能体系统，旨在提供一个**本地优先、可自进化、多渠道统一**的智能助理。

### 核心特性

| 特性 | 说明 |
|------|------|
| **自主进化** | 冷小北原生闭环学习，从执行轨迹中提炼新技能 |
| **记忆树** | 冷小北原生结构化、可编辑的个人知识库 |
| **多渠道接入** | 冷小北原生网关设计，支持 WebSocket、Telegram、WhatsApp、Slack 等边界 |
| **本地优先** | 运行数据默认存储在本地 SQLite、文件系统和可选向量库中 |
| **可视化控制台** | React + TypeScript 前端，管理记忆、技能、进化过程和系统设置 |
| **工具生态** | 内置文件、Shell、Web、浏览器等工具，支持动态技能安装与审核 |
| **原生能力内核** | 把项目执行、通道运行、记忆连续性、反思和技能验证做进冷小北自身，而不是依赖下游 agent |

### 参考项目

- [OpenClaw](https://github.com/OpenClaw) - 多渠道网关与工具调度
- [Hermes](https://github.com/NousResearch/Hermes) - 技能自生成与反思引擎
- [OpenHuman](https://github.com/OpenHuman) - 记忆树结构与外部数据同步

## 设计哲学

lengxiaobei 将三个项目的核心思想吸收为自己的原生能力：

> **通道与工具提供骨架：接入 + 调度**  
> **记忆连续性提供血脉：记忆 + 数据**  
> **反思与技能提供灵魂：学习 + 进化**

整体遵循以下原则：

- **模块解耦**：Gateway、Commander、Dispatcher、Memory、Evolution、Tools 之间通过明确接口协作。
- **配置即代码**：技能、运行参数和同步边界尽量保持文件化、可审查、可回滚。
- **本地优先**：核心聊天、记忆、SKILL.md playbook 与失败反馈不依赖云服务。
- **可验证执行**：本地工具可以真实读写和运行检查；技能只作为 playbook 注入上下文，不再作为待审核 YAML 步骤执行。
- **渐进式复杂**：从基础聊天开始，逐步启用同步、浏览器自动化、向量库和进化等高级能力。
- **可选真实适配器**：Telegram、WhatsApp、Slack、Playwright Browser、Chroma 等均是可选真实适配边界；未安装依赖或未配置凭据时，系统使用本地 fallback 或返回明确错误。

## 整体架构

```mermaid
flowchart TB
    User[用户] --> Frontend[React 前端]
    User --> Channels[Telegram / WhatsApp / Slack 等]

    subgraph Backend [Python 后端]
        Gateway[Gateway<br/>FastAPI + WebSocket]
        Commander[Commander<br/>任务规划]
        Dispatcher[Dispatcher<br/>工具调度]
        Memory[MemoryTree + VectorStore + GraphStore]
        Evolution[失败学习<br/>FailureEvent + Verified Tasks]
        Tools[工具层<br/>内置工具 + SKILL.md Playbooks]
        Sync[数据同步器<br/>Sync Connectors]
    end

    Frontend --> Gateway
    Channels --> Gateway
    Gateway --> Commander
    Commander --> Dispatcher
    Dispatcher --> Tools
    Tools --> Memory
    Commander --> Memory
    Evolution --> Tools
    Sync --> Memory
```

### 技术栈

| 层次 | 技术选型 |
|------|----------|
| **后端语言** | Python 3.10+ |
| **Web 框架** | FastAPI + WebSocket |
| **数据库** | SQLite 主存储 + Chroma/FAISS 可选向量增强 |
| **任务调度** | 本地轻量调度，APScheduler 可选 |
| **LLM 集成** | Ollama / MLX / OpenAI 兼容 API |
| **前端语言** | TypeScript 5+ |
| **前端框架** | React 18 + Vite + TailwindCSS |
| **状态管理** | Zustand |

## 快速开始

### 环境要求

- macOS、Linux 或 Windows WSL2
- Python 3.10+
- Node.js 18+
- [Ollama](https://ollama.com/) 可选，用于本地模型

### 安装步骤

```bash
# 1. 克隆项目
git clone https://github.com/lengxiaobei/lengxiaobei.git
cd lengxiaobei

# 2. 配置环境变量
cp .env.example .env
# 按需编辑 .env，例如 LLM_PROVIDER、LLM_BASE_URL、LLM_API_KEY

# 3. 安装依赖
make setup

# 4. 启动后端
make backend

# 5. 启动前端（另一个终端）
make frontend

# 6. 访问控制台
open http://127.0.0.1:5173
```

后端默认地址为 `http://127.0.0.1:8000`，FastAPI 文档位于 `http://127.0.0.1:8000/docs`。

### 手动安装后端依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 可选增强：Chroma、FAISS、Playwright、APScheduler 等
pip install -e ".[dev,full]"
```

### 原生能力蓝图

OpenClaw、Hermes、OpenHuman 在本项目中是能力参照，不是必须接入的下游系统。冷小北优先把这些能力实现到自身：

| 能力线 | 目标 | 当前落点 |
|------|------|----------|
| 通道与工具运行时 | 多渠道入口、工具调度、可审计执行、项目内自修改 | Gateway、Dispatcher、Tools、audit trace |
| 失败学习与技能 playbook | 真实失败记录、分类归因、小修复任务、回归沉淀 | FailureEvent、TaskRun、TaskRunner、SKILL.md |
| 记忆连续性 | 记忆树、画像、时间线、图谱、同步连接器 | MemoryTree、VectorStore、GraphStore、Sync |

冷小北仍可扫描常见本地 agent 目录中的 `AGENTS.md`、`CLAUDE.md`、`GEMINI.md`、`SOUL.md`、`BOOTSTRAP.md` 和 `IDENTITY.md`，这只是兼容发现层，不是能力成长主线。如果额外 agent 需要直接调用，把 `data/local_agents.example.json` 复制为 `data/local_agents.json`，为它配置 `command`：

```json
{
  "agents": [
    {
      "id": "codex-local",
      "name": "Codex Local",
      "root": "~/.codex",
      "command": ["codex", "exec", "{prompt}"]
    }
  ]
}
```

也可以用 `LOCAL_AGENT_ROOTS=~/.codex,~/.openclaw,~/projects` 覆盖扫描目录。后端工具包括 `local_agent_list`、`local_agent_describe` 和 `local_agent_run`。

### Docker Compose

```bash
docker compose up -d
```

当前 Compose 配置会启动后端和 Redis，并挂载本地 `data/` 目录。前端开发服务仍可用 `make frontend` 单独启动。

## 后端模块详解

### `backend/gateway/` - 接入网关

| 文件 | 功能 | 参考 |
|------|------|------|
| `server.py` | WebSocket + HTTP 服务入口 | OpenClaw Gateway |
| `channels/base.py` | 渠道抽象基类 | - |
| `channels/websocket.py` | 前端 UI 渠道 | - |
| `channels/telegram.py` | Telegram Bot 适配边界 | python-telegram-bot |
| `channels/whatsapp.py` | WhatsApp 桥接边界 | Baileys bridge |
| `channels/slack.py` | Slack Bot 适配边界 | Slack API |

### `backend/core/` - 智能中枢

| 文件 | 功能 | 参考 |
|------|------|------|
| `commander.py` | 任务拆解、规划器、LLM 调用入口 | OpenClaw Agent Core |
| `dispatcher.py` | 工具调度、子任务分发、trace 记录 | OpenClaw Dispatcher |
| `context.py` | 会话上下文管理和短期记忆 | - |
| `runtime_factory.py` | 组装 SQLite、Memory、Tools、Evolution 等运行时依赖 | - |
| `llm/router.py` | 多 provider 模型路由、健康检查和切换 | - |
| `llm/ollama.py` | 本地 fallback 与兼容旧入口 | - |

### `backend/memory/` - 记忆系统

| 文件 | 功能 | 参考 |
|------|------|------|
| `tree.py` | 记忆树核心，支持节点 CRUD、分层路径和摘要 | OpenHuman |
| `vector_store.py` | 向量检索，默认本地 hash fallback，可选 Chroma/FAISS | OpenClaw Long-term |
| `graph_store.py` | 图谱关系存储，基于 SQLite，可选 NetworkX 扩展 | OpenClaw Knowledge |
| `sqlite_backend.py` | SQLite 主存储实现 | - |
| `sync/manager.py` | 手动导入/同步调度边界 | OpenHuman |
| `sync/cleaner.py` | HTML 到 Markdown、去噪、文本清洗 | OpenHuman |

### `backend/tools/` - 工具执行层

| 目录/文件 | 功能 | 参考 |
|-----------|------|------|
| `registry.py` | 工具注册表，管理内置工具和动态技能 | OpenClaw |
| `sandbox.py` | 安全沙箱，限制 subprocess 和资源使用 | - |
| `builtin/filesystem.py` | 文件读写和目录遍历 | OpenClaw Toolkits |
| `builtin/shell.py` | Shell 命令执行，默认偏只读 | OpenClaw |
| `builtin/web.py` | HTTP 请求和网页抓取 | OpenClaw |
| `builtin/browser.py` | 浏览器自动化，Playwright 可选 | OpenClaw |
| `skills/` | 当前 SKILL.md playbook 加载、审计和使用记录 | Hermes |

### `backend/api/` - REST API

| 路由 | 功能 |
|------|------|
| `/api/conversations` | 对话、流式回复、失败反馈和会话搜索 |
| `/api/sessions` | 会话列表、重命名、删除和历史恢复 |
| `/api/memory` | 记忆搜索、记录、整理和导入 |
| `/api/profile` | 个人偏好与长期经验 |
| `/api/llm` | 可用模型状态、健康检查和切换 |
| `/api/local-actions` | 打开/预览本地产物 |
| `/api/system/status` | 产品级系统状态 |

Internal/debug routes are only mounted when `ENABLE_INTERNAL_APIS=1`.
Unfinished wrappers for channels, evolution, MCP, and clarify are no longer
registered as HTTP APIs.

所有 API 返回 JSON，遵循 REST 风格。详细文档可访问 `http://127.0.0.1:8000/docs`。

### `backend/utils/` - 通用工具

| 文件 | 功能 |
|------|------|
| `logger.py` | 结构化日志 |
| `token_counter.py` | Token 计数与文本压缩辅助 |
| `markdown_utils.py` | Markdown 处理工具 |
| `task_queue.py` | 后台任务队列，用于同步、学习等任务 |

## 前端模块详解

### 页面结构

| 页面 | 路由 | 功能 |
|------|------|------|
| `ChatPage` | `/` | 主聊天界面，支持多渠道会话 |
| `MemoryPage` | `/memory` | 记忆树可视化和节点编辑 |
| `SkillsPage` | `/skills` | SKILL.md 技能列表和编辑 |
| `AutonomyPage` | `/autonomy` | 自治目标、影响指标和暂停状态 |
| `MicroTasksPage` | `/microtasks` | 微任务和用户定时任务 |
| `TracePage` | `/trace` | 工具调用轨迹和调试记录 |

### 核心组件

| 组件 | 功能 |
|------|------|
| `MessageList` | 对话消息、重试、编辑、复制和工具卡片 |
| `InputArea` | 文本输入、发送和输入法处理 |
| `ToolCallCard` | 工具调用摘要与展开详情 |
| `MarkdownText` | 轻量 Markdown 渲染 |
| `CronsPanel` | 用户定时任务列表和控制 |

### 状态管理

```text
frontend/src/stores/chatStore.ts       # 对话消息、当前会话
frontend/src/stores/memoryStore.ts     # 记忆树节点、展开状态
frontend/src/stores/autonomyStore.ts   # 自治目标和状态
frontend/src/stores/systemStore.ts     # 连接状态、系统资源
```

### WebSocket 通信

前端通过 WebSocket 接收：

- 实时对话流
- Agent 思考过程事件
- 工具调用和执行结果
- 进化引擎日志
- 系统通知

## 数据与存储

所有运行时数据位于 `data/` 目录，默认完全本地化，可直接备份。

```text
data/
├── sqlite/agent.db        # 主数据库
├── chroma/                # 可选向量数据库持久化
├── skills/                # SKILL.md playbook 与使用审计
├── logs/                  # 应用日志
└── uploads/               # 用户上传附件
```

### 数据库核心表

| 表名 | 说明 |
|------|------|
| `conversations` | 多渠道对话记录 |
| `memory_nodes` | 记忆树节点、摘要、路径、嵌入和元数据 |
| `agent_runs` / `agent_steps` / `tool_calls` | 执行轨迹和工具调用证据 |
| `graph_edges` | 记忆图谱关系 |
| `user_profile` | 用户画像键值对 |
| `sync_status` | 外部服务同步状态 |

详细字段参见 [docs/schema.md](docs/schema.md)。

## 开发与扩展

### 添加新的消息渠道

1. 继承 `backend/gateway/channels/base.py` 中的 `BaseChannel`。
2. 实现发送和接收方法。
3. 在 Gateway 或运行时装配处注册。

```python
class DiscordChannel(BaseChannel):
    async def send_message(self, text: str, **kwargs):
        # 调用 Discord API
        ...
```

### 创建内置工具

在 `backend/tools/builtin/` 下新建工具模块，实现清晰的 async 执行入口，并在 `backend/tools/registry.py` 中注册。

```python
async def execute(expression: str) -> str:
    # 示例仅用于说明；真实工具不要直接 eval 未信任输入。
    return str(expression)
```

### 新增数据同步连接器

1. 实现一个拥有 `fetch_updates(last_sync)` 方法的连接器对象。
2. 返回文本或结构化记录，由 `backend/memory/sync/manager.py` 清洗并写入记忆。
3. 在运行时通过 `SyncManager.register(name, connector)` 注册。

### 自定义 SKILL.md playbook

在 `data/skills/<name>/SKILL.md` 中维护 playbook。运行时会按用户请求匹配相关 playbook，并把内容注入模型上下文；它不是可执行 YAML，不再经过旧的 `pending` 审核/SkillEditor 流程。

## FAQ

**Q: 必须使用 Ollama 吗？**
A: 不必须。系统支持 Ollama、MLX 边界和 OpenAI 兼容 API。配置 `.env` 中的 `LLM_PROVIDER`、`LLM_BASE_URL`、`LLM_API_KEY` 即可。

**Q: 记忆树与向量库的关系是什么？**
A: 记忆树负责结构化、可编辑的长期记忆；向量库负责语义检索。未启用 Chroma/FAISS 时，系统使用本地 hash 向量 fallback，保证基础检索链路可运行。

**Q: 技能还会自动生成并执行吗？**
A: 不会。旧的 SkillGen/SkillStore/YAML 技能执行链路已经移除。现在技能是 SKILL.md playbook，只提供操作策略；真实改动必须通过工具执行、验证和回归记录闭环。

**Q: 可以完全离线运行吗？**
A: 可以。使用 Ollama 或本地 MLX 模型，并关闭外部同步服务。核心聊天、记忆、SKILL.md playbook 和本地工具均可离线工作。

**Q: 未安装 Playwright 或 Chroma 会怎样？**
A: Playwright Browser 和 Chroma 都是可选真实适配器。未安装时，浏览器工具会返回明确错误或 fallback 提示；向量检索会退回本地实现。

**Q: 如何备份数据？**
A: 复制 `data/` 目录即可。恢复时替换该目录并重启后端。
