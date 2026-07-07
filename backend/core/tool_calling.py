"""Parsing and repair helpers for model-emitted tool calls."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from backend.core.agent_types import TOOL_CALL_RE, XML_TOOL_CALL_RE


TOOL_NAME_ALIASES: dict[str, str] = {
    "planning": "goals",
    "plan": "goals",
    "shell": "shell_readonly",
    "exec": "shell_exec",
    "run": "shell_exec",
    "read": "filesystem_read",
    "write": "filesystem_write",
    "edit": "filesystem_edit",
    "search": "code_search",
    "ls": "list_files",
    "dir": "list_files",
    "fetch": "web_fetch",
    "curl": "shell_readonly",
    "grep": "code_search",
    "cat": "filesystem_read",
    "memory": "memory_search",
    "recall": "memory_recall",
    "status": "system_status",
}


def parse_tool_calls(text: str) -> list[dict[str, Any]]:
    """Parse supported model-agnostic tool-call blocks."""
    calls = []
    for match in TOOL_CALL_RE.finditer(text):
        name = match.group(1).strip()
        args_text = match.group(2).strip()
        calls.append({"name": name, "args": parse_tool_args(args_text)})
    for match in XML_TOOL_CALL_RE.finditer(text):
        name = match.group(1).strip()
        args_text = match.group(2).strip()
        calls.append({"name": name, "args": parse_tool_args(args_text)})
    return calls


def parse_tool_args(args_text: str) -> dict[str, Any]:
    """Parse JSON tool args; preserve malformed args as raw input."""
    try:
        return json.loads(args_text) if args_text else {}
    except json.JSONDecodeError:
        return {"raw_input": args_text}


def repair_tool_name(name: str, available_tool_names: Iterable[str]) -> str | None:
    """Return an exact, alias, or fuzzy tool-name repair if available."""
    available = list(available_tool_names)
    if name in available:
        return name

    alias = TOOL_NAME_ALIASES.get(name.lower())
    if alias in available:
        return alias

    lowered = name.lower()
    for candidate in available:
        candidate_lower = candidate.lower()
        if lowered in candidate_lower or candidate_lower in lowered:
            return candidate

    return None
