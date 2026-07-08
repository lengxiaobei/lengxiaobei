from __future__ import annotations

import asyncio
import logging
import time

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.commander import Commander
from backend.core.task_interpreter import infer_task_contract
from backend.tests.helpers import MemoryStub


class ResearchDispatcherStub:
    def __init__(self):
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "web_search":
            query = str(args.get("query") or "")
            if "科技新闻" in query and "AI 人工智能" not in query:
                return {
                    "ok": True,
                    "tool": name,
                    "result": {
                        "ok": True,
                        "results": "1. Tech news today — chip market update | https://example.com/tech",
                    },
                }
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "results": "1. TechCrunch AI — latest stories | https://techcrunch.com/category/artificial-intelligence/",
                },
            }
        if name == "browser_fetch_text":
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "content": "TechCrunch AI: New model release and agent tooling updates.",
                },
            }
        return {"ok": True, "tool": name, "args": args}


def test_research_loop_continues_when_model_offers_next_tool_instead_of_using_it():
    responses = iter([
        '<tool name="web_search">\n{"query": "AI 最新资讯"}\n</tool>',
        "我抓到搜索结果了。要不要我用 browser_fetch_text 接着抓具体标题？",
        '<tool name="browser_fetch_text">\n{"url": "https://techcrunch.com/category/artificial-intelligence/"}\n</tool>',
        "我查到了 TechCrunch AI 的最新动态：New model release and agent tooling updates.",
    ])

    async def fake_llm(prompt="", system="", history=None):
        return next(responses)

    dispatcher = ResearchDispatcherStub()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-research-deferred-tool"),
        tools={},
        llm_completer=fake_llm,
        config=AgentConfig(max_tool_rounds=5),
    )
    state = RunState(phase=Phase.DIAGNOSE)
    contract = infer_task_contract("查一下今天最新 AI 资讯")

    reply, tool_calls, iterations, _run_id, observations = asyncio.run(
        cmd._run_llm_loop_inner(
            "查一下今天最新 AI 资讯",
            [],
            "",
            state,
            time.time(),
            task_contract=contract,
        )
    )

    assert "要不要我" not in reply
    assert "我查到了" in reply
    assert [name for name, _args in dispatcher.calls] == ["web_search", "browser_fetch_text"]
    assert [call["name"] for call in tool_calls] == ["web_search", "browser_fetch_text"]
    assert iterations == 4
    assert len(observations) == 2
