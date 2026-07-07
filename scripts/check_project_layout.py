#!/usr/bin/env python3
"""Validate the LengXiaobei repository layout.

This is a cheap guard against the project root turning into a runtime dump.
It allows source, docs, explicit runtime data, and ignored local tool state;
random top-level reports/screenshots/log folders should fail here.
"""
from __future__ import annotations

from pathlib import Path

ALLOWED_TOP_LEVEL = {
    ".github", "backend", "frontend", "data", "docs", "scripts",
    ".env.example", ".gitignore", ".dockerignore", "README.md", "Dockerfile",
    "docker-compose.yml", "pyproject.toml", "package.json", "package-lock.json",
    "Makefile", "requirements.txt",
    # Common dev-environment entries (gitignored but may exist on disk)
    ".venv", "venv", "node_modules", ".claude", ".env", "CLAUDE.md",
}
REQUIRED = {
    "backend/main.py",
    "backend/config.py",
    "backend/api/routes/conversations.py",
    "backend/api/routes/local_actions.py",
    "backend/core/task_contract.py",
    "backend/core/task_run.py",
    "backend/memory/tree.py",
    "backend/skills/loader.py",
    "backend/tools/registry.py",
    "frontend/src/api/client.ts",
    "frontend/src/pages/ChatPage.tsx",
    "frontend/src/components/Chat/MessageList.tsx",
    "frontend/src/components/Chat/InputArea.tsx",
    "docs/EXECUTION-KERNEL-REBUILD.md",
    "docs/PRUNE-AUDIT.md",
    "data/sqlite/.gitkeep",
}

FORBIDDEN_TOP_LEVEL = {
    "MEMORY.md",
    "PARITY_ROADMAP.md",
    "output",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".playwright-cli",
    ".autonomy",
    "tmp",
}


def main() -> int:
    root = Path.cwd()
    errors: list[str] = []
    for child in root.iterdir():
        if child.name == ".git":
            continue
        if child.name in FORBIDDEN_TOP_LEVEL:
            errors.append(f"forbidden top-level runtime/history artifact: {child.name}")
            continue
        if child.name not in ALLOWED_TOP_LEVEL:
            errors.append(f"unexpected top-level entry: {child.name}")
    for rel in REQUIRED:
        if not (root / rel).exists():
            errors.append(f"missing required entry: {rel}")
    if errors:
        print("Layout check failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    print("Layout check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
