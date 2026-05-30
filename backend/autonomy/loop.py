"""Autonomous learning and self-improvement loop."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from backend.autonomy.audit import AutonomyAudit
from backend.autonomy.code_quality import run_all_checks
from backend.autonomy.evolver import AutonomyEvolver
from backend.autonomy.executor import AutonomyExecutor
from backend.autonomy.goals import AutonomyGoal, default_goal_dicts
from backend.autonomy.learner import NetworkLearner


class AutonomyEngine:
    """Full project-scoped autonomy loop: learn, plan, execute, verify, evolve."""

    def __init__(
        self,
        data_dir: Path,
        memory: Any,
        dispatcher: Any,
        skill_store: Any,
        logger: Any,
        emit: Any | None = None,
        idle_check: Any | None = None,
        idle_seconds: int = 10 * 60,
        cooldown_seconds: int = 60 * 60,
        daily_budget: int = 4,
    ):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "autonomy"
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.root / "state.json"
        self.memory = memory
        self.dispatcher = dispatcher
        self.skill_store = skill_store
        self.logger = logger
        self.emit = emit
        self.idle_check = idle_check
        self.idle_seconds = idle_seconds
        self.cooldown_seconds = cooldown_seconds
        self.daily_budget = daily_budget
        self.audit = AutonomyAudit(self.root / "audit.jsonl")
        self.learner = NetworkLearner()
        self.executor = AutonomyExecutor(dispatcher)
        self.evolver = AutonomyEvolver(skill_store)
        self.state = self._load_state()
        self._running = False

    def status(self) -> dict[str, Any]:
        return {
            **self.state,
            "audit": self.audit.recent(limit=20),
            "running": self._running,
            "guards": self.guard_status(),
        }

    def guard_status(self) -> dict[str, Any]:
        now = time.time()
        last_run_at = float(self.state.get("last_run_at") or 0)
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        budget_state = self.state.get("daily_budget") or {}
        used = int(budget_state.get("used") or 0) if budget_state.get("date") == today else 0
        idle_for = self.idle_check() if self.idle_check else None
        return {
            "idle_seconds": self.idle_seconds,
            "idle_for_seconds": idle_for,
            "cooldown_seconds": self.cooldown_seconds,
            "cooldown_remaining_seconds": max(0, int(self.cooldown_seconds - (now - last_run_at))) if last_run_at else 0,
            "daily_budget": self.daily_budget,
            "daily_budget_used": used,
        }

    async def tick(self, reason: str = "scheduled", force: bool = False, expensive_checks: bool = False) -> dict[str, Any]:
        guard = self._guard(reason=reason, force=force)
        if not guard["allowed"]:
            skipped = {"status": "skipped", "reason": reason, "guard": guard, "ts": time.time()}
            self.state["last_skip"] = skipped
            self._save_state()
            self.audit.write("tick.skipped", skipped)
            self._emit("autonomy.tick.skipped", skipped)
            return skipped
        self._running = True
        try:
            return await self._run_tick(reason=reason, guard=guard, expensive_checks=expensive_checks, force=force)
        finally:
            self._running = False

    async def _run_tick(self, reason: str, guard: dict[str, Any], expensive_checks: bool, force: bool) -> dict[str, Any]:
        goal = self._select_goal()
        started = time.time()
        event_payload = {"reason": reason, "goal": goal.as_dict(), "guard": guard}
        self._emit("autonomy.tick.started", event_payload)
        self.audit.write("tick.started", event_payload)

        # ── Phase 1: Reflect on past evidence ──
        reflection = self._reflect_on_past(goal)

        # ── Phase 2: Learn from external sources ──
        learning = await self.learner.learn(goal.reference, limit=2)
        learning_nodes = [self._remember_learning(goal, item) for item in learning]
        if reflection:
            reflection_node = self.memory.add_node(
                content=reflection,
                node_type="autonomy_reflection",
                metadata={"goal": goal.id, "attempts": goal.attempts},
                summary=f"Reflection on {goal.id}: {len(goal.evidence)} past attempts analyzed",
            )
            learning_nodes.append(reflection_node)

        roadmap = self._render_roadmap(goal, learning)
        write_result = await self.executor.write_roadmap(roadmap)

        # ── Phase 3: Run checks ──
        if goal.id == "code-quality-self-check":
            checks = self._run_code_quality_checks()
            learning_nodes.append(self._remember_code_quality(goal, checks))
        else:
            checks = await self.executor.run_checks(include_expensive=expensive_checks or force)

        # ── Phase 4: Draft skill (only if none exists yet) ──
        skill = self.evolver.draft_skill_for_goal(goal.as_dict(), learning=learning)

        # ── Phase 5: Auto-promote pending skills when checks pass ──
        promoted = self._auto_promote_skills(goal, checks)

        # ── Phase 6: Execute approved skills and record feedback ──
        pre_snapshot = self._snapshot_project()
        skill_exec_results = await self._execute_approved_skills(goal)
        post_snapshot = self._snapshot_project()
        code_changed = pre_snapshot != post_snapshot
        files_changed = self._diff_snapshots(pre_snapshot, post_snapshot)

        # ── Phase 7: Auto-demote failing skills ──
        demoted = self.skill_store.auto_demote(min_uses=3, min_success_rate=30.0)

        changelog = await self.executor.append_changelog(
            f"\n## {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"- reason: {reason}\n"
            f"- goal: {goal.id} / {goal.title}\n"
            f"- reflection: {reflection[:200] if reflection else 'none'}\n"
            f"- learning_nodes: {[node.get('id') for node in learning_nodes]}\n"
            f"- checks_ok: {checks.get('ok')}\n"
            f"- draft_skill: {skill.get('name')}\n"
            f"- skills_executed: {len(skill_exec_results)}\n"
            f"- skills_promoted: {promoted}\n"
            f"- skills_demoted: {demoted}\n"
            f"- code_changed: {code_changed}\n"
            f"- files_changed: {files_changed}\n"
        )

        goal.attempts += 1
        goal.status = "in_progress"
        goal.evidence.append(
            {
                "ts": time.time(),
                "reason": reason,
                "learning_ok": sum(1 for item in learning if item.get("ok")),
                "checks_ok": checks.get("ok"),
                "skill": skill.get("name"),
                "executed": len(skill_exec_results),
                "promoted": promoted,
                "reflection": (reflection or "")[:200],
                "code_changed": code_changed,
                "files_changed": files_changed,
            }
        )
        self._save_goal(goal)

        result = {
            "status": "completed",
            "goal": goal.as_dict(),
            "reflection": reflection,
            "learning": learning,
            "memory_nodes": learning_nodes,
            "roadmap_write": write_result,
            "checks": checks,
            "draft_skill": skill,
            "skill_executions": skill_exec_results,
            "skills_promoted": promoted,
            "skills_demoted": demoted,
            "code_changed": code_changed,
            "files_changed": files_changed,
            "changelog": changelog,
            "elapsed_ms": round((time.time() - started) * 1000, 3),
        }
        self.state["last_run"] = result
        self.state["last_run_at"] = time.time()
        self.state["run_count"] = int(self.state.get("run_count") or 0) + 1
        self._consume_budget()
        self._save_state()
        self.audit.write("tick.completed", result)
        self._emit("autonomy.tick.completed", result)
        return result

    def _select_goal(self) -> AutonomyGoal:
        goals = [AutonomyGoal.from_dict(item) for item in self.state["goals"]]
        min_attempts = min(g.attempts for g in goals)
        candidates = [g for g in goals if g.attempts == min_attempts]
        candidates.sort(key=lambda g: g.priority)
        run_count = int(self.state.get("run_count") or 0)
        return candidates[run_count % len(candidates)]

    def _reflect_on_past(self, goal: AutonomyGoal) -> str:
        """Analyze past evidence for a goal and produce a concise reflection."""
        evidence = goal.evidence[-10:]
        if not evidence:
            return ""
        total = len(evidence)
        checks_passed = sum(1 for e in evidence if e.get("checks_ok"))
        learning_ok_total = sum(e.get("learning_ok", 0) for e in evidence)
        skills_used = list({e.get("skill") for e in evidence if e.get("skill")})
        executed_total = sum(e.get("executed", 0) for e in evidence)
        code_changed_count = sum(1 for e in evidence if e.get("code_changed"))

        lines = [
            f"Past {total} attempts on '{goal.id}':",
            f"  checks passed: {checks_passed}/{total}",
            f"  learning nodes created: {learning_ok_total}",
            f"  skills executed: {executed_total}",
            f"  code actually changed: {code_changed_count}/{total}",
            f"  skills drafted: {', '.join(skills_used) if skills_used else 'none'}",
        ]

        # Detect patterns in recent attempts
        recent = evidence[-3:]
        recent_ok = [e for e in recent if e.get("checks_ok")]
        recent_fail = [e for e in recent if not e.get("checks_ok")]
        recent_changed = [e for e in recent if e.get("code_changed")]

        if len(recent_ok) == len(recent) and len(recent) >= 2:
            lines.append("  pattern: recent checks ALL pass — stable, try new approaches")
        elif len(recent_fail) == len(recent) and len(recent) >= 2:
            lines.append("  pattern: recent checks ALL fail — investigate root cause before proceeding")

        if len(recent_changed) == 0 and len(recent) >= 2:
            lines.append("  CRITICAL: recent ticks produced ZERO code changes — skill is idempotent, must evolve")

        # Check if skills are being executed (the key learning signal)
        if executed_total == 0 and total >= 3:
            lines.append("  warning: skills never executed — no feedback signal, promote and run skills")

        goal.next_actions = self._derive_next_actions(goal, checks_passed, total, executed_total, code_changed_count)
        return "\n".join(lines)

    def _derive_next_actions(
        self,
        goal: AutonomyGoal,
        checks_passed: int,
        total: int,
        executed: int,
        code_changed_count: int,
    ) -> list[str]:
        """Derive actionable next steps based on evidence analysis."""
        actions = []
        if executed == 0 and total >= 2:
            actions.append("Promote pending skill to approved and execute it next tick")
        if executed > 0 and code_changed_count == 0 and total >= 2:
            actions.append("Evolve approved skills so they make a verifiable project change")
        if checks_passed < total // 2:
            actions.append("Investigate failing checks before drafting new skills")
        if checks_passed >= total - 1 and total >= 3:
            actions.append("Checks stable — experiment with more aggressive improvements")
        if not actions:
            actions = list(goal.next_actions or ["Continue current approach"])
        return actions[:4]

    async def _execute_approved_skills(self, goal: AutonomyGoal) -> list[dict[str, Any]]:
        """Find and execute approved skills matching the current goal."""
        if not self.skill_store:
            return []
        trigger = f"autonomy:{goal.id}"
        all_approved = self.skill_store.find_by_trigger(trigger=trigger, status="approved")
        if not all_approved:
            self.logger.info("No approved skills for goal=%s (trigger=%s)", goal.id, trigger)
            return []
        results = []
        for skill_info in all_approved:
            skill_name = skill_info.get("name")
            if not skill_name:
                continue
            self.logger.info("Executing approved skill: %s for goal=%s", skill_name, goal.id)
            exec_result = await self.dispatcher.dispatch("skill_execute", {"name": skill_name})
            results.append({"skill": skill_name, "result": exec_result})
            self.audit.write("skill.executed", {
                "goal": goal.id,
                "skill": skill_name,
                "ok": exec_result.get("ok"),
            })
        return results

    def _auto_promote_skills(self, goal: AutonomyGoal, checks: dict[str, Any]) -> list[str]:
        """Auto-promote pending skills when recent checks consistently pass."""
        if not checks.get("ok"):
            return []
        recent = goal.evidence[-3:]
        if len(recent) < 2:
            return []
        all_pass = all(e.get("checks_ok") for e in recent)
        if not all_pass:
            return []
        promoted = []
        pending_skills = self.skill_store.find_by_trigger(
            trigger=f"autonomy:{goal.id}", status="pending"
        )
        for skill_info in pending_skills:
            skill_name = skill_info.get("name")
            if not skill_name:
                continue
            result = self.skill_store.review(
                name=skill_name,
                status="approved",
                reviewer="autonomy",
                notes=f"Auto-promoted after {len(recent)} consecutive passing checks",
                evidence=[f"checks_ok on {goal.id} for {len(recent)} ticks"],
                checks=checks,
            )
            if result:
                promoted.append(skill_name)
                self.logger.info("Auto-promoted skill: %s", skill_name)
                self.audit.write("skill.promoted", {
                    "goal": goal.id, "skill": skill_name, "reviewer": "autonomy",
                })
        return promoted

    def _save_goal(self, goal: AutonomyGoal) -> None:
        goals = []
        for item in self.state["goals"]:
            goals.append(goal.as_dict() if item["id"] == goal.id else item)
        self.state["goals"] = goals

    def _run_code_quality_checks(self) -> dict[str, Any]:
        """Run the code quality suite and return results."""
        try:
            result = run_all_checks(self.data_dir.parent)
            self.logger.info("Code quality checks: ok=%s", result.get("ok"))
            return result
        except Exception as exc:
            self.logger.exception("Code quality checks failed: %s", exc)
            return {"ok": False, "error": str(exc), "checks": []}

    def _remember_code_quality(self, goal: AutonomyGoal, checks: dict[str, Any]) -> dict[str, Any]:
        """Record code quality check results into memory."""
        content = (
            f"Autonomy code quality check for {goal.id}\n"
            f"overall_ok: {checks.get('ok')}\n"
            f"timestamp: {checks.get('timestamp')}\n"
            f"details: {json.dumps(checks.get('checks'), ensure_ascii=False, indent=2)}"
        )
        return self.memory.add_node(
            content=content,
            node_type="autonomy_code_quality",
            metadata={"goal": goal.id, "ok": checks.get("ok"), "check_count": len(checks.get("checks", []))},
            summary=f"Code quality: {'pass' if checks.get('ok') else 'fail'} ({len(checks.get('checks', []))} checks)",
        )

    def _remember_learning(self, goal: AutonomyGoal, item: dict[str, Any]) -> dict[str, Any]:
        content = (
            f"Autonomy learning for {goal.reference}/{goal.id}\n"
            f"url: {item.get('url')}\n"
            f"title: {item.get('title')}\n"
            f"ok: {item.get('ok')}\n"
            f"summary: {item.get('summary') or item.get('error')}"
        )
        return self.memory.add_node(
            content=content,
            node_type="autonomy_learning",
            metadata={"goal": goal.id, "reference": goal.reference, "url": item.get("url"), "ok": item.get("ok")},
            summary=f"{goal.reference} learning: {item.get('title')}",
        )

    def _render_roadmap(self, active_goal: AutonomyGoal, learning: list[dict[str, Any]]) -> str:
        lines = [
            "# Autonomy Roadmap",
            "",
            f"Last active goal: `{active_goal.id}` - {active_goal.title}",
            f"Reference: {active_goal.reference}",
            f"Objective: {active_goal.objective}",
            "",
            "## Learning Evidence",
        ]
        for item in learning:
            lines.append(f"- `{item.get('reference')}` {item.get('title')}: {item.get('summary') or item.get('error')}")
        lines.extend(["", "## Backlog"])
        for item in sorted(self.state["goals"], key=lambda row: row["priority"]):
            lines.append(f"- [{item.get('status')}] {item['id']}: {item['objective']}")
        return "\n".join(lines) + "\n"

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
                state.setdefault("goals", default_goal_dicts())
                state.setdefault("run_count", 0)
                state.setdefault("last_run", None)
                state.setdefault("last_run_at", None)
                state.setdefault("daily_budget", {"date": time.strftime("%Y-%m-%d"), "used": 0})
                return state
            except json.JSONDecodeError:
                self.logger.exception("autonomy state is invalid; rebuilding")
        return {"goals": default_goal_dicts(), "run_count": 0, "last_run": None, "last_run_at": None, "daily_budget": {"date": time.strftime("%Y-%m-%d"), "used": 0}}

    def _save_state(self) -> None:
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    def _guard(self, reason: str, force: bool) -> dict[str, Any]:
        now = time.time()
        if force or reason.startswith("manual"):
            return {"allowed": True, "reason": "manual_or_forced", **self.guard_status()}
        idle_for = self.idle_check() if self.idle_check else None
        if idle_for is not None and idle_for < self.idle_seconds:
            return {"allowed": False, "reason": "not_idle", **self.guard_status()}
        last_run_at = float(self.state.get("last_run_at") or 0)
        if last_run_at and now - last_run_at < self.cooldown_seconds:
            return {"allowed": False, "reason": "cooldown", **self.guard_status()}
        if self._budget_used_today() >= self.daily_budget:
            return {"allowed": False, "reason": "daily_budget_exhausted", **self.guard_status()}
        return {"allowed": True, "reason": "guards_passed", **self.guard_status()}

    def _budget_used_today(self) -> int:
        today = time.strftime("%Y-%m-%d")
        budget = self.state.get("daily_budget") or {}
        return int(budget.get("used") or 0) if budget.get("date") == today else 0

    def _consume_budget(self) -> None:
        today = time.strftime("%Y-%m-%d")
        budget = self.state.get("daily_budget") or {}
        used = int(budget.get("used") or 0) if budget.get("date") == today else 0
        self.state["daily_budget"] = {"date": today, "used": used + 1}

    # ── File-change detection ────────────────────────────────────

    _SNAPSHOT_DIRS = ("backend", "frontend/src", "frontend/public", "scripts")
    _SNAPSHOT_ROOT_FILES = {
        "CLAUDE.md",
        "Dockerfile",
        "Makefile",
        "README.md",
        "docker-compose.yml",
        "package.json",
        "pyproject.toml",
        "requirements.txt",
    }
    _SNAPSHOT_EXTS = {
        ".css",
        ".html",
        ".js",
        ".json",
        ".jsonl",
        ".md",
        ".py",
        ".toml",
        ".ts",
        ".tsx",
        ".txt",
        ".yaml",
        ".yml",
    }

    def _snapshot_project(self) -> dict[str, str]:
        """Capture {relative_path: sha256} for project files that matter."""
        snap: dict[str, str] = {}
        root = self.data_dir.parent  # project root
        for rel_path in self._SNAPSHOT_ROOT_FILES:
            fp = root / rel_path
            if fp.is_file():
                try:
                    snap[rel_path] = hashlib.sha256(fp.read_bytes()).hexdigest()[:16]
                except OSError:
                    pass
        for rel_dir in self._SNAPSHOT_DIRS:
            base = root / rel_dir
            if not base.is_dir():
                continue
            for fp in base.rglob("*"):
                if fp.is_file() and fp.suffix in self._SNAPSHOT_EXTS and "__pycache__" not in fp.parts:
                    try:
                        snap[str(fp.relative_to(root))] = hashlib.sha256(fp.read_bytes()).hexdigest()[:16]
                    except OSError:
                        pass
        return snap

    @staticmethod
    def _diff_snapshots(before: dict[str, str], after: dict[str, str]) -> list[str]:
        """Return list of paths that were added, removed, or modified."""
        changed: list[str] = []
        all_paths = set(before) | set(after)
        for p in sorted(all_paths):
            if before.get(p) != after.get(p):
                changed.append(p)
        return changed

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.emit:
            self.emit(event_type, payload)
