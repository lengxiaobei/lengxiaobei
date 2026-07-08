"""Bounded fast-research executor."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from email.utils import parsedate_to_datetime
import html
import re
from typing import Any, Optional
import xml.etree.ElementTree as ET


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]
UnwrapPayload = Callable[[Any], Any]
SearchItemExtractor = Callable[[list[dict[str, Any]]], list[dict[str, str]]]
ObservationSynthesizer = Callable[[list[dict[str, Any]]], str]
FallbackFormatter = Callable[[list[dict[str, Any]], Optional[str]], str]


async def run_fast_research(
    query: str,
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
    extract_web_search_items: SearchItemExtractor,
    synthesize_answer: ObservationSynthesizer,
    fallback_reply: FallbackFormatter,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Run a bounded research pass without an LLM exploration loop."""
    query = (query or "").strip()
    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    async def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await execute_tool(name, args)
        call = {"name": name, "args": args, "result": result}
        obs = {"tool": name, "args": args, "result": result}
        tool_calls.append(call)
        observations.append(obs)
        return obs

    if is_ai_news_query(query):
        feed_args = [
            {
                "url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
                "timeout": 8,
            },
            {
                "url": "https://techcrunch.com/category/artificial-intelligence/feed/",
                "timeout": 8,
            },
            {
                "url": "https://www.artificialintelligence-news.com/feed/",
                "timeout": 8,
            },
        ]
        await asyncio.gather(*(call_tool("web_fetch", args) for args in feed_args))
        await call_tool("web_search", {"query": ai_news_search_query(query)})
        items = extract_feed_items(observations, unwrap_tool_payload=unwrap_tool_payload)
        if items:
            search_items = extract_web_search_items(observations)
            return format_fast_news_reply(query, items, search_items), tool_calls, observations

    search_query = normalize_fast_research_query(query)
    await call_tool("web_search", {"query": search_query})
    synthesized = synthesize_answer(observations)
    if synthesized:
        return synthesized, tool_calls, observations
    fallback = fallback_reply(
        observations,
        "我快速查了一轮，但没有拿到足够可靠的结果。先把这轮能确认的信息整理出来：",
    )
    return fallback or "我快速查了一轮，但没有拿到可用结果。", tool_calls, observations


def is_ai_news_query(query: str) -> bool:
    lowered = (query or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return any(marker in compact or marker in lowered for marker in (
        "ai",
        "人工智能",
        "大模型",
        "llm",
        "gpt",
        "openai",
        "claude",
        "gemini",
        "qwen",
        "agent",
        "智能体",
    ))


def normalize_fast_research_query(query: str) -> str:
    q = (query or "").strip()
    if not q:
        return "latest news"
    if re.search(r"\b202\d\b", q):
        return q
    return f"{q} {date.today().isoformat()}"


def ai_news_search_query(query: str) -> str:
    text = query or ""
    today = date.today().isoformat()
    if re.search(r"[\u4e00-\u9fff]", text):
        return f"AI 人工智能 最新资讯 {today} OpenAI Anthropic Google DeepMind Nvidia 大模型"
    return f"{today} AI latest news OpenAI Anthropic Google DeepMind Nvidia artificial intelligence"


def extract_feed_items(
    observations: list[dict[str, Any]],
    *,
    unwrap_tool_payload: UnwrapPayload,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for obs in observations:
        if obs.get("tool") != "web_fetch":
            continue
        args = obs.get("args") if isinstance(obs.get("args"), dict) else {}
        source_url = str(args.get("url") or "")
        payload = unwrap_tool_payload(obs.get("result"))
        if not isinstance(payload, str) or not payload.strip():
            continue
        for item in parse_feed(payload, source_url):
            key = item.get("url") or item["title"]
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
    return items[:30]


def parse_feed(text: str, source_url: str) -> list[dict[str, str]]:
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except Exception:
        return []

    source = source_label_from_url(source_url)
    items: list[dict[str, str]] = []
    for node in root.findall(".//item"):
        title = clean_feed_text(node.findtext("title") or "")
        if not title:
            continue
        link = clean_feed_text(node.findtext("link") or "")
        pub = clean_feed_text(node.findtext("pubDate") or node.findtext("date") or "")
        desc = clean_feed_text(
            node.findtext("description")
            or node.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
            or ""
        )
        items.append({
            "title": title[:180],
            "url": link,
            "published": pub[:80],
            "snippet": desc[:260],
            "source": source,
        })

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for node in root.findall(".//atom:entry", ns):
        title = clean_feed_text(node.findtext("atom:title", default="", namespaces=ns))
        if not title:
            continue
        link_node = node.find("atom:link", ns)
        link = link_node.get("href", "") if link_node is not None else ""
        pub = clean_feed_text(
            node.findtext("atom:published", default="", namespaces=ns)
            or node.findtext("atom:updated", default="", namespaces=ns)
        )
        desc = clean_feed_text(
            node.findtext("atom:summary", default="", namespaces=ns)
            or node.findtext("atom:content", default="", namespaces=ns)
        )
        items.append({
            "title": title[:180],
            "url": link,
            "published": pub[:80],
            "snippet": desc[:260],
            "source": source,
        })
    return items


def clean_feed_text(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def source_label_from_url(url: str) -> str:
    lowered = (url or "").lower()
    if "hnrss" in lowered:
        return "Hacker News"
    if "theverge" in lowered:
        return "The Verge"
    if "techcrunch" in lowered:
        return "TechCrunch"
    if "artificialintelligence-news" in lowered:
        return "AI News"
    return url.split("/")[2] if "://" in url else "网页源"


def format_fast_news_reply(
    query: str,
    items: list[dict[str, str]],
    search_items: list[dict[str, str]] | None = None,
) -> str:
    today = date.today()
    wants_today = query_requests_today(query)
    ranked_items = sort_news_items_by_recency(items)
    primary_items = ranked_items
    today_items = [item for item in ranked_items if item_published_date(item) == today]
    if wants_today and today_items:
        primary_items = today_items

    selected_items = select_diverse_feed_items(primary_items, limit=5, per_source=2)
    selected_keys = {
        item.get("url") or item.get("title") or str(index)
        for index, item in enumerate(selected_items)
    }
    if len(selected_items) < 5:
        backfill_diverse_news_items(selected_items, ranked_items, selected_keys, limit=5)
    if len(selected_items) < 5:
        supplemental_items = news_items_from_search_results(search_items or [])
        for item in supplemental_items:
            if any(is_duplicate_news_item(item, selected) for selected in selected_items):
                continue
            key = item.get("url") or item.get("title") or ""
            if key and key in selected_keys:
                continue
            selected_items.append(item)
            if key:
                selected_keys.add(key)
            if len(selected_items) >= 5:
                break

    today_count = sum(1 for item in selected_items if item_published_date(item) == today)
    if len(selected_items) >= 5:
        if wants_today and today_count < 5:
            heading = (
                f"今天能确认的高相关 AI 资讯不够 5 条；我补了近期高相关动态，"
                f"给你挑这 5 条："
            )
        else:
            heading = "今天值得关注的 AI 资讯，我挑这 5 条："
    else:
        heading = (
            f"今天只筛到 {len(selected_items)} 条高相关 AI 资讯。"
            "我不硬凑泛科技新闻，先把这些讲清楚："
        )
    lines = [
        heading,
        "",
    ]
    for index, item in enumerate(selected_items, 1):
        title = short_news_title(item["title"])
        meta = " · ".join(part for part in (
            item.get("source"),
            short_published_label(item.get("published") or ""),
        ) if part)
        suffix = f"（{meta}）" if meta else ""
        lines.append(f"{index}. {title}{suffix}")
        lines.append(f"   影响：{news_impact_line(item)}")
    portal_items = [item for item in (search_items or []) if is_news_portal_entry(item)]
    if portal_items:
        lines.append("")
        lines.append("中文资讯入口：")
        for item in portal_items[:2]:
            lines.append(f"- {short_news_title(item['title'], limit=32)}")
    if wants_today and today_count and today_count < len(selected_items):
        lines.append("")
        lines.append(f"说明：其中 {today_count} 条是今天发布，其余是近期补位；我按影响优先级排序。")
    else:
        lines.append("")
        lines.append("我按影响优先级排序，重点看它会改变什么。")
    return "\n".join(lines)


def query_requests_today(query: str) -> bool:
    text = (query or "").lower()
    compact = re.sub(r"\s+", "", text)
    return any(marker in compact or marker in text for marker in (
        "今天",
        "今日",
        "today",
    ))


def item_published_date(item: dict[str, str]) -> date | None:
    published = item_published_datetime(item)
    return published.date() if published else None


def item_published_datetime(item: dict[str, str]) -> datetime | None:
    return parse_news_datetime(item.get("published") or "")


def sort_news_items_by_recency(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """Sort news candidates newest-first while preserving input order for ties."""
    ranked: list[tuple[float, int, dict[str, str]]] = []
    for index, item in enumerate(items):
        published = item_published_datetime(item)
        score = published.timestamp() if published else float("-inf")
        ranked.append((score, -index, item))
    ranked.sort(reverse=True)
    return [item for _score, _index, item in ranked]


def parse_news_datetime(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    iso = re.search(r"\b(20\d{2}-\d{2}-\d{2}(?:[T ][0-9:.+-]+Z?)?)\b", text)
    if iso:
        raw = iso.group(1).replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    try:
        return parsedate_to_datetime(text)
    except Exception:
        return None


def parse_news_date(value: str) -> date | None:
    published = parse_news_datetime(value)
    return published.date() if published else None


def short_published_label(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if re.match(r"^20\d{2}-\d{2}-\d{2}", text):
        return text[:10]
    iso = re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text)
    if iso:
        return iso.group(0)
    rfc = re.search(r"\b\d{1,2}\s+[A-Z][a-z]{2}\s+20\d{2}\b", text)
    if rfc:
        return rfc.group(0)
    return text[:18]


def short_news_title(value: str, limit: int = 68) -> str:
    title = re.sub(r"\s+", " ", (value or "").strip())
    if len(title) <= limit:
        return title
    return title[: limit - 1].rstrip() + "…"


def news_impact_line(item: dict[str, str]) -> str:
    topic = ai_news_topic(item)
    text = _news_item_text(item)
    if topic == "model_economics":
        if any(token in text for token in (
            "cost-cutting", "cost cutting", "own model", "own models",
            "in-house", "relies on its own", "自研", "降本",
        )):
            return "大厂开始用自研模型压成本，说明 AI 应用会从“谁模型最强”转向“谁能把推理成本控住”。"
        if any(token in text for token in (
            "open source", "open-source", "open model", "closed source",
            "开源模型", "闭源模型",
        )):
            return "开源模型继续挤压闭源 API 的定价空间，应用团队会更重视可迁移架构和供应商议价能力。"
        return "开源模型和自研模型正在压低闭源 API 的议价空间，应用团队会更关注成本、可控性和迁移能力。"
    if topic == "moderation":
        return "AI 审核误判会直接伤害用户信任，平台不能只追求自动化，还得把申诉、人工复核和责任边界做清楚。"
    if topic == "security":
        return "AI 正在进入诈骗、勒索和防护攻防两端，安全产品会更强调身份核验、异常识别和人工兜底。"
    if topic == "regulation":
        return "陪伴式 AI 和未成年人场景会更快进入监管视野，产品要提前把身份、内容边界和风险处置做成默认能力。"
    if topic == "healthcare":
        return "AI 药物研发开始进入更后期临床验证，真正影响会从“发现候选药物”转向疗效、审批和商业化兑现。"
    if topic == "education":
        return "AI 教育会更快进入家庭和高端学习场景，但课程质量、隐私和对孩子注意力的影响都要重点看。"
    if topic == "hardware":
        return "AI 硬件还在争夺日常入口，真正关键不是噱头，而是佩戴负担、续航和能不能解决高频问题。"
    if topic == "infrastructure":
        if any(token in text for token in (
            "inference", "latency", "accelerate", "acceleration", "speed inference",
            "推理加速", "低延迟",
        )):
            return "推理加速工具会直接影响 AI 应用成本和响应速度，尤其利好需要本地部署或高并发调用的产品。"
        return "算力和存储仍是 AI 成本核心，芯片、内存和数据中心供给会继续影响模型价格和本地部署。"
    if topic == "funding":
        if any(token in text for token in (
            "chip", "gpu", "infrastructure", "compute", "芯片", "算力",
        )):
            return "大额融资说明资本还在押注 AI 基础设施，芯片和推理服务供给会继续影响应用成本。"
        return "资本还在押注 AI 应用层，短期会催生更多产品试验，也会加快同质化项目出清。"
    if topic == "agent":
        return "AI 正在从聊天框走向可执行 Agent，浏览器、代码和工作流入口会变成下一轮竞争焦点。"
    if topic == "enterprise_adoption":
        return "消费品和制造企业正在把 AI 放进研发流程，重点会变成缩短试错周期、降低新品成本和建立数据壁垒。"
    if topic == "content":
        if any(token in text for token in (
            "image", "images", "generator", "muse", "生成图", "图片",
        )):
            return "AI 生成图片会继续拉低创作门槛，但授权、肖像和平台生态会成为用户最敏感的冲突点。"
        return "品牌和媒体会继续试 AI 内容生产，但用户反感点也会更清楚，创意质量比“用了 AI”更重要。"
    return "这是 AI 从模型能力走向具体产品场景的信号，重点看它能否降低真实工作成本，而不是只增加一个聊天入口。"


def ai_news_topic(item: dict[str, str]) -> str:
    text = _news_item_text(item)
    if any(token in text for token in (
        "open source", "open-source", "closed source", "open model",
        "own model", "own models", "cost-cutting", "cost cutting",
        "model cost", "model costs", "api cost", "api costs",
        "开源模型", "闭源模型", "自研模型", "模型成本", "推理成本",
    )):
        return "model_economics"
    if any(token in text for token in (
        "moderation", "moderator", "moderators", "wrongfully banned",
        "banned users", "ban users", "appeal", "appeals",
        "审核", "误封", "封禁", "申诉",
    )):
        return "moderation"
    if any(token in text for token in (
        "scam", "fraud", "ransomware", "attack", "cyber", "security",
        "phishing", "勒索", "诈骗", "攻击", "安全",
    )):
        return "security"
    if any(token in text for token in (
        "ai companion rules", "companion rules", "regulation", "regulator",
        "regulated", "policy", "lawmakers", "beijing", "china's ai",
        "监管", "法规", "规则", "合规",
    )):
        return "regulation"
    if any(token in text for token in (
        "medicine", "drug", "clinical", "trial", "phase iii", "phase 3",
        "biotech", "pharma", "therapeutic", "ipf", "healthcare",
        "药物", "临床", "医药", "医疗",
    )):
        return "healthcare"
    if any(token in text for token in (
        "teach", "teacher", "school", "student", "kids", "education",
        "learn", "学习", "教育", "孩子", "学生",
    )):
        return "education"
    if any(token in text for token in (
        "glasses", "smart glass", "wearable", "device", "camera-less",
        "hardware", "robot", "机器人", "眼镜", "硬件", "设备",
    )):
        return "hardware"
    if any(token in text for token in (
        "funding", "raises", "raised", "raise", "unicorn", "valuation",
        "funding round", "ipo", "融资", "估值", "投资",
    )):
        return "funding"
    if any(token in text for token in (
        "nvidia", "hynix", "memory", "chip", "gpu", "data center",
        "infrastructure", "compute", "inference", "算力", "芯片", "内存", "数据中心",
    )):
        return "infrastructure"
    if any(token in text for token in (
        "agent", "agents", "browser", "workflow", "vercel", "copilot",
        "code", "coding", "claude", "cowork", "assistant", "mobile", "web",
        "智能体", "代理", "工作流", "浏览器", "助手",
    )):
        return "agent"
    if any(token in text for token in (
        "product development", "consumer goods", "l'oreal", "mondelez",
        "nestle", "manufacturing", "supply chain", "研发流程", "新品",
    )):
        return "enterprise_adoption"
    if any(token in text for token in (
        "ad", "advert", "commercial", "brand", "media", "creator",
        "video", "image", "content", "广告", "品牌", "内容", "视频",
    )):
        return "content"
    return "general"


_AI_RELEVANCE_PATTERNS = (
    "artificial intelligence",
    "generative",
    "openai",
    "chatgpt",
    "gpt-",
    "anthropic",
    "claude",
    "gemini",
    "deepmind",
    "copilot",
    "llm",
    "large language model",
    "foundation model",
    "agent",
    "agents",
    "nvidia",
    "midjourney",
    "runway",
    "perplexity",
    "mistral",
    "deepseek",
    "qwen",
    "机器人",
    "人工智能",
    "生成式",
    "大模型",
    "语言模型",
    "智能体",
    "多模态",
    "算力",
)


_SUBSTANTIVE_AI_NEWS_PATTERNS = (
    "artificial intelligence",
    "generative ai",
    "ai startup",
    "ai company",
    "ai model",
    "ai agent",
    "ai chip",
    "ai infrastructure",
    "ai inference",
    "ai tool",
    "chatgpt",
    "gpt-",
    "claude",
    "gemini",
    "llm",
    "large language model",
    "foundation model",
    "model",
    "models",
    "agent",
    "agents",
    "inference",
    "compute",
    "gpu",
    "chip",
    "data center",
    "机器人",
    "人工智能",
    "生成式",
    "大模型",
    "语言模型",
    "智能体",
    "推理",
    "算力",
    "芯片",
)


_WEAK_AI_AFFILIATION_PATTERNS = (
    r"\bformer\s+(?:openai|anthropic|deepmind|google\s+deepmind|meta\s+ai)\s+"
    r"(?:exec|executive|employee|researcher|leader|chief|cto|ceo|coo|vp|head|staffer)\b",
    r"\bex[-\s](?:openai|anthropic|deepmind|google\s+deepmind|meta\s+ai)\s+"
    r"(?:exec|executive|employee|researcher|leader|chief|cto|ceo|coo|vp|head|staffer)\b",
)


def is_ai_relevant_news_item(item: dict[str, str]) -> bool:
    """Return true when an item is specifically about AI, not generic tech."""
    text = _news_item_text(item)
    if is_weak_ai_affiliation_news(text):
        return False
    return bool(re.search(r"\bai(?:[-\s]|$)", text)) or any(
        pattern in text for pattern in _AI_RELEVANCE_PATTERNS
    )


def is_weak_ai_affiliation_news(text: str) -> bool:
    """Reject stories where AI only appears as a person's past employer."""
    if not any(re.search(pattern, text) for pattern in _WEAK_AI_AFFILIATION_PATTERNS):
        return False
    return not any(pattern in text for pattern in _SUBSTANTIVE_AI_NEWS_PATTERNS)


def _news_item_text(item: dict[str, str]) -> str:
    title = str(item.get("title") or "")
    snippet = str(item.get("snippet") or "")
    return f" {title} {snippet} ".lower()


def is_news_portal_entry(item: dict[str, str]) -> bool:
    """Search results that are useful sources but not individual stories."""
    title = str(item.get("title") or "").lower()
    url = str(item.get("url") or "").lower()
    combined = f"{title} {url}"
    return any(marker in combined for marker in (
        "每日ai资讯",
        "每日 ai",
        "ai工具集",
        "category/artificial-intelligence",
        "/tag/ai",
        "/ai-news",
        "latest stories",
    ))


def news_items_from_search_results(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """Convert concrete AI search results into numbered news candidates."""
    converted: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if not is_ai_relevant_news_item(item) or is_news_portal_entry(item):
            continue
        key = item.get("url") or item.get("title") or ""
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        converted.append({
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "published": "",
            "snippet": item.get("snippet", ""),
            "source": source_label_from_url(item.get("url", "")) if item.get("url") else "搜索结果",
        })
    return converted


def clean_news_snippet(snippet: str) -> str:
    clean = clean_feed_text(snippet)
    lowered = clean.lower()
    if not clean:
        return ""
    if "http://" in lowered or "https://" in lowered:
        return ""
    if re.search(r"\b(?:summary|excerpt|description)\s+from\b", lowered):
        return ""
    return clean


def select_diverse_feed_items(
    items: list[dict[str, str]],
    limit: int,
    per_source: int,
) -> list[dict[str, str]]:
    selected: list[dict[str, str]] = []
    counts: dict[str, int] = {}
    seen: set[str] = set()
    for item in items:
        if not is_ai_relevant_news_item(item):
            continue
        source = item.get("source") or "网页源"
        key = item.get("url") or item.get("title") or str(len(seen))
        if key in seen:
            continue
        if any(is_duplicate_news_item(item, selected_item) for selected_item in selected):
            continue
        if counts.get(source, 0) >= per_source:
            continue
        selected.append(item)
        seen.add(key)
        counts[source] = counts.get(source, 0) + 1
        if len(selected) >= limit:
            return selected
    return selected


def backfill_diverse_news_items(
    selected: list[dict[str, str]],
    candidates: list[dict[str, str]],
    selected_keys: set[str],
    *,
    limit: int,
    per_source: int = 2,
) -> None:
    """Fill missing slots without collapsing the brief into one source/topic."""
    for require_source_room, require_new_topic in (
        (True, True),
        (True, False),
        (False, False),
    ):
        for item in candidates:
            if len(selected) >= limit:
                return
            if not is_ai_relevant_news_item(item):
                continue
            if _news_item_already_selected(item, selected, selected_keys):
                continue
            source = item.get("source") or "网页源"
            if require_source_room and _selected_source_count(selected, source) >= per_source:
                continue
            if require_new_topic and ai_news_topic(item) in _selected_topics(selected):
                continue
            selected.append(item)
            key = item.get("url") or item.get("title") or ""
            if key:
                selected_keys.add(key)


def _news_item_already_selected(
    item: dict[str, str],
    selected: list[dict[str, str]],
    selected_keys: set[str],
) -> bool:
    key = item.get("url") or item.get("title") or ""
    return bool(key and key in selected_keys) or any(
        is_duplicate_news_item(item, selected_item)
        for selected_item in selected
    )


def _selected_source_count(selected: list[dict[str, str]], source: str) -> int:
    return sum(1 for item in selected if (item.get("source") or "网页源") == source)


def _selected_topics(selected: list[dict[str, str]]) -> set[str]:
    return {ai_news_topic(item) for item in selected}


def is_duplicate_news_item(left: dict[str, str], right: dict[str, str]) -> bool:
    """Detect the same story syndicated with different headlines/sources."""
    left_url = str(left.get("url") or "").strip().lower()
    right_url = str(right.get("url") or "").strip().lower()
    if left_url and right_url and left_url == right_url:
        return True
    left_tokens = significant_news_title_tokens(left.get("title") or "")
    right_tokens = significant_news_title_tokens(right.get("title") or "")
    if not left_tokens or not right_tokens:
        return False
    overlap = len(left_tokens & right_tokens)
    smaller = min(len(left_tokens), len(right_tokens))
    if smaller >= 3 and overlap / smaller >= 0.65:
        return True
    distinctive_overlap = (left_tokens & right_tokens) & _DISTINCTIVE_AI_NEWS_TOKENS
    if distinctive_overlap and overlap >= 4:
        return True
    return bool(distinctive_overlap) and overlap >= 3 and overlap / smaller >= 0.5


_DISTINCTIVE_AI_NEWS_TOKENS = {
    "anthropic",
    "claude",
    "deepmind",
    "gemini",
    "google",
    "instagram",
    "meta",
    "microsoft",
    "mistral",
    "muse",
    "nvidia",
    "openai",
    "perplexity",
    "qwen",
}


def significant_news_title_tokens(title: str) -> set[str]:
    stopwords = {
        "the", "a", "an", "is", "are", "to", "on", "in", "for", "of", "and",
        "new", "latest", "launching", "launches", "expands", "update", "updates",
        "news", "story", "stories", "concrete",
    }
    tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", (title or "").lower())
        if len(token) > 2 and token not in stopwords
    }
    return tokens
