"""Static intent patterns for deterministic commander replies."""

from __future__ import annotations

from collections.abc import Callable

IntentCheck = Callable[[str, str], bool]
IntentPattern = tuple[str, str | None, str, IntentCheck]


def _check_self_capability(compact: str, norm: str) -> bool:
    return any(keyword in compact for keyword in (
        "修改自己的源码",
        "改自己的源码",
        "修改你自己的源码",
        "改你自己的源码",
        "自我修改",
        "自我进化",
    )) or "self modify" in norm or "modify your own source" in norm


def _check_ui_optimization(compact: str, norm: str) -> bool:
    asks = any(keyword in compact for keyword in ("优化", "改进")) or any(
        keyword in norm for keyword in ("optimize", "improve")
    )
    ui = any(keyword in compact for keyword in ("ui", "界面", "页面", "聊天", "对话", "他", "它", "这个"))
    return asks and ui


def _check_reference_gap(compact: str, norm: str) -> bool:
    ref = any(keyword in compact for keyword in ("openclaw", "hermes", "openhuman"))
    gap = any(keyword in compact for keyword in ("哪些功能", "还不具备", "缺什么", "差距")) or any(
        keyword in norm for keyword in ("gap", "missing")
    )
    return ref and gap


def _check_model_question(compact: str, norm: str) -> bool:
    return any(keyword in compact for keyword in (
        "什么模型",
        "哪个模型",
        "用的模型",
        "你用的什么模型",
    )) or any(keyword in norm for keyword in ("what model", "which model"))


def _check_gateway_restart(compact: str, norm: str) -> bool:
    gateway = "网关" in compact or "gateway" in norm
    restart = any(keyword in compact for keyword in ("重启", "重新启动", "restart", "reload"))
    return gateway and restart


def _check_reply_quality_feedback(compact: str, norm: str) -> bool:
    direct_markers = (
        "驴唇不对马嘴",
        "答非所问",
        "回复不对",
        "回复有问题",
        "回复很奇怪",
        "回复太怪",
        "回复弱智",
        "很弱智",
        "太弱智",
        "我很无语",
        "很无语",
        "离谱",
        "你没听懂",
        "你在说什么",
        "不是我要的",
        "不要解释",
        "别解释",
        "普通聊天都要证据",
        "不需要证据",
        "不要证据",
        "不是聊天能力",
        "工作搭子",
        "工作达子",
    )
    if any(marker in compact for marker in direct_markers):
        return True
    short_negative = compact in {"不对", "不对啊", "错了", "扯淡", "无语", "离谱了"}
    addressed_to_agent = any(marker in compact for marker in ("你", "冷小北", "回复", "回答"))
    return short_negative or (addressed_to_agent and any(marker in compact for marker in ("奇怪", "敷衍", "没用")))


def _check_capability_question(compact: str, norm: str) -> bool:
    return any(keyword in compact for keyword in (
        "你能做什么",
        "你会什么",
        "你有什么功能",
        "能干什么",
        "你有哪些能力",
        "你可以做什么",
        "你都能做",
        "你能帮我干什么",
        "你能帮我做什么",
        "能帮我干什么",
        "能帮我做什么",
        "能直接复制",
        "复制发送的例子",
    )) or any(keyword in norm for keyword in (
        "what can you do",
        "your capabilities",
        "what are you able",
        "what can you help me",
        "copy and send",
    ))


def _check_self_activity(compact: str, norm: str) -> bool:
    return any(keyword in compact for keyword in (
        "你做过什么",
        "你做了什么",
        "最近做了什么",
        "最近干了什么",
        "你最近怎么样",
        "最近怎么样",
        "最近如何",
        "你自己做过",
        "你干过什么",
        "你经历了什么",
        "你有什么进展",
        "你有啥进展",
        "最近有进展吗",
        "你学到了什么",
        "你学到什么",
        "你的状态",
        "你最近状态",
        "汇报一下",
        "汇报工作",
        "优化了什么",
        "改了什么",
        "有什么优化",
        "改进了什么",
        "有什么需要优化",
        "有什么需要改进",
    )) or any(keyword in norm for keyword in (
        "what have you done",
        "what did you do recently",
        "how are you doing lately",
        "your recent progress",
        "what have you learned",
        "what did you optimize",
        "what improvements",
    ))


def _check_greeting(compact: str, norm: str) -> bool:
    short_greetings = {
        "你好",
        "你好啊",
        "hello",
        "hi",
        "hey",
        "嗨",
        "早上好",
        "晚上好",
        "下午好",
        "早安",
        "晚安",
        "在吗",
        "在不在",
        "嗯",
        "嗯嗯",
        "好的",
        "ok",
        "thanks",
        "谢谢",
        "哈哈",
        "呵呵",
        "嗯好",
        "好吧",
        "行",
        "ping",
        "pong",
    }
    if compact in short_greetings:
        return True
    if len(compact) < 6 and any(keyword in compact for keyword in ("你好", "hello", "hi", "嗨", "在吗", "早安", "晚安")):
        return True
    return False


STATIC_INTENT_TABLE: list[IntentPattern] = [
    ("reply_quality_feedback", None, "用户反馈回复质量或搭子感不对", _check_reply_quality_feedback),
    ("greeting", None, "简单问候或闲聊", _check_greeting),
    ("capability", None, "用户询问冷小北能做什么", _check_capability_question),
    ("self_activity", None, "用户询问冷小北近期活动和自我状态", _check_self_activity),
    ("self_capability", None, "用户询问自我修改或自我进化边界", _check_self_capability),
    ("ui_optimization", None, "用户要求优化聊天 UI", _check_ui_optimization),
    ("reference_gap", None, "用户询问对标 OpenClaw/Hermes/OpenHuman 的能力差距", _check_reference_gap),
    ("model_info", None, "用户询问当前模型配置", _check_model_question),
    ("gateway_restart", None, "用户要求重启 lengxiaobei 后端网关", _check_gateway_restart),
]
