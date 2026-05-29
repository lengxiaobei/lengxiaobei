"""Autonomous skill evolution."""

from __future__ import annotations

import time
from typing import Any

from backend.evolution.skill_gen import draft_skill


class AutonomyEvolver:
    def __init__(self, skill_store: Any):
        self.skill_store = skill_store

    def draft_skill_for_goal(self, goal: dict[str, Any], learning: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Draft a skill with executable tool-call steps. Skip if one already exists with real steps."""
        skill_name = f"autonomy_{goal['id']}"

        # Check existing skill — only skip if it has executable (dict) steps
        existing = self.skill_store.load(skill_name)
        if existing:
            steps = existing.get("steps") or []
            has_executable = any(isinstance(s, dict) and s.get("tool") for s in steps)
            if has_executable:
                return existing
            # Old text-only steps — will regenerate below

        # Build EXECUTABLE steps (dict format that _skill_execute can run)
        steps: list[dict[str, Any]] = [
            {
                "tool": "shell_exec",
                "args": {"command": ["python3", "-m", "compileall", "-q", "backend"], "timeout": 120},
            },
        ]

        # Add learning-informed code_search steps to understand the codebase better
        if learning:
            for item in learning:
                if item.get("ok") and item.get("summary"):
                    title = item.get("title", "reference")[:80]
                    summary = item.get("summary", "")[:150]
                    steps.append({
                        "tool": "code_search",
                        "args": {"pattern": goal.get("id", "autonomy").replace("-", "_"), "path": "backend"},
                    })
                    # Also store the learning insight as a memory node
                    steps.append({
                        "tool": "memory_search",
                        "args": {"query": f"{goal.get('id')} {title}", "limit": 3},
                    })

        # Search for related files and store findings
        steps.append({
            "tool": "code_search",
            "args": {"pattern": goal.get("id", "").replace("-", "_"), "path": "backend"},
        })

        # List project structure to understand dependencies
        steps.append({
            "tool": "list_files",
            "args": {"path": "backend/autonomy", "recursive": True},
        })

        # Always end with a compile check to verify nothing broke
        steps.append({
            "tool": "shell_exec",
            "args": {"command": ["python3", "-m", "compileall", "-q", "backend"], "timeout": 60},
        })

        # Include evidence from goal's own history
        evidence_sources = []
        for ev in (goal.get("evidence") or [])[-3:]:
            if ev.get("skill"):
                evidence_sources.append({"goal": goal["id"], "previous_skill": ev["skill"], "ts": ev.get("ts")})

        skill = draft_skill(
            name=skill_name,
            trigger=f"autonomy:{goal['id']}",
            steps=steps,
            source_trace=evidence_sources or [{"goal": goal["id"], "ts": time.time()}],
        )
        self.skill_store.save(skill)
        return skill

