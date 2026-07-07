"""Bounded fast-research executor."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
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
            node.findtext("atom:updated", default="", namespaces=ns)
            or node.findtext("atom:published", default="", namespaces=ns)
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
    selected_items = select_diverse_feed_items(items, limit=5, per_source=2)
    selected_keys = {
        item.get("url") or item.get("title") or str(index)
        for index, item in enumerate(selected_items)
    }
    if len(selected_items) < 5:
        for item in items:
            if not is_ai_relevant_news_item(item):
                continue
            key = item.get("url") or item.get("title") or ""
            if key and key in selected_keys:
                continue
            selected_items.append(item)
            if key:
                selected_keys.add(key)
            if len(selected_items) >= 5:
                break
    if len(selected_items) < 5:
        supplemental_items = news_items_from_search_results(search_items or [])
        for item in supplemental_items:
            key = item.get("url") or item.get("title") or ""
            if key and key in selected_keys:
                continue
            selected_items.append(item)
            if key:
                selected_keys.add(key)
            if len(selected_items) >= 5:
                break

    if len(selected_items) >= 5:
        heading = f"我查了一轮「{query}」，先给你挑 5 条值得关注的："
    else:
        heading = (
            f"我查了一轮「{query}」，只筛到 {len(selected_items)} 条高相关结果。"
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
    lines.append("")
    lines.append("我先按影响排了优先级；要深挖哪条，可以再看对应来源和发布时间。")
    return "\n".join(lines)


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
    title = str(item.get("title") or "")
    snippet = str(item.get("snippet") or "")
    lowered = f"{title} {snippet}".lower()
    if any(key in lowered for key in ("privacy", "data", "opt out", "google search", "training its ai")):
        return "这类变化会影响普通用户的数据默认设置，也提醒产品要把隐私开关讲明白。"
    if any(key in lowered for key in ("layoff", "employees", "workforce", "job", "jobs")) or "裁员" in title:
        return "AI 投入正在和组织降本绑在一起，短期会影响岗位和企业采购节奏。"
    if any(key in lowered for key in ("startup", "funding", "unicorn", "accelerator", "station f", "launchpad")):
        return "资本和孵化器还在押注 AI 应用层，适合观察创业方向和可复制场景。"
    if any(key in lowered for key in ("teach", "school", "student", "kids", "education", "teacher", "classroom")):
        return "AI 教育产品正在进入更低门槛的学习场景，但体验和可信度需要重点验证。"
    if any(key in lowered for key in ("chip", "nvidia", "samsung", "data centre", "data center", "infrastructure", "hardware", "liquid-cooled")):
        return "算力和硬件供给继续变成核心变量，会直接影响模型成本和本地部署能力。"
    if any(key in lowered for key in ("copyright", "lawsuit", "legal", "hollywood", "midjourney", "studio")):
        return "生成式内容的版权和合规边界还在重画，做内容产品时要提前留出风控空间。"
    if any(key in lowered for key in ("agent", "browser", "search", "assistant", "pocket", "game")):
        return "AI 正在从聊天框往浏览器、代理和可执行应用迁移，入口之争会更激烈。"
    clean = clean_news_snippet(snippet)
    if clean:
        return "这条说明 AI 影响还在向具体行业扩散，值得继续跟踪它是否会变成可落地产品。"
    return "这条可以作为趋势信号，后续需要点开来源确认细节再做判断。"


_AI_RELEVANCE_PATTERNS = (
    " ai ",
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


def is_ai_relevant_news_item(item: dict[str, str]) -> bool:
    """Return true when an item is specifically about AI, not generic tech."""
    title = str(item.get("title") or "")
    snippet = str(item.get("snippet") or "")
    url = str(item.get("url") or "")
    text = f" {title} {snippet} {url} ".lower()
    return any(pattern in text for pattern in _AI_RELEVANCE_PATTERNS)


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
        if counts.get(source, 0) >= per_source:
            continue
        selected.append(item)
        seen.add(key)
        counts[source] = counts.get(source, 0) + 1
        if len(selected) >= limit:
            return selected
    return selected
