"""Fast-research executor and AI-news formatting tests."""

from __future__ import annotations

import asyncio
from datetime import date
import logging

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.core.fast_research import (
    ai_news_item_score,
    extract_feed_items,
    format_fast_news_reply,
    news_impact_line,
    select_diverse_feed_items,
)


class _Memory:
    def add_node(self, **kwargs):
        return {"id": "node"}

    def search(self, *args, **kwargs):
        return []


class _FastResearchDispatcher:
    def __init__(self):
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "web_fetch":
            url = args["url"]
            xml_url = url.replace("&", "&amp;")
            title = "Venice AI becomes a unicorn"
            if "theverge" in url:
                title = "Some of the nation's rich are letting AI teach their kids"
            elif "techcrunch" in url:
                title = "AI startup raises new funding"
            return {
                "ok": True,
                "tool": name,
                "result": f"""<?xml version="1.0"?>
<rss><channel>
<item>
  <title>{title}</title>
  <link>{xml_url}/story</link>
  <pubDate>Mon, 06 Jul 2026 08:00:00 GMT</pubDate>
  <description>Fresh AI news summary from {xml_url}</description>
</item>
<item>
  <title>Microsoft lays off 4,800 employees</title>
  <link>{xml_url}/layoffs</link>
  <pubDate>Mon, 06 Jul 2026 09:00:00 GMT</pubDate>
  <description>Company workforce update with no specific product news.</description>
</item>
</channel></rss>""",
            }
        if name == "web_search":
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "results": "\n".join([
                        "1. OpenAI releases new agent browser — new AI agent workflow | https://example.com/openai-agent",
                        "2. Anthropic updates Claude Code — coding agent gets enterprise controls | https://example.com/claude-code",
                        "3. 每日AI资讯 - 猫目 | https://example.com/ai-daily",
                    ]),
                },
            }
        return {"ok": True, "tool": name, "args": args}


def test_fast_research_ai_news_uses_bounded_feeds_without_llm_loop():
    dispatcher = _FastResearchDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-fast-research"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("查一下今天最新 AI 资讯"))

    assert result["plan"]["intent"] == "fast_research"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert "挑 5 条值得关注的" in result["text"]
    assert "先按影响排了优先级" in result["text"]
    assert "原文" not in result["text"]
    assert "来源我放在下方" not in result["text"]
    assert "下方证据" not in result["text"]
    assert any(title in result["text"] for title in (
        "Some of the nation's rich are letting AI teach their kids",
        "AI startup raises new funding",
        "Venice AI becomes a unicorn",
    ))
    assert "OpenAI releases new agent browser" in result["text"]
    assert "Anthropic updates Claude Code" in result["text"]
    assert "Microsoft lays off" not in result["text"]
    assert result["text"].count("影响：") == 5
    assert "要不要我" not in result["text"]
    assert [name for name, _args in dispatcher.calls] == [
        "web_fetch", "web_fetch", "web_fetch", "web_search",
    ]
    web_queries = result["task_assessment"]["evidence"]["web_queries"]
    assert len(web_queries) == 4
    assert any("theverge.com" in query for query in web_queries)
    assert any("techcrunch.com" in query for query in web_queries)
    assert any("artificialintelligence-news.com" in query for query in web_queries)
    assert any("AI 人工智能 最新资讯" in query for query in web_queries)
    assert "中文资讯入口" in result["text"]
    assert "Fresh AI news summary" not in result["text"]
    assert "https://" not in result["text"]
    assert len(result["tool_calls"]) == 4


def test_fast_news_reply_backfills_to_five_with_concrete_search_results():
    feed_items = [
        {
            "title": "OpenAI releases a new agent browser",
            "url": "https://example.com/openai-agent",
            "published": "2026-07-07",
            "snippet": "OpenAI AI agent browser workflow for web tasks.",
            "source": "TechCrunch",
        },
        {
            "title": "Anthropic updates Claude Code for enterprise teams",
            "url": "https://example.com/claude-code",
            "published": "2026-07-07",
            "snippet": "Claude Code AI coding agent gets enterprise controls.",
            "source": "The Verge",
        },
        {
            "title": "Nvidia announces new AI infrastructure system",
            "url": "https://example.com/nvidia-ai",
            "published": "2026-07-07",
            "snippet": "AI data center hardware and liquid-cooled infrastructure.",
            "source": "AI News",
        },
    ]
    search_items = [
        {
            "title": "每日AI资讯 - 猫目",
            "url": "https://example.com/ai-daily",
            "snippet": "AI news portal",
        },
        {
            "title": "Google DeepMind ships new Gemini robotics model",
            "url": "https://example.com/gemini-robotics",
            "snippet": "Gemini AI robotics model update.",
        },
        {
            "title": "Mistral launches enterprise AI agent platform",
            "url": "https://example.com/mistral-agent",
            "snippet": "Mistral AI agent platform for enterprise workflow.",
        },
    ]

    reply = format_fast_news_reply(
        "帮我查今天最新的 AI 资讯, 挑 5 条值得关注的, 用普通话讲清楚影响",
        feed_items,
        search_items,
    )

    assert "挑 5 条值得关注的" in reply
    assert "只筛到" not in reply
    assert reply.count("影响：") == 5
    assert "Google DeepMind ships new Gemini robotics model" in reply
    assert "Mistral launches enterprise AI agent platform" in reply
    assert "每日AI资讯 - 猫目" not in "\n".join(reply.splitlines()[0:14])
    assert "先按影响排了优先级" in reply
    assert "原文" not in reply
    assert "来源我放在下方" not in reply
    assert "证据" not in reply


def test_fast_news_reply_relaxes_source_limit_when_feeds_can_fill_five():
    feed_items = [
        {
            "title": f"The Verge AI story {idx}",
            "url": f"https://example.com/verge-{idx}",
            "published": "2026-07-07",
            "snippet": "AI model and product update.",
            "source": "The Verge",
        }
        for idx in range(4)
    ] + [
        {
            "title": "TechCrunch AI security story",
            "url": "https://example.com/tc-security",
            "published": "2026-07-07",
            "snippet": "AI security attack campaign.",
            "source": "TechCrunch",
        }
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, [])

    assert "挑 5 条值得关注的" in reply
    assert "只筛到" not in reply
    assert reply.count("影响：") == 5


def test_fast_news_reply_does_not_append_search_after_five_feed_items():
    feed_items = [
        {
            "title": f"Concrete AI news story {idx}",
            "url": f"https://example.com/feed-{idx}",
            "published": "2026-07-07",
            "snippet": "AI model and product update.",
            "source": "The Verge" if idx < 3 else "TechCrunch",
        }
        for idx in range(5)
    ]
    search_items = [
        {
            "title": "OpenAI | Research & Deployment",
            "url": "https://openai.com/research/",
            "snippet": "AI safety research page.",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, search_items)

    assert reply.count("影响：") == 5
    assert "OpenAI | Research & Deployment" not in reply


def test_fast_news_generic_impact_is_chinese_judgment_not_raw_snippet():
    reply = format_fast_news_reply(
        "帮我查今天最新的 AI 资讯",
        [
            {
                "title": "Infuriating Google commercial imagines AI in history",
                "url": "https://example.com/google-ai-ad",
                "published": "2026-07-07",
                "snippet": '"Group project, but make it 1776." That is how a new commercial opens.',
                "source": "The Verge",
            },
            {
                "title": "AI startup raises new funding",
                "url": "https://example.com/funding",
                "published": "2026-07-07",
                "snippet": "AI startup funding round.",
                "source": "TechCrunch",
            },
        ],
        [],
    )

    assert '"Group project' not in reply
    assert "内容和品牌实验" in reply
    assert "原文" not in reply


def test_fast_news_generic_impact_hides_raw_snippet():
    impact = news_impact_line({
        "title": "Infuriating Google commercial imagines AI in history",
        "snippet": '"Group project, but make it 1776." That is how a new commercial opens.',
    })

    assert '"Group project' not in impact
    assert "内容和品牌实验" in impact


def test_fast_news_prioritizes_actionable_ai_over_feed_order_noise():
    feed_items = [
        {
            "title": "Infuriating Google commercial imagines AI in history",
            "url": "https://example.com/google-ai-ad",
            "published": "2026-07-07",
            "snippet": "A brand commercial uses generative AI imagery.",
            "source": "The Verge",
        },
        {
            "title": "US investors will soon get access to SK Hynix",
            "url": "https://example.com/sk-hynix-investors",
            "published": "2026-07-07",
            "snippet": "Memory maker shares are being repriced around the AI boom.",
            "source": "TechCrunch",
        },
        {
            "title": "OpenAI releases new agent browser",
            "url": "https://example.com/openai-agent",
            "published": "2026-07-07",
            "snippet": "OpenAI AI agent workflow for browser tasks.",
            "source": "TechCrunch",
        },
        {
            "title": "Anthropic updates Claude Code for enterprise teams",
            "url": "https://example.com/claude-code",
            "published": "2026-07-07",
            "snippet": "Claude Code coding agent gets enterprise controls.",
            "source": "The Verge",
        },
        {
            "title": "The first AI-run ransomware attack still needed a human",
            "url": "https://example.com/ai-ransomware",
            "published": "2026-07-07",
            "snippet": "Security researchers describe an AI-assisted ransomware attack.",
            "source": "AI News",
        },
        {
            "title": "Google DeepMind ships new Gemini robotics model",
            "url": "https://example.com/gemini-robotics",
            "published": "2026-07-07",
            "snippet": "Gemini AI robotics model update.",
            "source": "AI News",
        },
        {
            "title": "Mistral launches enterprise AI agent platform",
            "url": "https://example.com/mistral-agent",
            "published": "2026-07-07",
            "snippet": "Mistral AI agent platform for enterprise workflow.",
            "source": "搜索结果",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, [])

    assert "OpenAI releases new agent browser" in reply
    assert "Anthropic updates Claude Code" in reply
    assert "The first AI-run ransomware attack" in reply
    assert "Infuriating Google commercial" not in reply
    assert "US investors will soon get access to SK Hynix" not in reply


def test_fast_news_relevance_ignores_category_feed_url():
    item = {
        "title": "Microsoft lays off 4,800 employees",
        "url": "https://techcrunch.com/category/artificial-intelligence/feed/layoffs",
        "snippet": "Company workforce update with no specific product news.",
    }

    assert ai_news_item_score(item) == 0


def test_fast_news_security_impact_beats_generic_hardware_match():
    item = {
        "title": "The first AI-run ransomware attack still needed a human",
        "snippet": "Security researchers found an AI-assisted attack against hardware vendors.",
    }

    assert ai_news_item_score(item) > 0
    assert "攻击和防守" in news_impact_line(item)
    assert "算力和硬件" not in news_impact_line(item)


def test_fast_research_keeps_later_sources_before_diversity_selection():
    many_items = "\n".join(
        f"""
<item>
  <title>The Verge AI item {idx}</title>
  <link>https://www.theverge.com/{idx}</link>
  <pubDate>Mon, 06 Jul 2026 08:00:00 GMT</pubDate>
  <description>AI model update {idx}</description>
</item>"""
        for idx in range(12)
    )
    observations = [
        {
            "tool": "web_fetch",
            "args": {"url": "https://www.theverge.com/rss/ai-artificialintelligence/index.xml"},
            "result": f"<?xml version=\"1.0\"?><rss><channel>{many_items}</channel></rss>",
        },
        {
            "tool": "web_fetch",
            "args": {"url": "https://techcrunch.com/category/artificial-intelligence/feed/"},
            "result": """<?xml version="1.0"?><rss><channel>
<item>
  <title>TechCrunch AI item</title>
  <link>https://techcrunch.com/item</link>
  <pubDate>Mon, 06 Jul 2026 09:00:00 GMT</pubDate>
  <description>AI startup update</description>
</item>
</channel></rss>""",
        },
    ]

    items = extract_feed_items(observations, unwrap_tool_payload=lambda value: value)
    selected = select_diverse_feed_items(items, limit=5, per_source=2)

    assert any(item["source"] == "TechCrunch" for item in items)
    assert any(item["source"] == "TechCrunch" for item in selected)
    assert sum(1 for item in selected if item["source"] == "The Verge") <= 2


def test_fast_research_non_ai_news_falls_back_to_single_web_search():
    dispatcher = _FastResearchDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-fast-research-web-search"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("查一下今天科技新闻"))

    assert result["plan"]["intent"] == "fast_research"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["web_search"]
    search_query = dispatcher.calls[0][1]["query"]
    assert search_query == f"查一下今天科技新闻 {date.today().isoformat()}"
    assert search_query in result["text"]
