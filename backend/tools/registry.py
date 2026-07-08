"""Canonical tool registry for the LengXiaobei backend.

Built-in tools and external capabilities are exposed through one registry, so
Commander and Dispatcher do not import concrete tool implementations directly.
"""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from backend.tools.builtin import browser, filesystem, web
from backend.tools.builtin.code_engineer import CodeEngineer, search_files
from backend.tools.builtin.shell import run_project_command, run_readonly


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
})


class ToolRegistry:
    """Unified tool registry for local and external capabilities."""

    def __init__(
        self,
        project_root: Path,
        memory: Any | None = None,
        vector_store: Any | None = None,
        dispatcher: Any | None = None,
        llm_completer: Callable[[str, str], Awaitable[str]] | None = None,
        llm_router: Any | None = None,
    ):
        self.project_root = Path(project_root)
        self.memory = memory
        self.vector_store = vector_store
        self.dispatcher = dispatcher
        self.llm_completer = llm_completer
        self.llm_router = llm_router
        self._tools: dict[str, Callable[..., Any]] = {}
        self.register("system_status", self._system_status)
        self.register("memory_search", self._memory_search)
        self.register("memory_reindex", self._memory_reindex)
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
        self.register("web_search", self._web_search)
        self.register("web_fetch", web.fetch)
        self.register("browser", browser.open_url)
        self.register("browser_open", browser.open_url)
        self.register("browser_search", browser.search)
        self.register("browser_fetch_text", browser.fetch_text)
        self.register("browser_screenshot", browser.screenshot)

    def bind(
        self,
        *,
        memory: Any | None = None,
        vector_store: Any | None = None,
        dispatcher: Any | None = None,
        llm_router: Any | None = None,
    ) -> None:
        self.memory = memory or self.memory
        self.vector_store = vector_store or self.vector_store
        self.dispatcher = dispatcher or self.dispatcher
        self.llm_router = llm_router or self.llm_router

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
        status: dict[str, Any] = {}
        if self.llm_router is not None:
            try:
                status = self.llm_router.get_status()
            except Exception:
                status = {}
        primary = status.get("primary") if isinstance(status, dict) else None
        providers = status.get("providers") if isinstance(status, dict) else {}
        active = providers.get(primary) if isinstance(providers, dict) and primary else {}
        model_status = {
            "provider": primary,
            "models": list(active.get("models") or []) if isinstance(active, dict) else [],
            "healthy": bool(active.get("healthy")) if isinstance(active, dict) else False,
            "usable": bool(active.get("usable")) if isinstance(active, dict) else False,
            "checked": bool(active.get("last_check")) if isinstance(active, dict) else False,
        }
        return {
            "project_root": str(self.project_root),
            "time": time.time(),
            "tools": visible,
            "model": model_status,
        }

    def _memory_search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        if self.vector_store:
            return self.vector_store.search(query, limit=limit)
        return self.memory.search(query, limit=limit) if self.memory else []

    def _memory_reindex(self, limit: int = 1000) -> dict[str, Any]:
        return self.vector_store.reindex(limit=limit) if self.vector_store else {"status": "unavailable"}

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
        from backend.core import runtime_tools

        return await runtime_tools.web_search({"query": query})
