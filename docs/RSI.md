# RSI — Recursive Self-Improvement Plan

> 让冷小北把"真实失败"转成"可验证的小改进任务"。不玄学，不大而全，不乱改全仓。

## 总原则

把真实失败转成可验证的小改进任务。**每一次自改都必须有触发证据 + 验收指标**；没验证就不算完成；连续没产出就 stalled；不写自我报告交差。

```
Observe  观察失败 / 低效 / 用户抱怨 / 测试失败
Diagnose 归因到具体模块 / 文件 / 行为
Patch    生成小补丁或任务
Verify   跑测试 / 浏览器 / 真实对话复现
Commit   记录证据，可选提交
Learn    写入记忆 / 规则 / 回归测试
```

## 阶段 0：冻结扩张

立刻执行：

- 不新增面板。
- 不新增 skill 系统分支。
- 不新增自动测试生成器。
- 不新增自动 commit。
- 不做大规模 autonomy 重写。
- `steer / thinking card / token cost / TPS` 没真实数据源就隐藏。

**验收**：`make check` 干净 + `pytest backend/tests -q` 全绿。

## 阶段 1：砍掉误导入口

让 UI = 真实能力。

- 前端只显示可用模型。
- 隐藏未实现的 `steer`（UI 显示"soon"就属于误导）。
- 删除/隐藏无入口、无测试、无真实路径的半成品页面。
- 清理旧 skill / legacy skill 双轨，只保留一条主加载路径。
- 删除无引用 sync connector，或标为 legacy，不让它们污染主路径。
- Autonomy 里只保留能产生代码/测试/验证结果的目标。

**验收**：用户看到的按钮 = 后端真实支持的能力。

## 阶段 2：FailureEvent

冷小北自己"看见失败"。

**状态：最小实现已接通。**

- `backend/autonomy/failure_event.py` 提供 append-only JSONL journal。
- `/api/conversations/failure-events` 接收用户侧失败反馈。
- 聊天消息操作区已接入"没动手 / 答非所问"两个反馈入口。
- `regenerate`、`edit-and-resend`、`cancel/interrupt` 已自动记录失败事件。
- `backend/tests/test_failure_event.py` 和 conversation route 测试覆盖 journal 与 API。

新增 `backend/autonomy/failure_event.py`，事件结构：

```json
{
  "id": "fail_...",
  "source": "user_cancel | regenerate | edit_resend | bad_answer | didnt_act | tool_error | no_tool_call | stream_error",
  "session_id": "...",
  "message_id": "...",
  "user_signal": "...",
  "assistant_text": "...",
  "suspected_area": "commander | model_router | tool | frontend | autonomy | memory",
  "severity": "low | medium | high",
  "created_at": 1234567890,
  "resolved_at": null
}
```

> **Why `didnt_act` as its own source** (我加的补充)：
> LLM 口头说"我来做/我搜"但没 tool call 是**最常见的真实失败**。
> 跟 `bad_answer`（跑了但答错）必须分开，否则分类器阶段会失去精度。

持久化到 `data/failure_events.jsonl`（append-only，最简单正确的存储）。

**触发点**：

- 用户点 cancel。
- 用户点 regenerate。
- 用户 edit-and-resend。
- 用户点"答非所问 / 没动手"。
- 工具失败。
- 模型说"让我查 / 我来处理"但没有 tool call。
- stream 断开。

**验收**：`pytest backend/tests/test_failure_event.py -q` 全绿。

## 阶段 3：FailureClassifier

失败不能只记流水账，要归类。规则式，**不用 LLM**——10 个有限类：

**状态：规则式最小实现已接通。**

- `classify_failure_event()` 输出 bounded taxonomy。
- `user_cancel` 被记录但不生成修复任务。
- `model_unavailable`、`no_tool_call`、`stream_broken`、`tool_error` 等会归到固定 owner。
- `FailureEventSource` 会把 actionable failure event 转成 MicroTask 候选。

```
no_tool_call        — assistant 承诺 tool 但没调
wrong_answer        — 调了但结论错
wrong_doc           — 调了但读错了文件
model_unavailable   — 401/403/429/网络挂
tool_denied         — 沙箱/白名单拒
tool_error          — tool 抛了
stream_broken       — SSE 收到一半断
ui_misleading       — 前端有按钮但后端没真支持
autonomy_stalled    — autonomy N 次尝试无产物
memory_miss         — 召回了错的/没召回
```

**输入**：`FailureEvent`
**输出**：

```json
{
  "failure_id": "...",
  "class": "no_tool_call",
  "suspected_owner": "backend/core/commander.py",
  "confidence": 0.82,
  "reason": "assistant promised to search but no tool call was emitted"
}
```

**验收**：

- "让我搜但没搜" → `no_tool_call`
- "模型没 key 但前端显示" → `model_unavailable`
- 点了 cancel → `user_cancel`（不归"失败"）
- 普通对话**不生成** failure event

## 阶段 4：ImprovementTask

失败自动变成"小改进任务"，**不是大重构**。

**状态：先复用 MicroTask 队列，不另建一套任务表。**

- `failure_event` 是 MicroTask source type，优先级高于普通 manual/reflection。
- 任务带固定 owner、最小 verification command、`max_attempts=2`。
- 同类失败通过 deterministic MicroTask id 去重。
- 同类失败会聚合 `failure_ids` 和 `linked_failure_count`；这些字段不参与 task id hash，避免每新增一次反馈就生成新任务。
- patch prompt 会显式看到 `acceptance`；`failure_event` 任务会强制提示优先补 focused regression/smoke。

不另建 `backend/autonomy/improvement_task.py`。当前映射为：

```json
{
  "source_type": "failure_event",
  "target_file": "backend/core/commander.py",
  "verifiable_by": "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_unfulfilled_intent_guard.py -q",
  "acceptance": "add or update a focused regression, then make the verification command pass",
  "error_message": "no_tool_call:backend/core/commander.py\nfailure_ids=fail_a,fail_b\nlinked_failure_count=2\nregression_required=1",
  "status": "pending",
  "max_attempts": 2
}
```

> **Why `linked_failure_count`** (我加的补充)：
> 防止 autonomy 闷头修一个正在过时的 failure class。每 N 小时重算"这个 task 对应的 failure class 现在的真实出现频次"。频次暴涨时标 stale，重启诊断。

**硬规则**：

- 1 actionable failure class → 1 deduped MicroTask candidate
- 1 task → 1 owner file first（**或 explicit justification**）
- **没有 verification command 不允许 `in_progress`**
- 这一步**只生成任务**，不自动改代码

## 阶段 5：Verifier

**状态：先复用 TaskRunner verifier，不另建 verifier.py。**

- `TaskRunner` 跑 `MicroTask.verifiable_by`。
- `passed` → `pending_review`，同时写 `data/autonomy/failure_task_outcomes.jsonl`，`resolution_status=verified`。
- `reverted` → 写 `resolution_status=attempt_failed`。
- `quarantined/error` → 写 `resolution_status=stalled`。
- outcome journal 记录 failure class、linked failure ids/count、owner、verification、test status、branch/sha 摘要。
- `/api/autonomy/v2/failure-learning` 汇总每类 failure 的 `covered/open/regressed/stalled` 状态。
- 已验证后再次出现未覆盖 failure id，会标记为 `regressed`，供后续重新诊断。
- `FailureEventSource` 会使用 learning summary 做入队门控：
  - `covered`：不再入队，标记 `already_covered`
  - `stalled`：不再盲目重试，标记 `requires_split_or_manual_review`
  - `regressed`：不再沿用旧修复任务，标记 `requires_rediagnosis`
  - `partially_covered`：只用未覆盖的 failure ids 生成任务

**验收**：没有验证结果，不允许标 `completed`。

## 阶段 6：接入 Autonomy

规则：

- autonomy **不再**凭空"优化系统"
- autonomy **只能**处理 pending improvement task
- 旧的 `autonomy/loop.py` 标 deprecated（保留只读，新版入口指向 tasks）

**stalled 规则**：

```
最近 3 attempts 内：
- 没有产品代码变化  AND
- 没有测试变化  AND
- verification 没改善
=> 标 stalled，停止消耗 daily budget
```

这一步可以**砍掉大量"写报告型目标"**。

## 阶段 7：前端最小入口

用户能把不满变成信号。

**assistant message 操作区加**：

```
没动手 / 答非所问
```

点击后写 failure event：

```json
{
  "source": "bad_answer | didnt_act",
  "message_id": "...",
  "assistant_text": "...",
  "user_signal": "bad_answer_button"
}
```

**Trace 页加过滤**：`Failures`，能看：

- failure event
- 分类后的 class
- 关联的 improvement task
- verification 结果

## 阶段 8：允许 self-patch，受纪律约束

**前置 unlock gate**（我加的补充，spec 里没写但没它 Phase 8 永远停着或一次性打开）：

```
7 个连续 day 至少每天 1 个 failure journal entry 被 verified
+ 最近 7 天没有任何 stalled task 没被人工 review
=> 允许 self-patch
```

**允许条件**：

- failure event 已分类
- improvement task 已生成
- scope ≤ 3 文件
- verification command 存在
- 不在高风险文件清单（见下）

**禁止默认自动做**：

- 自动 commit
- 自动删大量文件
- 自动改 `.env` / `backend/config.py` / `*migration*` / `*schema*` / `data/` 写路径
- 自动改云资源
- 自动一次修多个 failure class
- autonomy 写自我报告

## 建议 commit 顺序

```
1. cleanup: hide misleading experimental surfaces
2. feat: add failure event capture
3. feat: classify failures into improvement tasks
4. feat: verify improvement tasks
5. feat: route autonomy through improvement tasks
6. ui: bad_answer / didnt_act buttons in chat
7. trace: failures filter view
8. enable: self-patch with discipline gate
```

每个 commit 单独过测试。

## 与现状对接

- 旧 `commander._post_interaction_reflect` 是雏形：Observe + Diagnose + Learn 三环的最小实现。Phase 2/3/4 直接接管它。
- 旧 `autonomy/loop.py` 和 burn 控制面已经删除。**新版 autonomy 只消费 MicroTask，不凭空 goal**。
- autonomy 入口是 `/api/autonomy/v2/*`，核心动作是扫 pending task、执行验证、进入 pending_review。
- 聊天体验（queue、quote、streaming、cancel、regenerate、edit-and-resend）
  **已经做完**；`regenerate`、`edit-and-resend`、`cancel/interrupt` 已经接入
  FailureEvent source。

## 当前进度

- 阶段 0：已冻结扩张；新增面板/旧 skill 分支/自动 commit 仍禁止。
- 阶段 1：前台入口已收敛到 Chat + Memory；内部 API 默认 gated。
- 阶段 2-5：FailureEvent journal、分类、MicroTask 入队、验证结果 journal、
  `/api/autonomy/v2/failure-learning` 已接通。
- 阶段 6：旧 autonomy 自动 tick 默认关闭；v2 只处理可验证 MicroTask。
- 阶段 7：聊天里的 "没动手 / 答非所问" 反馈已写 FailureEvent。
- 阶段 8：self-patch 仍未解锁；必须先满足连续 verified failure 改进和
  stalled 人工复核门槛。
- 当前硬缺口：Commander、MessageList、global CSS 仍然过大，需要按
  TaskRun/PresentationAdapter 边界拆，不再在原文件里堆分支。

## 反模式 checklist（每次开工前问自己）

- 我这次是在**砍**还是在**加**？
- 我加的按钮**有没有接通 FailureEvent**？
- 我改的代码**有没有 regression test**？
- 我有没有写"这轮我优化了 X"的自吹段落？
- 我有没有动 `.env` / migration / `data/` 写路径？
