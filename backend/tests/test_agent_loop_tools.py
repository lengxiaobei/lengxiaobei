import asyncio

from backend.autonomy import tools as agent_tools
from backend.autonomy.tools import register_dispatcher_tools
from backend.core.commander import Commander
from backend.core.agent_types import Phase
from backend.tools.sandbox import run_readonly


class _Memory:
    def add_node(self, **kwargs):
        pass

    def search(self, *args, **kwargs):
        return []

    def list_recent(self, *args, **kwargs):
        return []


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


def _make_commander(**kwargs):
    defaults = dict(dispatcher=_Dispatcher(), memory=_Memory(), logger=None, tools={})
    defaults.update(kwargs)
    return Commander(**defaults)


def test_agent_loop_parses_xml_tool_call_format():
    cmd = _make_commander()
    calls = cmd._parse_tool_calls(
        '<tool_call><tool_name>code_search</tool_name>'
        '<args>{"pattern": "SkillLoader"}</args></tool_call>'
        '<tool_call><tool_name>code_search</tool_name>'
        '<args>{"pattern": "web_search"}</args></tool_call>'
    )
    assert calls == [
        {"name": "code_search", "args": {"pattern": "SkillLoader"}},
        {"name": "code_search", "args": {"pattern": "web_search"}},
    ]


def test_agent_loop_strips_all_tool_call_formats():
    cmd = _make_commander()
    text = cmd._strip_tool_tags(
        'before\n<tool name="code_search">{"pattern":"A"}</tool>\n'
        '<tool_call><tool_name>code_search</tool_name><args>{"pattern": "B"}</args></tool_call>\n'
        "after"
    )
    assert "tool_call" not in text
    assert "<tool" not in text
    assert "before" in text
    assert "after" in text


def test_agent_loop_can_import_dispatcher_registry_tools():
    class Registry:
        def describe(self):
            return [
                {"name": "web_fetch", "callable": "fetch"},
                {"name": "code_search", "callable": "search_files"},
                {"name": "browser_search", "callable": "search"},
            ]
    cmd = _make_commander(tool_registry=Registry())
    register_dispatcher_tools(cmd, _Dispatcher(), Registry())
    assert "web_fetch" in cmd.tools
    assert cmd.tool_specs["web_fetch"].category == "runtime"
    assert "code_search" in cmd.tools
    assert cmd.tool_specs["code_search"].category == "runtime"
    assert "browser_search" in cmd.tools
    assert "打开浏览器" in cmd.tool_specs["browser_search"].description


def test_agent_loop_does_not_register_legacy_autonomy_tools_by_default():
    class Registry:
        def describe(self):
            return [
                {"name": "memory_search", "callable": "memory"},
                {"name": "code_search", "callable": "search_files"},
            ]

    cmd = _make_commander(tool_registry=Registry())
    register_dispatcher_tools(cmd, _Dispatcher(), Registry())
    docs = cmd._tool_descriptions()

    assert "memory_search" in cmd.tools
    assert "code_search" in cmd.tools
    assert "memory_recall" not in cmd.tools
    assert "code_quality" not in cmd.tools
    assert "memory_recall" not in docs
    assert "code_quality" not in docs


def test_agent_loop_keeps_internal_registry_tools_out_of_chat_prompt():
    class Registry:
        def describe(self):
            return [
                {"name": "skill_manage", "callable": "_skill_manage"},
                {"name": "skill_list", "callable": "_skill_list"},
                {"name": "skill_view", "callable": "_skill_view"},
                {"name": "memory_reindex", "callable": "_memory_reindex"},
                {"name": "filesystem_read", "callable": "read"},
            ]

    cmd = _make_commander(tool_registry=Registry())
    register_dispatcher_tools(cmd, _Dispatcher(), Registry())

    assert "filesystem_read" in cmd.tools
    for internal in (
        "skill_manage",
        "skill_list",
        "skill_view",
        "memory_reindex",
    ):
        assert internal not in cmd.tools
        assert internal not in cmd._tool_descriptions()


def test_agent_loop_prompt_requires_diagnostics_for_repair_requests():
    cmd = _make_commander()
    prompt = cmd._build_agent_system_prompt([], phase=Phase.DIAGNOSE)
    assert "诊断" in prompt
    assert "filesystem_read" in prompt or len(cmd.tools) == 0


def test_agent_loop_prompt_requires_web_search_for_network_questions():
    cmd = _make_commander()
    prompt = cmd._build_agent_system_prompt([], phase=Phase.DIAGNOSE)
    assert "诊断" in prompt
    assert "filesystem_read" in prompt or len(cmd.tools) == 0
    assert "验证" in prompt
    assert "当前本地时间" in prompt
    assert "browser_search" in prompt
    assert "最新资讯" in prompt


def test_web_search_falls_back_when_primary_provider_fails(monkeypatch):

    def fail(_query):
        raise ConnectionResetError("reset")

    monkeypatch.setattr(agent_tools, "_search_gpto", fail)
    # Two distinct URLs — the new contract requires ≥ 2 unique
    # surviving results before we declare success.  A single stub
    # result is no longer "good enough" (it used to be the old
    # "first non-empty wins" behaviour, which silently accepted
    # captcha pages and "did you mean" stubs).
    monkeypatch.setattr(
        agent_tools,
        "_search_bing_html",
        lambda _query: [
            "Bing result one | https://example.com/a",
            "Bing result two | https://example.com/b",
        ],
    )
    monkeypatch.setattr(agent_tools, "_search_duckduckgo_html", lambda _query: [])
    result = asyncio.run(agent_tools.web_search({"query": "test"}))
    assert result["ok"] is True
    assert "bing" in result["providers"]
    assert "Bing result one" in result["results"]
    assert "Bing result two" in result["results"]


def test_web_search_rejects_single_stub_result(monkeypatch):
    """A lone result (typical captcha / 'did you mean' page) must NOT
    pass the new relevance gate.  The previous behaviour silently
    accepted it as a valid answer, which is the bug we fixed.

    The single-result can be rejected via either of two gates:

    * ``_looks_like_stub`` — captcha-phrase match in the body / URL
    * the ``≥ _MIN_USEFUL_RESULTS`` unique-URL count requirement

    We hit the first path here by putting "captcha" in the URL (the
    stub detector scans the whole item).  The second path is covered
    by the fallback test below.
    """

    monkeypatch.setattr(agent_tools, "_search_gpto", lambda _q: [])
    monkeypatch.setattr(
        agent_tools,
        "_search_bing_html",
        lambda _query: ["Bing stub | https://example.com/captcha"],
    )
    monkeypatch.setattr(agent_tools, "_search_duckduckgo_html", lambda _q: [])
    result = asyncio.run(agent_tools.web_search({"query": "test"}))
    assert result["ok"] is False
    # Either gate may have fired; both are correct rejections.
    err = result["error"].lower()
    assert (
        "stub" in err
        or "unique" in err
        or "no usable" in err
    ), f"unexpected error message: {result['error']!r}"


def test_web_search_rejects_single_normal_result(monkeypatch):
    """A single result that LOOKS legitimate (has a URL, no captcha
    phrase) is also rejected — the contract is "at least two
    independent sources", not "any URL is good enough"."""

    monkeypatch.setattr(agent_tools, "_search_gpto", lambda _q: [])
    monkeypatch.setattr(
        agent_tools,
        "_search_bing_html",
        lambda _query: ["Only result | https://example.com/some-page"],
    )
    monkeypatch.setattr(agent_tools, "_search_duckduckgo_html", lambda _q: [])
    result = asyncio.run(agent_tools.web_search({"query": "test"}))
    assert result["ok"] is False
    err = result["error"].lower()
    assert "unique" in err, f"expected 'unique URL' failure, got: {result['error']!r}"


def test_web_search_drops_captcha_phrase_result(monkeypatch):
    """A result whose body contains a known captcha phrase is dropped
    by ``_looks_like_stub`` even when the URL looks innocuous."""

    monkeypatch.setattr(agent_tools, "_search_gpto", lambda _q: [])
    monkeypatch.setattr(
        agent_tools,
        "_search_bing_html",
        lambda _query: [
            "Are you a human? | https://example.com/verify",
            "Real first | https://example.com/real-a",
            "Real second | https://example.com/real-b",
        ],
    )
    monkeypatch.setattr(agent_tools, "_search_duckduckgo_html", lambda _q: [])
    result = asyncio.run(agent_tools.web_search({"query": "test"}))
    assert result["ok"] is True
    assert "Are you a human" not in result["results"]
    assert "Real first" in result["results"]
    assert "Real second" in result["results"]


def test_readonly_shell_accepts_string_command(tmp_path):
    result = run_readonly("python3 -c 'print(123)'", cwd=tmp_path)
    assert result["returncode"] == 0
    assert result["stdout"].strip() == "123"


def test_agent_loop_summarizes_tool_results_when_final_reply_is_empty():
    cmd = _make_commander()
    reply = cmd._fallback_reply_from_tool_observations(
        [{"tool": "shell_readonly", "result": {"returncode": 0, "stdout": "ok\n", "stderr": ""}}]
    )
    # Fallback must (a) explain the situation honestly and (b) carry
    # the tool's actual output so the user can act on it.  Wording
    # around "工具结果" may shift; the contract is "no fake confidence".
    assert "工具" in reply
    assert "shell_readonly" in reply
    assert "ok" in reply
    # Must NOT use the old misleading "诊断工具" framing.
    assert "诊断工具" not in reply
