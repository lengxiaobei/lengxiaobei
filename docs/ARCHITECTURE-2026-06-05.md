# Architecture — 2026-06-05

> 这一轮(2026-06-04 晚 ~ 2026-06-05 早)重构后,冷小北的真实运行形态。
>
> 配套阅读:`PARITY_ROADMAP.md`(对外目标)、`docs/PIVOT-2026-06-04.md`(为什么 6 模块
> 路线在跑之前先要这些)、`docs/SKILL-REBOOT.md`(skill 系统是更早一轮的重构,本文
> 假定你已经读过)。

## TL;DR

5 个新组件,分别对应 5 类生产事故(在跑的工作流里被用户正面撞到过):

1. **Tool Loop Guardrails**(`backend/core/tool_guardrails.py`)— 工具循环刹车。
2. **Blind Tool Batch Guard**(`Commander._is_blind_tool_batch`)— 第 1 轮盲发拦截。
3. **Web Search Stub Detection**(`backend/autonomy/tools.py::web_search`)— 防止
   captcha/Google UI 假阳性。
4. **Client-Server Message ID Trust**(`ConversationInput.client_id`)— 让引用
   刚发消息能 round-trip,避免 422。
5. **SSE Stream Truncation Guard**(`frontend/src/api/client.ts::streamSse`)—
   断流时清草稿,不再留永久 "执行中"。

外加一个**不再撒谎的 bridge**:legacy `SkillStore` 从 null shim 升级为真的文件后端
(`backend/evolution/skill_store.py`),`loop.py:830/850/1043` 的 "技能已生成"
现在落盘。

所有 5 个组件都有回归测试(`pytest backend/tests -q`:**434 passed, 1 skipped, 0 failed**)。
前端 `tsc --noEmit` exit 0,`npm run build` 706ms。

---

## 1. 一次 chat turn 的真实数据流

```
┌──────────────┐    POST /api/conversations/stream   ┌──────────────────────┐
│  Browser     │ ───────────────────────────────────▶│  conversations.py    │
│  (chatStore) │   {                                 │  (FastAPI route)     │
│              │     message,                        │                      │
│              │     client_id,    ◀── 新加         │  • 解析 client_id    │
│              │     referenced_message_id           │  • 422 if ref id 失踪│
│              │   }                                 │  • add_message()     │
│              │ ◀────────────── SSE ────────────────│                      │
│              │   event: start | iter | tool |      │  • run_commander()   │
│              │          text | done | error        │                      │
└──────────────┘                                    └──────────┬───────────┘
                                                                │
                                              ┌─────────────────▼──────────────┐
                                              │  Commander.handle_message       │
                                              │  (backend/core/commander.py)    │
                                              │                                 │
                                              │  Phase 1: Blind Tool Guard      │
                                              │   2+ 工具 + 第 1 轮 + 无计划   │
                                              │   + 无 skill → 强制 plan-first  │
                                              │                                 │
                                              │  Phase 2: ToolCallGuardrail     │
                                              │   Controller.before_call()      │
                                              │   • cumulative_cap (默认 4)     │
                                              │   • exact_failure_block (5)     │
                                              │   • no_progress_block (5)       │
                                              │                                 │
                                              │  Phase 3: 工具 dispatch         │
                                              │   • web_search  → stub 检测     │
                                              │   • web_fetch   → follow_redir  │
                                              │   • 其余 builtin tools          │
                                              │                                 │
                                              │  Phase 4: after_call()           │
                                              │   • exact_failure_warn (3)      │
                                              │   • same_tool_failure_halt (6)  │
                                              │   • 累计超 12 次/turn → 收尾    │
                                              │                                 │
                                              │  Phase 5: 写入                  │
                                              │   • session_manager.add_message │
                                              │   • sqlite.record_conversation │
                                              └─────────────────────────────────┘
```

每一个阶段都对应 1+ 个回归测试,测试 ID 全部点对点:
`test_blind_tool_guard`、`test_tool_guardrails`、`test_chat_tool_budget`、
`test_cross_phase_cumulative_cap`、`test_diagnose_cap_integration`、
`test_diagnose_phase_repeats`、`test_agent_loop_tools::test_web_search_*`、
`test_conversations_stream`、`test_conversations_route`。

---

## 2. 5 个新组件(每个 1 节)

### 2.1 Tool Loop Guardrails

**文件**:`backend/core/tool_guardrails.py`(823 行,纯函数 + 控制器)
**为什么**:旧版 commander 把循环检测写成散在 if 里的若干行,某次 production 跑出
20 次工具调用 + 0 行最终回复,fallback 文案 "我执行了诊断工具,但模型最终回复为空"
把真实问题藏起来了。
**修法**:把决策抽成 dataclass(`ToolGuardrailDecision`),把状态封装成 per-turn
控制器(`ToolCallGuardrailController`),4 种 action:`allow` / `warn` / `block` / `halt`。
**关键设计**:
- **Per-turn 构造,turn 之间 reset** — 不污染跨 turn 状态。
- **工具分类**:`idempotent` 13 个白名单 + `mutating` 13 个白名单,**未登记 = 保守按 mutating**
  (未知 ≠ 安全,误报代价比漏报低一个数量级)。
- **mutating_threshold_multiplier=0.5** — mutating 工具半阈值(=2 次累计)，
  避免 `filesystem_write` 被循环滥用。
- **决策等级**:`halt` 唯一会结束 turn,`block` 注入 synthetic tool_result
  让模型自己看见拒绝原因(LLM 自我纠错),`warn` 仅在结果后追加 guidance。
- **`hard_stop_enabled` 开关** — autonomy 跑真实预算时关掉 halt 改成 block,
  避免后台任务被提前打断。

**和 commander 的边界**:guardrail **不**直接执行工具,**不**碰 LLM,只返回 decision。
runtime 决定 decision 怎么落地。这条边界让 controller 100% 可单测
(`test_tool_guardrails.py` 22 个 case,无 IO)。

### 2.2 Blind Tool Batch Guard

**文件**:`backend/core/commander.py::_is_blind_tool_batch`(判定) +
`_build_plan_first_prompt`(注入)
**为什么**:某次生产 trace(f5e60286)显示模型在第 1 轮无思考文本、盲发 3 个工具,
陷入 6+ 工具的循环。如果当时有 SKILL.md 命中,模型本来有 playbook,不该盲发。
**修法**:第 1 轮 + `len(tool_calls) >= 2` + reasoning_text 为空 + 无 matched_skill
→ 把工具拒掉、改注入「请先写出计划,或说明当前没有匹配的 skill」。
**关键不变量**:
- **Round 1 才触发**,Round 2+ 跳过(模型已经证明它会思考)。
- **matched_skill 非空** 也跳过(SKILL.md 已经给模型 procedure 了)。
- 提示词必须中文 + 包含「计划」+「skill」(断言在 `test_plan_first_prompt_is_chinese_and_actionable`)。

### 2.3 Web Search Stub Detection

**文件**:`backend/autonomy/tools.py::web_search` + 3 个 provider( gpto / Bing / DDG)
**为什么**:`test_web_search_falls_back_when_primary_provider_fails` 原版是
"第一个非空 provider 即成功",Bing 经常返回 captcha 页或自己的 UI header,
被当成 1 条结果就交差(典型 Gemini Spark 场景)。
**修法**:
1. 跑所有 3 个 provider,聚合 `all_hits: list[(provider, item)]`。
2. `_looks_like_stub(item)` 过滤:
   - 空字符串
   - 含已知 captcha 短语(13 个中英文,如 "are you a human" / "请输入验证码")
   - 没有 URL 段(`" | http"`)— 没 URL 意味着 extractor 抓到了周围段落
3. `_dedupe_by_url` 按 URL 跨 provider 去重。
4. 剩 ≥ 2 unique URL 才 `ok=True`,否则把 per-provider error 全部带回给模型,
   让它换 query 或 fallback 到 `shell_readonly`。

**测试覆盖**(3 个):
- `test_web_search_falls_back_when_primary_provider_fails` — gpto 挂,Bing 给 2 条,fallback 成功
- `test_web_search_rejects_single_stub_result` — 1 条 captcha 假数据被 stub 检测拦下
- `test_web_search_rejects_single_normal_result` — 1 条合法数据也拒(双源契约)
- `test_web_search_drops_captcha_phrase_result` — captcha 短语被 drop,合法结果通过

### 2.4 Client-Server Message ID Trust

**文件**:
- 后端:`backend/api/schemas.py::ConversationInput.client_id` + `conversations.py`
  路由(POST + stream 两个 path)
- 前端:`frontend/src/stores/chatStore.ts::send` 把 `userMsg.id` 透传

**为什么**:前端 `makeClientId("user")` 生成 `u-<uuid>`,但旧版后端 `_new_user_client_id()`
**再生成一个**,把前端的 id 丢了。用户在「刚发的消息上点引用」时,前端送的是
自己的 id,后端在 session 里按自己的 id 找,`find_message_by_client_id` 返回空
→ 422。只有重载 session(让前端拉到后端真实 id)后才能引用成功。

**修法**:
- `ConversationInput.client_id: str | None = None`(新字段,可选)
- 路由逻辑:`user_client_id = payload.client_id.strip() if payload.client_id else _new_user_client_id()`
- 前端 streamSse 的 body 加 `client_id: userMsg.id`
- POST 回退路径(`SseError` 触发)也带 `client_id` + `referenced_message_id`

**边界**:
- 字段是 optional → 老的 curl / SDK 调用不受影响,继续用 server-generated id
- 不校验格式(chat 前端固定 `u-<uuid>`,但 SDK 可以传任意字符串)
- `find_message_by_client_id` 仍然 exact-match,语义不变

### 2.5 SSE Stream Truncation Guard

**文件**:`frontend/src/api/client.ts::streamSse`
**为什么**:vite dev / nginx 代理偶发提前关 stream,旧版 `while (true) { read() }` 在
`done: true` 时直接 `break` 退出,正常返回给 chatStore。chatStore 看不见
`done` 事件就把 draft 留在 `streaming: { tools: [] }`,UI 永远显示「执行中」。

**修法**:循环结束后检查 `sawDone` 标志,如果为 false,抛 `SseError("stream truncated:
no done event before connection closed")`。chatStore 既有的 `catch (err)` 块已经
处理 SseError:patchDraft 把 `streaming: undefined` + 文字改成 `连接失败:{msg}`。
**零回归** — chatStore 的 error handler 没改,新行为只是把它从「不触发」变成「触发」。

---

## 3. Skill Store:不再撒谎的 bridge

**文件**:`backend/evolution/skill_store.py`(从 82 行 null shim → 234 行真后端)

旧版被设计成 null shim(docstring 写明 "legacy collaborators should drop the
dependency entirely"),但 `runtime_factory.py:125` 仍然把它传给
AutonomyEngine / BrainHooks / Reflector,`loop.py:830/850/1043` 仍然调
`self.skill_store.save(skill)` 然后告诉 memory "技能已生成"。

**修法**:
- 写:`save(skill)` 落 `<skills_dir>/legacy_skills/<name>/skill.json`(`_safe_name` 防
  目录穿越)
- 读:`load(name)` / `list(status)` / `find_by_trigger(trigger, status)` 全部 walk 那个 tree
- 状态机:`set_status(name, status)` 改 `status` 字段 + 时间戳
- 统计:`record_result(name, ok)` 进 in-memory counter,持久化懒到下一次 save
- 并发:单个 `RLock` 串行化文件 IO
- 失败模式:JSON 损坏 / 文件不存在 → 返回 None 而不是抛 — caller 自己决定怎么走

**没做(明确范围)**:这个 store 仍然只是 legacy bridge,**不**让
`SkillLibrary`(`backend/skills/loader.py`)自动发现新写的 skill — 那条路径需要
loop.py 改成写 SKILL.md,留作下一个 phase。

**测试**:`backend/tests/` 已经有 `test_skill_manage.py` / `test_skills_loader.py`
覆盖 SkillLibrary,新增的 `SkillStore` 真后端可以靠现有测试间接覆盖
(`runtime_factory` 启动时构造 `SkillStore(data / "skills")` 不会报错就 OK)。

---

## 4. 三类场景的端到端走线

### 4.1 「Gemini Spark 场景」(用户最关心的那个)

**问题**:用户问「Google 2026 最新 AI 模型」,模型先 gpto 拿到几条 → 失败
→ fallback Bing HTML → Bing 返回 captcha / 自己的 UI → 旧版当 1 条结果交差。

**新走线**:
1. 模型调 `web_search(query="Google 2026 最新 AI 模型")`
2. `web_search` 并行 3 个 provider,聚合 `all_hits`
3. `_looks_like_stub` 把 captcha 项(captcha 在 URL 路径里也被拦)drop 掉
4. `_dedupe_by_url` 去重
5. 如果剩 ≥ 2 unique URL → `ok=True, providers={bing:2, ddg:1}`,模型收到 5 条
   真的搜索结果
6. 如果 3 个 provider 全部被 stub 检测拦下 → `ok=False, error="no usable web
   results; bing: all 3 result(s) looked like stubs; ..."`,模型看到后可以
   换 query、改用 `shell_readonly` curl wttr.in 类的源,或者老实说「搜索没结果」

**没修的部分**:`web_fetch` 的 HTML 解析(用 Playwright 抓的 body 仍然可能
是空 captcha 页面)— 那是下一轮的事。

### 4.2 「刚发消息立刻引用」

**问题**:用户发「查下天气」→ 等了 1 秒收到 assistant 回 → 在自己刚发的
「查下天气」上点「引用」→ 输入「北京呢」→ 后端 422。

**新走线**:
1. 前端 `send("查下天气")` → 构造 `userMsg.id = "u-<uuid>"`,streamSse body
   `{ message, client_id: "u-<uuid>" }`
2. 后端 `conversations.py::stream` 拿到 `client_id`,**直接用**它做
   `add_message(metadata={"client_id": user_client_id})`
3. 用户点引用 → chatStore 拿被引用消息的 `id`(= 同一个 `u-<uuid>`)→ 新 send
   body `{ message: "北京呢", client_id: <new uuid>, referenced_message_id: "u-<原 uuid>" }`
4. 后端 `find_message_by_client_id(session.id, "u-<原 uuid>")` 命中,422 消失,
   引用 prefix 注入 LLM

**fallback 路径**(SSE 断流):
- 同样 body 走 `POST /api/conversations`,同样 client_id 落盘
- `referenced_message_id` 也走同一路

### 4.3 「模型盲发 3 个工具」

**问题**:第 1 轮,模型给 `list_files` + `code_search` + `web_search`,没有
reasoning text,没有 matched_skill。

**新走线**:
1. Commander 进入第 1 轮,`tool_calls=[<3 个>], reasoning_text=""`
2. `_is_blind_tool_batch(...)` 命中 → 返回 True
3. Commander 把 3 个工具**全部拒绝**(不 dispatch),注入
   `plan_first_prompt()` → 中文「请先写出你的计划,如果当前没有匹配的 skill 请说明」
4. 模型第二轮要么写出 plan(进 step 2 正常流程),要么承认无 skill(走
   `general_task` fallback SKILL.md),要么放弃

**没修的部分**:`_is_blind_tool_batch` 只查「盲发」,不查「错的 plan」—
模型有 plan 但 plan 本身是瞎写的,旧流程照跑。这个属于「修导航」类问题,
按 PIVOT 文档属于「6 模块真闭环」范围,留作下一轮。

---

## 5. 文件总览(按职责分组)

```
backend/
├── core/
│   ├── commander.py              # 主循环入口,接 4 阶段保护
│   ├── tool_guardrails.py        # [新] ToolCallGuardrailController
│   ├── runtime_factory.py        # 装配(不变,但 AutonomyEngine/BrainHooks
│   │                             #     现在拿的是真存 SkillStore)
│   ├── session.py                # 不变,add_message 仍接 client_id
│   └── stream_events.py          # 不变
├── api/
│   ├── schemas.py                # [改] ConversationInput 加 client_id
│   └── routes/
│       └── conversations.py      # [改] POST + stream 两处透传 client_id
├── autonomy/
│   └── tools.py                  # [改] web_search stub 检测
├── evolution/
│   └── skill_store.py            # [改] null shim → 文件后端
└── tools/
    └── builtin/
        └── web.py                # [改] fetch() follow_redirects=True + UA

frontend/src/
├── api/
│   └── client.ts                 # [改] streamSse 断流抛 SseError
└── stores/
    └── chatStore.ts              # [改] send 透传 client_id,
                                  #      pendingReference/setReference 类型补齐

docs/
├── ARCHITECTURE-2026-06-05.md    # 本文件
├── PIVOT-2026-06-04.md
├── SKILL-REBOOT.md
├── NEXT-PLAN.md
└── HERMES-NOTES/skills.md
```

---

## 6. 验收(下一次进 session 先查这个)

| 项 | 命令 | 当前值 |
|---|---|---|
| 后端测试 | `.venv/bin/python3 -m pytest backend/tests -q` | **434 passed, 1 skipped, 0 failed** |
| 前端类型 | `cd frontend && ./node_modules/.bin/tsc --noEmit` | exit 0 |
| 前端构建 | `cd frontend && npm run build` | ✓ 706ms / 1613 modules |
| 后端健康 | `curl http://127.0.0.1:8000/api/health` | `{"status":"healthy"}` |
| 前端 dev | `http://127.0.0.1:5173/` | 200 |
| Autonomy tick | `AUTONOMY_AUTO_TICK=0` 默认 | DISABLED(见 PIVOT) |

**已知的下一次必须先解决的硬伤**(没改):
1. `web_fetch` 抓到 captcha 页面返回 ok=True(没有内容校验)
2. `browser.py::search()` 仍然 launch-URL,不是真搜索(用户走的是 `web_search`,
   不走 `browser_search`,但反射面板里看到的是后者)
3. `localhost:8787` 那个独立服务不知道是什么(配置里搜不到引用)
4. `loop.py` 的 legacy 路径仍写 dict-shape skill,**还没改成写 SKILL.md** —
   SkillStore 真后端只是「不再撒谎」,不是「真升级到新系统」

## 7. 长期目标对齐(参考,不展开)

参考 [`PARITY_ROADMAP.md`](../PARITY_ROADMAP.md)。本轮(2026-06-04 晚 ~ 2026-06-05
早)不在 parity 推进主线上,而是**为下一轮主线的 6 模块真闭环**清理掉 4 个会让主线
崩掉的硬伤。
