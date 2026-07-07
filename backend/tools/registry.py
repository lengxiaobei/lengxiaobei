"""Canonical tool registry for the YourAgent backend.

参考来源：OpenClaw 的工具生态：内置工具、动态技能和外部能力都通过 registry 暴露，
Commander/Dispatcher 不直接 import 具体工具。
"""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from backend.agents.local import LocalAgentHub
from backend.tools.builtin import browser, filesystem, web
from backend.tools.builtin.code_engineer import CodeEngineer, search_files
from backend.tools.builtin.send_message import send_message as builtin_send_message
from backend.tools.builtin.shell import run_project_command, run_readonly
from backend.tools.builtin.todo import make_todo_tool


_USER_VISIBLE_TOOL_NAMES = frozenset({
    "system_status",
    "memory_search",
    "filesystem_read",
    "filesystem_write",
    "filesystem_append",
    "filesystem_delete",
    "filesystem_edit",
    "shell_readonly",
    "shell_exec",
    "code_search",
    "list_files",
    "code_engineer",
    "web_search",
    "web_fetch",
    "browser",
    "browser_open",
    "browser_search",
    "browser_fetch_text",
    "browser_screenshot",
    "todo",
    "send_message",
})


class ToolRegistry:
    """统一工具注册表，落地 OpenClaw 风格工具生态。"""

    def __init__(
        self,
        project_root: Path,
        memory: Any | None = None,
        skill_library: Any | None = None,
        vector_store: Any | None = None,
        agent_hub: LocalAgentHub | None = None,
        dispatcher: Any | None = None,
        llm_completer: Callable[[str, str], Awaitable[str]] | None = None,
    ):
        self.project_root = Path(project_root)
        self.memory = memory
        # Hermes-style SKILL.md playbook library.
        self.skill_library = skill_library
        self.vector_store = vector_store
        self.agent_hub = agent_hub or LocalAgentHub()
        self.dispatcher = dispatcher
        self.llm_completer = llm_completer
        self._tools: dict[str, Callable[..., Any]] = {}
        self.register("system_status", self._system_status)
        self.register("memory_search", self._memory_search)
        self.register("memory_reindex", self._memory_reindex)
        # New Hermes-parity SKILL.md interface.  ``skill_execute`` is
        # intentionally removed: skills are now playbooks read into the
        # model context, not callable step lists.
        self.register("skill_list", self._skill_list)
        self.register("skill_view", self._skill_view)
        self.register("skill_reload", self._skill_reload)
        # Phase D 2026-06-04 — agent-owned skill mutation.  Per the
        # design pivot: agent is trusted by default, every mutating
        # action auto-backs-up to data/skills/.backups/<name>-<ts>/ and
        # auto-audits to data/skills/.audit.log so any mistake is one
        # `restore` call away.  No approval / no scanner / no gating.
        self.register("skill_manage", self._skill_manage)
        self.register("skill_backups", self._skill_backups)
        self.register("filesystem_read", self._filesystem_read)
        self.register("filesystem_write", self._filesystem_write)
        self.register("filesystem_append", self._filesystem_append)
        self.register("filesystem_delete", self._filesystem_delete)
        self.register("filesystem_edit", self._filesystem_edit)
        self.register("shell_readonly", self._shell_readonly)
        self.register("shell_exec", self._shell_exec)
        self.register("code_search", self._code_search)
        self.register("list_files", self._list_files)
        self.register("code_engineer", self._code_engineer)
        self.register("local_agent_list", self._local_agent_list)
        self.register("local_agent_describe", self._local_agent_describe)
        self.register("local_agent_run", self._local_agent_run)
        self.register("web_search", self._web_search)
        self.register("web_fetch", web.fetch)
        self.register("browser", browser.open_url)
        self.register("browser_open", browser.open_url)
        self.register("browser_search", browser.search)
        self.register("browser_fetch_text", browser.fetch_text)
        self.register("browser_screenshot", browser.screenshot)
        # Hermes-parity user-interaction tools
        self.register("todo", make_todo_tool(self.project_root))
        self.register("send_message", builtin_send_message)

    def bind(
        self,
        *,
        memory: Any | None = None,
        skill_library: Any | None = None,
        vector_store: Any | None = None,
        agent_hub: LocalAgentHub | None = None,
        dispatcher: Any | None = None,
    ) -> None:
        self.memory = memory or self.memory
        self.skill_library = skill_library or self.skill_library
        self.vector_store = vector_store or self.vector_store
        self.agent_hub = agent_hub or self.agent_hub
        self.dispatcher = dispatcher or self.dispatcher

    def register(self, name: str, func: Callable[..., Any]) -> None:
        self._tools[name] = func

    def get(self, name: str) -> Callable[..., Any] | None:
        return self._tools.get(name)

    def list(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict[str, str]]:
        return [{"name": name, "callable": getattr(func, "__name__", repr(func))} for name, func in sorted(self._tools.items())]

    def _system_status(self) -> dict[str, Any]:
        visible = [name for name in self.list() if name in _USER_VISIBLE_TOOL_NAMES]
        return {"project_root": str(self.project_root), "time": time.time(), "tools": visible}

    def _memory_search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        if self.vector_store:
            return self.vector_store.search(query, limit=limit)
        return self.memory.search(query, limit=limit) if self.memory else []

    def _memory_reindex(self, limit: int = 1000) -> dict[str, Any]:
        return self.vector_store.reindex(limit=limit) if self.vector_store else {"status": "unavailable"}

    def _skill_list(self) -> list[dict[str, Any]]:
        """Return summary (name/description/tags) of every loaded SKILL.md."""
        if not self.skill_library:
            return []
        return [s.to_summary() for s in self.skill_library.all()]

    def _skill_view(self, name: str) -> dict[str, Any]:
        """Return one SKILL.md including its full body for inspection.

        Bumps the usage sidecar (``use_count`` + ``last_used_at``)
        because a ``skill_view`` from the agent loop is, by design,
        the agent actively loading the playbook into context to act on
        it.  Pure UI / curiosity browsing uses ``skill_summary`` (Tier 1)
        which only bumps ``view_count``.
        """
        if not self.skill_library:
            return {"ok": False, "error": "skill library unavailable"}
        skill = self.skill_library.get(name)
        if not skill:
            return {"ok": False, "error": f"skill not found: {name}"}
        # Best-effort telemetry — never let a usage failure poison the
        # actual read.  Per design pivot, the platform never reads this
        # to make decisions; only the agent does.
        try:
            from backend.skills import usage as _skill_usage
            _skill_usage.bump_use(self.skill_library.root, name)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "skill": skill.to_detail()}

    def _skill_reload(self) -> dict[str, Any]:
        """Re-walk ``data/skills/`` and rebuild the in-memory cache."""
        if not self.skill_library:
            return {"ok": False, "error": "skill library unavailable"}
        report = self.skill_library.reload()
        return {"ok": True, **report}

    def _skill_manage(
        self,
        action: str,
        name: str = "",
        body: str = "",
        frontmatter: dict | None = None,
        timestamp: float | None = None,
    ) -> dict[str, Any]:
        """Agent-facing CRUD for SKILL.md playbooks.

        Actions:
          create / edit  — write a SKILL.md (frontmatter dict + body).
                           Existing file is auto-backed-up before
                           overwrite. ``name`` overrides
                           ``frontmatter['name']`` so the folder
                           layout stays canonical.
          delete         — move the skill directory to
                           ``.backups/`` and remove from the live tree.
                           Recoverable via ``action='restore'``.
          restore        — copy a snapshot back into the live tree.
                           Pass ``timestamp`` to pick a specific
                           snapshot; omit for the most recent.

        Every mutating action also appends an audit-log line to
        ``data/skills/.audit.log`` so the trail survives even if the
        cache or HTTP API is misbehaving.

        Design philosophy (2026-06): the agent is trusted by default.
        No approval / scanner / quarantine.  Recovery is the safety
        net, not refusal.
        """
        if not self.skill_library:
            return {"ok": False, "error": "skill library unavailable"}
        if not name:
            return {"ok": False, "error": "name is required"}

        action = (action or "").strip().lower()
        try:
            if action in {"create", "edit"}:
                if not body and not (frontmatter or {}).get("description"):
                    return {
                        "ok": False,
                        "error": "create/edit needs at least frontmatter.description "
                                 "and a non-empty body",
                    }
                return self.skill_library.write_skill(
                    name=name, body=body, frontmatter=frontmatter,
                    origin="agent_foreground",
                )
            if action == "delete":
                return self.skill_library.delete_skill(name, origin="agent_foreground")
            if action == "restore":
                return self.skill_library.restore_skill(
                    name, timestamp=timestamp, origin="agent_foreground",
                )
            return {
                "ok": False,
                "error": f"unknown action {action!r}",
                "valid_actions": ["create", "edit", "delete", "restore"],
            }
        except Exception as exc:  # noqa: BLE001
            # Surface the failure to the agent verbatim — the design
            # pivot says failures are recorded + recoverable, not
            # silently masked.
            return {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "action": action,
                "name": name,
            }

    def _skill_backups(self, name: str | None = None) -> dict[str, Any]:
        """List backup snapshots so the agent can pick a timestamp to
        restore from."""
        if not self.skill_library:
            return {"ok": False, "error": "skill library unavailable"}
        return {"ok": True, "backups": self.skill_library.list_backups(name)}

    def _filesystem_read(self, path: str, limit: int = 12000) -> str:
        # TRUSTED LOCAL RUNTIME POLICY: filesystem helpers accept absolute and
        # ~ paths. ``project_root`` is only the base for relative paths.
        return filesystem.read_text(path=path, root=self.project_root, limit=limit)

    def _filesystem_write(self, path: str, content: str, create_parents: bool = True) -> dict[str, Any]:
        return filesystem.write_text(path=path, content=content, root=self.project_root, create_parents=create_parents)

    def _filesystem_append(self, path: str, content: str, create_parents: bool = True) -> dict[str, Any]:
        return filesystem.append_text(path=path, content=content, root=self.project_root, create_parents=create_parents)

    def _filesystem_delete(self, path: str) -> dict[str, Any]:
        return filesystem.delete_path(path=path, root=self.project_root)

    def _filesystem_edit(self, path: str, old_string: str, new_string: str) -> dict[str, Any]:
        return filesystem.edit_text(path=path, old_string=old_string, new_string=new_string, root=self.project_root)

    def _code_search(self, pattern: str, path: str = ".") -> dict[str, Any]:
        return search_files(pattern=pattern, path=path, root=self.project_root)

    def _list_files(
        self,
        path: str = ".",
        recursive: bool = False,
        max_depth: int | None = None,
        limit: int = 300,
        **_: Any,
    ) -> dict[str, Any]:
        """List local files while tolerating common agent/UI parameters.

        Older callers only sent ``recursive``.  Newer agent prompts and UI
        smoke checks often send ``max_depth``/``limit``; accepting them here
        keeps the public tool contract forgiving without weakening filesystem
        permissions.
        """
        if max_depth is not None:
            recursive = recursive or max_depth > 1
        result = filesystem.list_files(path=path, root=self.project_root, recursive=recursive)
        entries = result.get("entries")
        if isinstance(entries, list):
            if max_depth is not None and max_depth > 0:
                base = str(result.get("path") or "").strip("/")

                def within_depth(entry: dict[str, Any]) -> bool:
                    entry_path = str(entry.get("path") or "").strip("/")
                    rel = entry_path
                    if base and (entry_path == base or entry_path.startswith(f"{base}/")):
                        rel = entry_path[len(base):].strip("/")
                    return (rel.count("/") + 1 if rel else 0) <= max_depth

                entries = [entry for entry in entries if within_depth(entry)]
            result["entries"] = entries[:max(1, int(limit or 300))]
            result["truncated"] = len(entries) > len(result["entries"])
        return result

    async def _code_engineer(self, task: str, target_files: list[str] | None = None, max_iterations: int = 3) -> dict[str, Any]:
        """Execute a code modification task using the CodeEngineer workflow."""
        from backend.tools.builtin.code_engineer import CodeTask

        if self.llm_completer is None:
            return {"ok": False, "error": "llm_completer not configured — code_engineer requires LLM"}

        engineer = CodeEngineer(
            project_root=self.project_root,
            llm_chat=self.llm_completer,
            dispatcher=self.dispatcher,
        )
        ct = CodeTask(description=task, target_files=target_files or [], max_iterations=max_iterations)
        return await engineer.execute(ct)

    def _shell_readonly(self, command: list[str], timeout: int = 30) -> dict[str, Any]:
        return run_readonly(command=command, cwd=self.project_root, timeout=timeout)

    def _shell_exec(self, command: list[str], timeout: int = 60) -> dict[str, Any]:
        return run_project_command(command=command, cwd=self.project_root, timeout=timeout)

    async def _web_search(self, query: str, **_: Any) -> dict[str, Any]:
        """Canonical web_search wrapper used by Commander tool calls."""
        from backend.autonomy import tools as autonomy_tools

        return await autonomy_tools.web_search({"query": query})

    def _local_agent_list(self, refresh: bool = True) -> list[dict[str, Any]]:
        return self.agent_hub.list_agents(refresh=refresh)

    def _local_agent_describe(self, agent_id: str) -> dict[str, Any]:
        return self.agent_hub.describe_agent(agent_id)

    def _local_agent_run(self, agent_id: str, prompt: str, timeout: int = 120) -> dict[str, Any]:
        return self.agent_hub.run_agent(agent_id=agent_id, prompt=prompt, timeout=timeout)
