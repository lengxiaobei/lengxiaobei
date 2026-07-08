"""Fast-research executor and AI-news formatting tests."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import logging

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.core.fast_research import (
    ai_news_topic,
    extract_feed_items,
    format_fast_news_reply,
    is_duplicate_news_item,
    is_ai_relevant_news_item,
    news_impact_line,
    parse_feed,
    select_diverse_feed_items,
    sort_news_items_by_recency,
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
            published = date.today().strftime("%a, %d %b %Y 08:00:00 GMT")
            published_later = date.today().strftime("%a, %d %b %Y 09:00:00 GMT")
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
  <pubDate>{published}</pubDate>
  <description>Fresh AI news summary from {xml_url}</description>
</item>
<item>
  <title>Microsoft lays off 4,800 employees</title>
  <link>{xml_url}/layoffs</link>
  <pubDate>{published_later}</pubDate>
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

    result = asyncio.run(cmd.handle_message("查一下今天最新 AI 资讯", include_debug=True))

    assert result["plan"]["intent"] == "fast_research"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert "挑这 5 条" in result["text"]
    assert "按影响优先级" in result["text"]
    assert "我查了一轮" not in result["text"]
    assert "要深挖" not in result["text"]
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

    assert "挑这 5 条" in reply
    assert "只筛到" not in reply
    assert reply.count("影响：") == 5
    assert "Google DeepMind ships new Gemini robotics model" in reply
    assert "Mistral launches enterprise AI agent platform" in reply
    assert "每日AI资讯 - 猫目" not in "\n".join(reply.splitlines()[0:14])
    assert "按影响优先级" in reply
    assert "我查了一轮" not in reply
    assert "要深挖" not in reply
    assert "原文" not in reply
    assert "来源我放在下方" not in reply
    assert "证据" not in reply


def test_fast_news_reply_orders_feed_items_by_published_time():
    feed_items = [
        {
            "title": "Morning OpenAI agent update",
            "url": "https://example.com/morning-openai",
            "published": "Wed, 08 Jul 2026 08:00:00 GMT",
            "snippet": "OpenAI AI agent workflow update.",
            "source": "TechCrunch",
        },
        {
            "title": "Noon Nvidia AI infrastructure update",
            "url": "https://example.com/noon-nvidia",
            "published": "Wed, 08 Jul 2026 12:00:00 GMT",
            "snippet": "Nvidia AI data center infrastructure.",
            "source": "AI News",
        },
        {
            "title": "Older Claude coding agent update",
            "url": "https://example.com/older-claude",
            "published": "2026-07-07T20:00:00+00:00",
            "snippet": "Claude AI coding agent update.",
            "source": "The Verge",
        },
    ]

    ranked = sort_news_items_by_recency(feed_items)
    reply = format_fast_news_reply("帮我查最新 AI 资讯", feed_items, [])

    assert [item["title"] for item in ranked] == [
        "Noon Nvidia AI infrastructure update",
        "Morning OpenAI agent update",
        "Older Claude coding agent update",
    ]
    assert reply.index("Noon Nvidia AI infrastructure update") < reply.index("Morning OpenAI agent update")
    assert reply.index("Morning OpenAI agent update") < reply.index("Older Claude coding agent update")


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

    assert "挑这 5 条" in reply
    assert "只筛到" not in reply
    assert reply.count("影响：") == 5


def test_fast_news_backfill_prefers_source_diversity_after_today_filter():
    today = date.today()
    feed_items = [
        {
            "title": "Today TechCrunch AI chip funding",
            "url": "https://example.com/tc-today",
            "published": today.isoformat(),
            "snippet": "AI chip infrastructure funding.",
            "source": "TechCrunch",
        },
        {
            "title": "Yesterday TechCrunch AI image generator",
            "url": "https://example.com/tc-image",
            "published": "2026-07-07T12:00:00+00:00",
            "snippet": "AI image generator product update.",
            "source": "TechCrunch",
        },
        {
            "title": "Older TechCrunch AI open source models",
            "url": "https://example.com/tc-open-source",
            "published": "2026-07-07T11:00:00+00:00",
            "snippet": "Open source AI model pricing pressure.",
            "source": "TechCrunch",
        },
        {
            "title": "The Verge AI moderation bug",
            "url": "https://example.com/verge-moderation",
            "published": "2026-07-07T10:00:00+00:00",
            "snippet": "AI moderation wrongfully banned users.",
            "source": "The Verge",
        },
        {
            "title": "AI News enterprise agent workflow",
            "url": "https://example.com/ai-news-agent",
            "published": "2026-07-07T09:00:00+00:00",
            "snippet": "AI agent workflow platform for enterprises.",
            "source": "AI News",
        },
        {
            "title": "TechCrunch AI cost cutting own models",
            "url": "https://example.com/tc-own-models",
            "published": "2026-07-07T08:00:00+00:00",
            "snippet": "AI cost-cutting with own models.",
            "source": "TechCrunch",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, [])

    assert reply.count("影响：") == 5
    assert "The Verge AI moderation bug" in reply
    assert "AI News enterprise agent workflow" in reply
    assert reply.count("（TechCrunch") <= 3


def test_fast_news_reply_dedupes_same_story_across_sources():
    feed_items = [
        {
            "title": "Claude Cowork expands to mobile and web",
            "url": "https://example.com/tc-claude-cowork",
            "published": date.today().isoformat(),
            "snippet": "Claude assistant product update for workflow.",
            "source": "TechCrunch",
        },
        {
            "title": "Anthropic is launching Claude Cowork on mobile and web",
            "url": "https://example.com/verge-claude-cowork",
            "published": date.today().isoformat(),
            "snippet": "Anthropic Claude assistant arrives for mobile and web.",
            "source": "The Verge",
        },
        {
            "title": "Savi protects users from AI scams",
            "url": "https://example.com/savi-ai-scams",
            "published": date.today().isoformat(),
            "snippet": "AI scam protection app.",
            "source": "TechCrunch",
        },
        {
            "title": "Solos debuts lighter AI smart glasses",
            "url": "https://example.com/solos-ai-glasses",
            "published": date.today().isoformat(),
            "snippet": "AI smart glasses hardware update.",
            "source": "The Verge",
        },
        {
            "title": "Nvidia announces new AI infrastructure system",
            "url": "https://example.com/nvidia-ai-system",
            "published": date.today().isoformat(),
            "snippet": "AI data center hardware infrastructure.",
            "source": "AI News",
        },
        {
            "title": "Mistral launches enterprise AI agent platform",
            "url": "https://example.com/mistral-agent",
            "published": date.today().isoformat(),
            "snippet": "AI agent workflow platform.",
            "source": "AI News",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新 AI 资讯", feed_items, [])

    assert is_duplicate_news_item(feed_items[0], feed_items[1]) is True
    assert reply.count("Claude Cowork") == 1
    assert reply.count("影响：") == 5


def test_fast_news_deduplicates_same_ai_product_across_sources():
    left = {
        "title": "Meta just launched a new AI generator, Muse Image, and users are already mad",
        "url": "https://techcrunch.com/meta-muse-image",
    }
    right = {
        "title": "Meta's new Muse Image model can pull other Instagram users into AI images",
        "url": "https://www.theverge.com/meta-muse-image",
    }

    assert is_duplicate_news_item(left, right) is True


def test_fast_news_today_query_prioritizes_today_items_and_discloses_backfill():
    today = date.today()
    yesterday = today - timedelta(days=1)
    feed_items = [
        {
            "title": "Today OpenAI agent update",
            "url": "https://example.com/today-openai",
            "published": today.isoformat(),
            "snippet": "OpenAI AI agent workflow update.",
            "source": "TechCrunch",
        },
        {
            "title": "Today Nvidia AI infrastructure update",
            "url": "https://example.com/today-nvidia",
            "published": today.isoformat(),
            "snippet": "Nvidia AI data center infrastructure.",
            "source": "AI News",
        },
        {
            "title": "Older AI education story",
            "url": "https://example.com/older-education",
            "published": yesterday.isoformat(),
            "snippet": "AI education story.",
            "source": "The Verge",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新 AI 资讯", feed_items, [])

    assert "Today OpenAI agent update" in reply
    assert "Today Nvidia AI infrastructure update" in reply
    assert "Older AI education story" in reply
    assert "近期补位" in reply
    assert "其中 2 条是今天发布" in reply


def test_atom_feed_prefers_published_date_over_updated_date():
    items = parse_feed(
        """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Solos debuts lighter AI smart glasses</title>
    <link href="https://example.com/smart-glasses" />
    <updated>2026-07-06T13:18:51-04:00</updated>
    <published>2026-07-07T09:00:00-04:00</published>
    <summary>AI wearable hardware update.</summary>
  </entry>
</feed>""",
        "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    )

    assert items[0]["published"].startswith("2026-07-07")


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
    assert "AI 内容生产" in reply
    assert "原文" not in reply


def test_fast_news_generic_impact_hides_raw_snippet():
    impact = news_impact_line({
        "title": "Infuriating Google commercial imagines AI in history",
        "snippet": '"Group project, but make it 1776." That is how a new commercial opens.',
    })

    assert '"Group project' not in impact
    assert "AI 内容生产" in impact


def test_fast_news_generic_impact_still_gives_a_judgment():
    impact = news_impact_line({
        "title": "Obscure AI product update",
        "snippet": "A company announced an AI feature expansion.",
    })

    assert "真实工作成本" in impact
    assert "点开原报道" not in impact
    assert "再判断" not in impact


def test_claude_cowork_news_is_workflow_agent_signal():
    impact = news_impact_line({
        "title": "Claude Cowork expands to mobile and web",
        "snippet": "Anthropic assistant product update for work.",
    })

    assert "可执行 Agent" in impact
    assert ai_news_topic({
        "title": "Claude Cowork expands to mobile and web",
        "snippet": "Anthropic assistant product update for work.",
    }) == "agent"


def test_open_source_model_news_is_model_economics_signal():
    item = {
        "title": "Why the rise of open source AI isn't hurting Anthropic yet",
        "snippet": "AI companies face pricing pressure from open source models.",
    }

    assert ai_news_topic(item) == "model_economics"
    assert "闭源 API" in news_impact_line(item)
    assert "可迁移架构" in news_impact_line(item)


def test_model_cost_cutting_news_gets_specific_impact():
    item = {
        "title": "Microsoft joins AI cost-cutting trend by relying more on its own models",
        "snippet": "The company wants to reduce AI inference costs with in-house models.",
    }

    assert ai_news_topic(item) == "model_economics"
    impact = news_impact_line(item)
    assert "自研模型压成本" in impact
    assert "谁能把推理成本控住" in impact


def test_inference_acceleration_news_gets_specific_infrastructure_impact():
    item = {
        "title": "Hot French startup ZML releases free product to speed inference across GPUs",
        "snippet": "The AI infrastructure startup says inference acceleration lowers latency.",
    }

    assert ai_news_topic(item) == "infrastructure"
    impact = news_impact_line(item)
    assert "推理加速" in impact
    assert "响应速度" in impact


def test_chip_company_funding_news_uses_funding_impact_not_generic_compute():
    item = {
        "title": "AI chip maker SambaNova raises $1B at $11B valuation",
        "snippet": "Investors back the AI chip company in a new funding round.",
    }

    assert ai_news_topic(item) == "funding"
    impact = news_impact_line(item)
    assert "基础设施" in impact
    assert "应用成本" in impact


def test_consumer_product_development_news_gets_enterprise_adoption_impact():
    item = {
        "title": "L'Oreal, Mondelez, and Nestle use AI to speed product development",
        "snippet": "Consumer goods companies use AI in product development and manufacturing.",
    }

    assert ai_news_topic(item) == "enterprise_adoption"
    impact = news_impact_line(item)
    assert "研发流程" in impact
    assert "新品成本" in impact


def test_ai_moderation_bug_gets_platform_trust_impact():
    item = {
        "title": "Discord admits AI moderation bug wrongfully banned users over harmless content",
        "snippet": "The platform says an AI moderation system made incorrect enforcement decisions.",
    }

    assert ai_news_topic(item) == "moderation"
    impact = news_impact_line(item)
    assert "审核误判" in impact
    assert "人工复核" in impact


def test_ai_image_generator_gets_rights_and_ecosystem_impact():
    item = {
        "title": "Meta just launched a new AI generator, Muse Image, and users are already mad",
        "snippet": "The AI image generator can pull Instagram users into images.",
    }

    assert ai_news_topic(item) == "content"
    impact = news_impact_line(item)
    assert "生成图片" in impact
    assert "授权" in impact


def test_ai_drug_trial_news_gets_healthcare_impact():
    item = {
        "title": "Insilico Medicine advances AI drug for IPF to Phase III trials",
        "snippet": "AI drug discovery company starts a late-stage clinical trial.",
    }

    assert ai_news_topic(item) == "healthcare"
    impact = news_impact_line(item)
    assert "药物研发" in impact
    assert "临床验证" in impact


def test_ai_companion_rules_get_regulation_impact():
    item = {
        "title": "China's AI companion rules: what Beijing is really going after",
        "snippet": "Regulators are examining AI companion products and safety boundaries.",
    }

    assert ai_news_topic(item) == "regulation"
    impact = news_impact_line(item)
    assert "陪伴式 AI" in impact
    assert "监管" in impact


def test_fast_news_impact_classifies_real_ai_news_topics():
    cases = [
        (
            {
                "title": "Savi's app aims to protect consumers from realistic AI scams",
                "snippet": "AI scam protection for consumers.",
            },
            "security",
            "身份核验",
        ),
        (
            {
                "title": "The first AI-run ransomware attack still needed a human",
                "snippet": "Ransomware operators used AI during the attack.",
            },
            "security",
            "攻防",
        ),
        (
            {
                "title": "Solos debuts lighter camera-less smart glasses",
                "snippet": "AI smart glasses and wearable hardware.",
            },
            "hardware",
            "佩戴负担",
        ),
        (
            {
                "title": "Some of the nation's rich are letting AI teach their kids",
                "snippet": "Education startup uses AI tutors for kids.",
            },
            "education",
            "课程质量",
        ),
        (
            {
                "title": "US investors will soon get access to SK Hynix",
                "snippet": "Memory maker supplies AI chips and infrastructure.",
            },
            "infrastructure",
            "模型价格",
        ),
    ]

    for item, topic, phrase in cases:
        assert ai_news_topic(item) == topic
        impact = news_impact_line(item)
        assert phrase in impact
        assert "AI 影响还在向具体行业扩散" not in impact


def test_fast_news_reply_avoids_repeated_impact_templates_for_mixed_ai_news():
    feed_items = [
        {
            "title": "AI chip maker SambaNova raises $1B at $11B valuation",
            "url": "https://example.com/sambanova",
            "published": date.today().isoformat(),
            "snippet": "AI chip and infrastructure company funding round.",
            "source": "TechCrunch",
        },
        {
            "title": "Meta just launched a new AI generator, Muse Image, and users are already mad",
            "url": "https://example.com/meta-muse",
            "published": "2026-07-07",
            "snippet": "The AI image generator can pull Instagram users into images.",
            "source": "TechCrunch",
        },
        {
            "title": "Why the rise of open source AI isn't hurting Anthropic yet",
            "url": "https://example.com/open-source-anthropic",
            "published": "2026-07-07",
            "snippet": "AI companies face pricing pressure from open source models.",
            "source": "TechCrunch",
        },
        {
            "title": "Microsoft joins AI cost-cutting trend by relying more on its own models",
            "url": "https://example.com/microsoft-own-models",
            "published": "2026-07-07",
            "snippet": "The company wants to reduce AI inference costs with in-house models.",
            "source": "TechCrunch",
        },
        {
            "title": "Discord admits AI moderation bug wrongfully banned users over harmless content",
            "url": "https://example.com/discord-moderation",
            "published": "2026-07-07",
            "snippet": "The platform says an AI moderation system made incorrect enforcement decisions.",
            "source": "TechCrunch",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, [])
    impacts = [
        line.strip()
        for line in reply.splitlines()
        if line.strip().startswith("影响：")
    ]

    assert len(impacts) == 5
    assert len(set(impacts)) == 5
    assert "自研模型压成本" in reply
    assert "审核误判" in reply
    assert "生成图片" in reply


def test_fast_news_relevance_ignores_category_feed_url():
    item = {
        "title": "Microsoft lays off 4,800 employees",
        "url": "https://techcrunch.com/category/artificial-intelligence/feed/layoffs",
        "snippet": "Company workforce update with no specific product news.",
    }

    assert is_ai_relevant_news_item(item) is False


def test_fast_news_relevance_rejects_weak_past_employer_affiliation():
    item = {
        "title": "Former OpenAI exec Kevin Weil is now on the board of Stoke Space",
        "url": "https://example.com/stoke-space-board",
        "snippet": "The space company added a new board member.",
    }

    assert is_ai_relevant_news_item(item) is False


def test_fast_news_relevance_keeps_substantive_ai_affiliation_story():
    item = {
        "title": "Former OpenAI exec launches AI startup for inference tools",
        "url": "https://example.com/inference-startup",
        "snippet": "The company builds model acceleration software for AI applications.",
    }

    assert is_ai_relevant_news_item(item) is True


def test_fast_news_relevance_uses_title_and_snippet_not_url():
    item = {
        "title": "OpenAI releases new agent browser",
        "url": "https://example.com/plain-url",
        "snippet": "Agent workflow for browser tasks.",
    }

    assert is_ai_relevant_news_item(item) is True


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

    result = asyncio.run(cmd.handle_message("查一下今天科技新闻", include_debug=True))

    assert result["plan"]["intent"] == "fast_research"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["web_search"]
    search_query = dispatcher.calls[0][1]["query"]
    assert search_query == f"查一下今天科技新闻 {date.today().isoformat()}"
    assert search_query in result["text"]
