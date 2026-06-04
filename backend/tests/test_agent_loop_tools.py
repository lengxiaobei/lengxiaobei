import asyncio

from backend.autonomy import tools as agent_tools
from backend.autonomy.tools import register_all, register_dispatcher_tools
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


def test_agent_loop_registers_code_quality_tool():
    cmd = _make_commander()
    register_all(cmd)
    assert "code_quality" in cmd.tools
    assert cmd.tool_specs["code_quality"].category == "code"


def test_agent_loop_tool_docs_include_runtime_categories_and_schemas():
    cmd = _make_commander()
    register_all(cmd)
    docs = cmd._tool_descriptions()
    assert "### code" in docs
    assert "code_quality" in docs


def test_agent_loop_can_import_dispatcher_registry_tools():
    class Registry:
        def describe(self):
            return [
                {"name": "web_fetch", "callable": "fetch"},
                {"name": "code_search", "callable": "search_files"},
                {"name": "browser_search", "callable": "search"},
            ]
    cmd = _make_commander(tool_registry=Registry())
    register_all(cmd)
    register_dispatcher_tools(cmd, _Dispatcher(), Registry())
    assert "web_fetch" in cmd.tools
    assert cmd.tool_specs["web_fetch"].category == "runtime"
    assert "code_search" in cmd.tools
    assert cmd.tool_specs["code_search"].category == "runtime"
    assert "browser_search" in cmd.tools
    assert "打开浏览器" in cmd.tool_specs["browser_search"].description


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
    import asyncio

    def fail(_query):
        raise ConnectionResetError("reset")

    monkeypatch.setattr(agent_tools, "_search_gpto", fail)
    monkeypatch.setattr(agent_tools, "_search_bing_html", lambda _query: ["Bing result https://example.com"])
    monkeypatch.setattr(agent_tools, "_search_duckduckgo_html", lambda _query: [])
    result = asyncio.run(agent_tools.web_search({"query": "test"}))
    assert result["ok"] is True
    assert result["provider"] == "bing"
    assert "Bing result" in result["results"]


def test_readonly_shell_accepts_string_command(tmp_path):
    result = run_readonly("python3 -c 'print(123)'", cwd=tmp_path)
    assert result["returncode"] == 0
    assert result["stdout"].strip() == "123"


def test_agent_loop_summarizes_tool_results_when_final_reply_is_empty():
    cmd = _make_commander()
    reply = cmd._fallback_reply_from_tool_observations(
        [{"tool": "shell_readonly", "result": {"returncode": 0, "stdout": "ok\n", "stderr": ""}}]
    )
    assert "工具结果摘要" in reply
    assert "shell_readonly" in reply
    assert "ok" in reply
