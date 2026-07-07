"""Deterministic user-facing replies for static intents.

Commander owns turn orchestration.  This module owns fixed replies that do
not need the LLM or tools, so product wording does not keep bloating the
orchestrator.
"""

from __future__ import annotations

from typing import Any

from backend.config import PROJECT_ROOT, get_settings


DETERMINISTIC_INTENTS = frozenset({
    "greeting",
    "capability",
    "self_capability",
    "self_activity",
    "terminal_interaction",
    "ui_optimization",
    "reference_gap",
    "model_info",
    "gateway_restart",
    "reply_quality_feedback",
})


def reply_for_intent(intent: str, *, trace: Any | None = None) -> str:
    if intent == "greeting":
        return greeting_reply()
    if intent == "capability":
        return capability_reply()
    if intent == "self_capability":
        return self_capability_reply()
    if intent == "self_activity":
        return self_activity_reply(trace)
    if intent == "terminal_interaction":
        return terminal_interaction_reply()
    if intent == "ui_optimization":
        return ui_optimization_reply()
    if intent == "reference_gap":
        return reference_gap_reply()
    if intent == "model_info":
        return model_info_reply()
    if intent == "gateway_restart":
        return gateway_restart_reply()
    if intent == "reply_quality_feedback":
        return reply_quality_feedback_reply()
    return greeting_reply()


def greeting_reply() -> str:
    return "在，我是冷小北。当前前后端链路已连通，可以直接说要我检查或修改哪里。"


def terminal_interaction_reply() -> str:
    return (
        "你说的是交互式终端，不是聊天 UI。\n\n"
        "冷小北当前 Web 运行时暴露的是一次性 `shell_exec`：能执行命令并返回输出，"
        "但还不能保持一个可持续 stdin/stdout 的交互式 PTY 会话，比如持续操作 `python` REPL、"
        "`vim`、交互式安装器或长时间前台进程。\n\n"
        "所以准确边界是：可以跑命令；还没有把真正的交互式终端接进冷小北聊天界面。"
        "要补这个，需要后端新增 PTY session 管理，再通过 WebSocket 把输入输出流式接到前端。"
    )


def ui_optimization_reply() -> str:
    return (
        "明白，你说的是当前聊天 UI。我会按代码任务处理：先定位相关文件，"
        "再改前端展示和后端回复契约，最后跑构建或对应测试验证。"
        "主要入口是 frontend/src/pages/ChatPage.tsx、frontend/src/components/Chat/MessageList.tsx、"
        "frontend/src/stores/chatStore.ts、frontend/src/styles.css，以及 backend/core/commander.py。"
    )


def reply_quality_feedback_reply() -> str:
    return (
        "你说得对，刚才那种答法不是工作搭子的状态。\n\n"
        "我应该先判断你真正要解决什么：能动手就直接查、改、跑验证；不能动手就说清楚卡点。"
        "普通聊天不该强行塞“来源”“原文”“已处理”这些任务话术。"
        "你继续把问题丢过来，我会按这个标准接：先接住问题，再给可执行的下一步。"
    )


def reference_gap_reply() -> str:
    return (
        "对标 OpenClaw、Hermes、OpenHuman 的能力类型，我现在是一个本地优先的骨架实现。"
        "它们只作为参照，目标是把能力长在冷小北自己身上，不是接入或遥控它们。\n\n"
        "通道与工具方向还缺：复杂任务规划、"
        "可写/可执行工具沙箱、权限审批流、工具市场和更细的 trace 可视化。"
        "默认内核只保留 Web 入口、本地文件/命令/浏览器工具和本地消息投递；"
        "Telegram、WhatsApp、Slack 和外部 agent 接入已从默认运行时移除。\n\n"
        "记忆连续性方向还缺：更成熟的 MemoryTree 人工编辑体验、实体抽取、"
        "时间线、长期画像演化和可验证资料导入。现在已有 SQLite 记忆树、"
        "VectorStore fallback 和本地粘贴导入；GraphStore/SyncManager 这类薄壳已移除。\n\n"
        "自改进方向还缺：从真实失败生成 FailureEvent、归因到任务模型/执行器/验证器/UI 层、"
        "自动补回归测试、做小补丁并验证。旧的自动生成技能链路已经移除，"
        "当前只保留 SKILL.md playbook 和轨迹反思记录。\n\n"
        "最关键的下一步，我建议按顺序补三件事：1. 审核型 patch/write 工具；2. 技能验证与回滚；"
        "3. 真实资料导入验证和长期画像演化。这样冷小北会从'能记、能反思'进一步走向'能安全改、能验证、能积累'。"
    )


def capability_reply() -> str:
    return (
        "我适合当本地工程助手用。你可以直接复制这些任务发给我：\n\n"
        "- 看一下当前项目状态，列出 git 改动和最危险的 3 个问题。\n"
        "- 读取 package.json，告诉我有哪些脚本、怎么启动前后端。\n"
        "- 搜索 backend/core/commander.py 里和工具调用相关的逻辑，并解释流程。\n"
        "- 跑 npm run check，如果失败就定位原因并给修复建议。\n"
        "- 读取桌面上的某个文档，判断对 lengxiaobei 优化有没有用。\n"
        "- 帮我修改一个具体 bug，改完后跑对应测试验证。\n\n"
        "我现在能用文件读写、代码搜索、shell 命令、记忆检索、技能读取和网页抓取。"
        "你给目标，我负责选工具、执行、总结结果。"
    )


def self_capability_reply() -> str:
    return (
        "可以，现在我具备完整本地文件和命令执行权限；但我不能修改云端模型权重。"
        "在 lengxiaobei 这个本地项目里，我已经能写长期记忆、记录执行轨迹、读取 SKILL.md playbook；"
        "但真正的自我改进必须落到任务、补丁、测试和验证闭环里。"
        "源码级修改方面，运行时已经开放 filesystem_write、filesystem_append、filesystem_delete 和 shell_exec，"
        "可以访问项目内外文件、运行检查、把执行轨迹写入 trace。"
    )


def self_activity_reply(trace: Any | None = None) -> str:
    runs = []
    if trace and hasattr(trace, "trace_list_runs"):
        try:
            runs = trace.trace_list_runs(limit=5)
        except Exception:
            runs = []
    if not runs:
        return (
            "我现在没有足够的近期执行记录可以汇报。"
            "接下来我会按任务、工具动作、产物和验证结果来记录真实工作。"
        )
    completed = sum(1 for item in runs if item.get("status") == "completed")
    errored = sum(1 for item in runs if item.get("status") == "completed_with_errors")
    latest = runs[0]
    latest_msg = str(latest.get("user_message") or "")[:80] or "未记录具体任务"
    return (
        f"我最近记录到 {len(runs)} 次任务执行，其中 {completed} 次完成、"
        f"{errored} 次带错误完成。最近一次是：「{latest_msg}」。"
        "如果你要我继续复盘，我会直接基于这些真实执行记录找问题。"
    )


def model_info_reply() -> str:
    settings = get_settings()
    provider = settings.llm_provider.lower().replace("_", "-")
    adapter_status = (
        "OpenAI-compatible 云端适配器已启用"
        if provider in {"openai", "openai-compatible", "token-plan"}
        else "本地 Ollama 适配器已启用"
        if provider == "ollama"
        else "该 provider 目前还没有专用适配器"
    )
    return (
        f"我现在按 LengXiaobei / YourAgent 新架构运行。"
        f"配置的 LLM provider 是 {settings.llm_provider}，模型是 {settings.llm_model}，"
        f"base URL 是 {settings.llm_base_url}。{adapter_status}。"
    )


def gateway_restart_reply() -> str:
    return (
        "我不能从正在运行的 Web 网关进程里直接杀掉并重启自己，否则这次请求会被中断。"
        f"正确的本地项目路径是 {PROJECT_ROOT}；"
        "需要由外部终端执行 `./scripts/start_backend.sh` 重启后端网关。"
    )
