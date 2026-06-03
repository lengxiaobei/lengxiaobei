# Commander + AgentLoop 合并方案

## 问题

Commander 和 AgentLoop 各自实现了：
- 记忆召回（Commander._recall_context vs AgentLoop._recall）
- 系统提示构建（Commander._system_prompt vs AgentLoop._build_system_prompt）
- 工具执行（Dispatcher.dispatch vs AgentLoop._execute_tool）
- LLM 调用（直接 ollama_chat vs AgentLoop._call_llm）

两者通过 `_should_use_agent_loop` 判断走哪条路径，形成两个平行系统。

## 目标

Commander 成为唯一的对话处理器，内部拥有 Hermes 风格的单循环：

```
消息 → 意图路由 → [静态回复 | 多轮 LLM 循环] → 写入记忆 → 返回
```

AgentLoop 降级为工具注册器和状态机工具，不再独立处理消息。

## 合并后的结构

```
Commander
├── handle_message(text, channel)         # 唯一入口
│   ├── 写入用户消息到记忆
│   ├── 召回相关记忆
│   ├── 意图路由 (_plan)
│   ├── 静态意图 → 直接回复
│   └── LLM 意图 → 多轮循环
│       ├── 构建系统提示（含工具文档 + 记忆 + BrainHooks）
│       ├── LLM 调用
│       ├── 解析工具调用
│       ├── 执行工具（通过 Dispatcher）
│       ├── 反馈结果 → 下一轮
│       └── 最终回复
│   ├── 写入助手回复到记忆
│   └── 返回
├── _recall_context(text)                 # 统一的记忆召回
├── _build_system_prompt(recall, tools)   # 统一的系统提示
├── _parse_tool_calls(text)               # 从 AgentLoop 迁移
├── _execute_tool(name, args)             # 通过 Dispatcher
├── _phase_guidance(phase)                # 从 AgentLoop 迁移
└── register_tool(name, fn)               # 工具注册（给 BrainHooks 用）
```

## 具体步骤

### Step 1: 给 Commander 添加多轮循环能力

把 AgentLoop 的核心循环迁移到 Commander：
- `_parse_tool_calls` / `_strip_tool_tags` / `_parse_tool_args`
- `_build_system_prompt`（合并两个版本）
- `_phase_guidance`
- `_execute_tool`（通过 Dispatcher）
- `_call_llm`（通过 llm_completer）
- `_fallback_reply_from_tool_observations`
- `_tool_descriptions`
- `register_tool` / `ToolSpec`

### Step 2: 重写 handle_message

```python
async def handle_message(self, text, channel="web", session_context=""):
    # 1. 写入记忆
    self.memory.add_node(...)

    # 2. 召回
    recall = self._recall_context(text)

    # 3. 意图路由
    plan = self._plan(text, session_context)

    # 4. 静态意图
    if plan.intent in DETERMINISTIC_INTENTS:
        reply = self._deterministic_reply(plan, text, recall, session_context)
    else:
        # 5. 多轮 LLM 循环
        reply, tool_calls, iterations = await self._agent_loop(
            text, recall, channel, session_context
        )

    # 6. 写入记忆
    self.memory.add_node(content=reply, ...)
    return {...}
```

### Step 3: 简化 AgentLoop

AgentLoop 保留为：
- 工具注册容器（register_tool, tool_specs）
- 状态机工具（Phase, RunState）
- 后台任务（goal_check_loop, memory_promotion_loop）
- BrainHooks 集成点

但不再有独立的 `handle()` 方法。Commander 直接调用 AgentLoop 的工具注册和后台任务。

### Step 4: 更新 runtime_factory.py

- Commander 接收 tools, llm_completer, brain_hooks 等参数
- AgentLoop 不再接收 memory（用 Commander 的）
- 移除 `_should_use_agent_loop` 判断

### Step 5: 清理

- 删除 Commander._agent_loop_reply
- 删除 Commander._should_use_agent_loop
- 删除 Commander._should_use_claude_tools（合并到统一循环）
- 删除 Commander._claude_tool_use_reply（合并到统一循环）
- 删除 AgentLoop.handle()（被 Commander 替代）

## 关键决策

1. **记忆召回**: 用 Commander._recall_context 的实现（更简单），但支持 node_types
2. **系统提示**: 合并两个版本 — Commander 的基础提示 + AgentLoop 的工具文档和阶段指导
3. **工具执行**: 统一通过 Dispatcher（不再有 AgentLoop 的独立 tool dict）
4. **LLM 调用**: 统一通过 llm_completer（不再有 AgentLoop 的 _call_llm）
5. **阶段指导**: 保留 AgentLoop 的 DIAGNOSE/PLAN/EXECUTE/VERIFY/REFLECT 阶段提示
6. **静态意图**: 保留 Commander 的确定性路由表，不进入 LLM 循环

## 风险

1. Commander 会变大（~1200 行）— 但这是单一职责的自然结果
2. 工具执行路径变化 — 需要确保 Dispatcher 能处理所有 AgentLoop 的工具
3. BrainHooks 集成 — 需要在 Commander 的循环里正确触发

## 验证

- [ ] 所有现有测试通过
- [ ] 简单问候不进入 LLM 循环
- [ ] 代码修改请求走完整 DIAGNOSE→PLAN→EXECUTE→VERIFY→REFLECT
- [ ] 工具调用结果正确反馈给 LLM
- [ ] 记忆召回和写入正常
- [ ] BrainHooks 在工具执行后触发
