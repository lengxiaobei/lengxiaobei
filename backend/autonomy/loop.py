"""Autonomous learning and self-improvement loop.

Combines goal-driven autonomy (learn, plan, execute, verify, evolve) with
intensive burn-style self-evolution cycles (code review, LLM skill generation,
pending review queue).  The former is triggered by ``tick()``, the latter by
``sprint()``.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from backend.autonomy.audit import AutonomyAudit
from backend.autonomy.code_quality import run_all_checks
from backend.autonomy.evolver import AutonomyEvolver
from backend.autonomy.executor import AutonomyExecutor
from backend.autonomy.goals import AutonomyGoal, default_goal_dicts
from backend.autonomy.impact import (
    build_impact_report,
    goal_status_summary,
    is_goal_stalled,
)
from backend.autonomy.learner import NetworkLearner
from backend.evolution.pending_review import PendingReviewQueue

# Default quality threshold for auto-approving generated skills.
DEFAULT_QUALITY_THRESHOLD = 0.6


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 3)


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
        llm_completer: Any | None = None,
        quality_threshold: float = DEFAULT_QUALITY_THRESHOLD,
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
        self.llm_completer = llm_completer
        self.quality_threshold = quality_threshold
        self.audit = AutonomyAudit(self.root / "audit.jsonl")
        self.learner = NetworkLearner()
        self.executor = AutonomyExecutor(dispatcher)
        self.evolver = AutonomyEvolver(skill_store)
        self.review_queue = PendingReviewQueue(self.data_dir / "burn_pending.json")
        self.state = self._load_state()
        self._running = False
        self.total_tokens: int = 0

    def status(self) -> dict[str, Any]:
        goals = self.state.get("goals", [])
        # Lazy auto-pause: if a goal is stalled but still marked in_progress,
        # surface that in the API response (and persist) so the dashboard
        # doesn't lie.  The next tick will only run active goals anyway.
        now_stuck: list[str] = []
        for g in goals:
            if g.get("status") != "in_progress":
                continue
            if is_goal_stalled(g, window=5):
                g["status"] = "auto_paused"
                now_stuck.append(g.get("id", "?"))
        if now_stuck:
            self.state["goals"] = goals
            self._save_state()
            for gid in now_stuck:
                self.audit.write("goal.auto_paused_lazy", {
                    "goal": gid,
                    "reason": "stalled (caught by status() check)",
                    "window": 5,
                })
        goal_summaries = [
            {**g, "impact_summary": goal_status_summary(g)}
            for g in goals
        ]
        return {
            **self.state,
            "goals": goal_summaries,
            "audit": self.audit.recent(limit=20),
            "running": self._running,
            "guards": self.guard_status(),
            "total_tokens": self.total_tokens,
            "pending_review_count": len(self.review_queue.pending()),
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
        # Hard gate FIRST: refuse to run if NO goal is in a runnable state.
        # Manual ticks used to silently fall back to "all goals" (incl.
        # completed/abandoned) inside _select_goal and then flip the picked
        # one back to in_progress — a quiet way to revive terminal goals.
        # We now return a clean no-op so callers see exactly why nothing
        # happened (and the standard guard's vaguer "no_active_goals" reason
        # never has to surface).
        if not self._has_active_goal():
            no_op = {
                "status": "no_runnable_goals",
                "reason": reason,
                "ts": time.time(),
                "message": (
                    "All goals are paused / auto_paused / completed / abandoned. "
                    "Resume one, or create a new goal via POST /api/autonomy/goals."
                ),
            }
            self.state["last_skip"] = no_op
            self._save_state()
            self.audit.write("tick.no_runnable_goals", no_op)
            self._emit("autonomy.tick.no_runnable_goals", no_op)
            return no_op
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

        # ── Phase 6.5: Classify the change so we know if we did real work ──
        impact = build_impact_report(files_changed)
        # After a tick, the snapshot file itself will have been written
        # by the executor's code_snapshot.md step, so it shows up as a
        # self_ref — that's correct, it's bookkeeping.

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
            f"- productive: {impact.is_productive()}\n"
            f"- tests_added: {len(impact.tests_added)}\n"
            f"- real_changes: {len(impact.bugs_fixed) + len(impact.features)}\n"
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
                "impact": impact.to_dict(),
            }
        )

        # ── Phase 7.5: Stall detection — if last N ticks all unproductive, pause ──
        stalled = is_goal_stalled(goal.as_dict(), window=5)
        auto_paused = False
        if stalled and goal.status == "in_progress":
            goal.status = "auto_paused"
            auto_paused = True
            self.audit.write("goal.auto_paused", {
                "goal": goal.id,
                "reason": "stalled",
                "window": 5,
                "summary": goal_status_summary(goal.as_dict()),
            })
            self.logger.warning(
                "Auto-pausing goal %s after %d ticks of zero productive impact",
                goal.id, goal.attempts,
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
            "impact": impact.to_dict(),
            "auto_paused": auto_paused,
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
        # Skip paused / completed / abandoned / auto_paused goals so we don't
        # waste daily_budget on a goal the user has explicitly retired or the
        # engine has demonstrably been spinning on.
        all_goals = [AutonomyGoal.from_dict(item) for item in self.state["goals"]]
        active = [g for g in all_goals if g.status not in ("paused", "completed", "auto_paused", "abandoned")]
        if not active:
            raise RuntimeError("no active autonomy goals")
        # Prefer goals that haven't been auto-paused for being stalled.
        # Among the rest, pick the least-attempted first.
        min_attempts = min(g.attempts for g in active)
        candidates = [g for g in active if g.attempts == min_attempts]
        candidates.sort(key=lambda g: g.priority)
        run_count = int(self.state.get("run_count") or 0)
        return candidates[run_count % len(candidates)]

    def _has_active_goal(self) -> bool:
        return any(
            item.get("status") not in ("paused", "completed", "auto_paused", "abandoned")
            for item in self.state.get("goals", [])
        )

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
        if self.state.get("paused"):
            return {"allowed": False, "reason": "paused", **self.guard_status()}
        if not self._has_active_goal():
            return {"allowed": False, "reason": "no_active_goals", **self.guard_status()}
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

    # ── Sprint (intensive burn-style cycles) ───────────────────────

    async def sprint(self, cycles: int = 3, force: bool = True, dry_run: bool = True) -> dict[str, Any]:
        """Run intensive self-evolution cycles (formerly BurnEngine.sprint)."""
        started = time.time()
        session_id = f"burn_{int(started)}"
        cycle_results = []
        estimated_tokens = 0

        for i in range(cycles):
            cycle = await self._run_burn_cycle(i + 1, cycles, force=force, dry_run=dry_run)
            cycle_results.append(cycle)
            estimated_tokens += cycle.get("estimated_tokens", 0)

        self.total_tokens += estimated_tokens

        result = {
            "id": session_id,
            "started_at": started,
            "cycles": cycle_results,
            "estimated_tokens": estimated_tokens,
            "status": "completed",
            "elapsed_ms": round((time.time() - started) * 1000),
        }
        self.audit.write("sprint.completed", result)
        self._emit("autonomy.sprint.completed", result)
        return result

    async def _run_burn_cycle(self, index: int, total: int, force: bool, dry_run: bool = True) -> dict[str, Any]:
        cycle_start = time.time()
        results: dict[str, Any] = {"index": index, "steps": {}, "dry_run": dry_run}
        estimated_tokens = 0

        try:
            review = await self._code_review_and_fix(dry_run=dry_run)
            results["steps"]["code_review_and_fix"] = review
            estimated_tokens += review.get("estimated_tokens", 0)

            gen = await self._generate_skill_with_llm(dry_run=dry_run)
            results["steps"]["skill_gen_approve_execute"] = gen
            estimated_tokens += gen.get("estimated_tokens", 0)

            deep = await self._deep_reflection_and_approve(dry_run=dry_run)
            results["steps"]["deep_reflection_approve"] = deep
            estimated_tokens += deep.get("estimated_tokens", 0)

            plan = await self._plan_and_inject_goals(dry_run=dry_run)
            results["steps"]["goal_planning_inject"] = plan
            estimated_tokens += plan.get("estimated_tokens", 0)
        except Exception as exc:
            self.logger.exception("burn cycle %s failed", index)
            results["error"] = str(exc)

        results["estimated_tokens"] = estimated_tokens
        results["elapsed_ms"] = round((time.time() - cycle_start) * 1000)
        return results

    # ── Code review → generate diff → apply to files ──────────────

    async def _code_review_and_fix(self, dry_run: bool = True) -> dict[str, Any]:
        project_root = self.data_dir.parent
        py_files = sorted(project_root.rglob("backend/**/*.py"))[:15]
        file_map: dict[str, str] = {}
        for path in py_files[:6]:
            try:
                file_map[path.name] = path.read_text()
            except Exception:
                continue

        if not file_map:
            return {"ok": False, "summary": "无代码可分析", "estimated_tokens": 0}

        code_block = "\n\n".join(f"### {name}\n{content[:2000]}" for name, content in file_map.items())
        prompt = f"""你是冷小北的代码改进引擎。审查以下文件，找出可以立即改进的地方，给出具体的修改方案。

{code_block[:8000]}

返回 JSON（只返回 JSON）：
{{
  "changes": [
    {{
      "file": "文件名",
      "reason": "改进原因",
      "old_lines": "需要替换的原始代码（精确匹配）",
      "new_lines": "替换后的新代码"
    }}
  ]
}}

只返回可以安全自动应用的改进：添加错误处理、改进日志、优化性能、修复小bug。不要改核心架构。"""

        try:
            reply = await self._call_llm(prompt, system="你是冷小北的代码改进引擎。给出精确、安全、可自动应用的代码修改。")
            tokens = _estimate_tokens(prompt) + _estimate_tokens(reply)
            parsed = self._safe_json(reply)
            changes = parsed.get("changes", [])

            if dry_run:
                for change in changes:
                    self.review_queue.add("code_change", change)
                summary = f"代码审查完成（dry-run）：{len(changes)} 个改进点已加入待审队列"
                self.memory.add_node(content=summary, node_type="burn_code_fix_dry", metadata={"changes": changes}, summary=summary[:180])
                return {"ok": True, "summary": summary, "changes": changes, "dry_run": True, "estimated_tokens": tokens}

            applied = []
            for change in changes:
                result = self._apply_code_change(change)
                applied.append(result)
            ok_count = sum(1 for item in applied if item.get("ok"))
            summary = f"代码审查完成：{len(applied)} 个改进点，成功应用 {ok_count} 个"
            self.memory.add_node(content=summary, node_type="burn_code_fix", metadata={"changes": applied}, summary=summary[:180])
            return {"ok": True, "summary": summary, "changes": applied, "estimated_tokens": tokens}
        except Exception as exc:
            return {"ok": False, "summary": str(exc), "estimated_tokens": _estimate_tokens(prompt)}

    def _apply_code_change(self, change: dict[str, Any]) -> dict[str, Any]:
        project_root = self.data_dir.parent
        filename = str(change.get("file", "")).strip()
        old_lines = str(change.get("old_lines", "")).strip()
        new_lines = str(change.get("new_lines", "")).strip()
        if not filename or not old_lines:
            return {"ok": False, "file": filename, "reason": "missing file or old_lines"}

        target = None
        for p in project_root.rglob(f"backend/**/{filename}"):
            target = p
            break
        if not target:
            return {"ok": False, "file": filename, "reason": "file not found"}

        try:
            content = target.read_text()
            if old_lines not in content:
                return {"ok": False, "file": filename, "reason": "old_lines not found in file"}
            new_content = content.replace(old_lines, new_lines, 1)
            if new_content == content:
                return {"ok": False, "file": filename, "reason": "no change made"}
            target.write_text(new_content)
            return {"ok": True, "file": str(target.relative_to(project_root)), "reason": change.get("reason", "auto-fix")}
        except Exception as exc:
            return {"ok": False, "file": filename, "reason": str(exc)}

    # ── LLM-based skill generation ────────────────────────────────

    async def _generate_skill_with_llm(self, dry_run: bool = True) -> dict[str, Any]:
        existing = self.skill_store.list()
        names = [item.get("name", "") for item in existing[:15]]
        trace_text = json.dumps(self.dispatcher.recent_traces(limit=10), ensure_ascii=False, indent=2)

        prompt = f"""现有技能：{json.dumps(names, ensure_ascii=False)}
最近执行轨迹：{trace_text[:3000]}

根据轨迹中的失败和成功模式，生成一个可执行的技能。技能步骤只能使用以下工具：filesystem_read, filesystem_write, filesystem_append, shell_readonly, shell_exec, memory_search, skill_list, system_status。

返回 JSON（只返回 JSON）：
{{
  "name": "技能名",
  "trigger": "触发词",
  "steps": [{{"tool": "工具名", "args": {{"参数": "值"}}}}],
  "description": "技能说明"
}}"""

        try:
            reply = await self._call_llm(prompt, system="你是冷小北的技能生成器。生成可用系统工具立即执行的技能。")
            tokens = _estimate_tokens(prompt) + _estimate_tokens(reply)
            parsed = self._safe_json(reply)
            if not parsed.get("name") or not parsed.get("steps"):
                return {"ok": False, "summary": "未生成有效技能", "estimated_tokens": tokens}

            evaluation = self._evaluate_skill_quality(parsed)
            score = evaluation["score"]
            passed = evaluation["passed"]
            reason = evaluation["reason"]
            self.logger.info(
                "burn skill quality gate: name=%s score=%.2f passed=%s — %s",
                parsed.get("name"), score, passed, reason,
            )

            name = self._safe_name(parsed["name"])
            steps = parsed["steps"]

            if dry_run:
                self.review_queue.add("skill", {
                    "name": name, "trigger": parsed.get("trigger", "manual"),
                    "steps": steps, "description": parsed.get("description", ""),
                    "quality_score": score, "quality_reason": reason,
                })
                summary = f"技能 {name} 已生成（dry-run），评分 {score:.0%}，已加入待审队列"
                self.memory.add_node(
                    content=json.dumps(evaluation, ensure_ascii=False),
                    node_type="burn_skill_dry",
                    metadata={"skill": name, "score": score},
                    summary=summary[:180],
                )
                return {
                    "ok": True, "skill": name, "queued_for_review": True, "dry_run": True,
                    "evaluation": evaluation, "summary": summary, "estimated_tokens": tokens,
                }

            if not passed:
                skill = {
                    "name": name, "trigger": parsed.get("trigger", "manual"),
                    "steps": steps, "status": "pending",
                    "reference_agent": "MiMo-Burn", "description": parsed.get("description", ""),
                    "quality_score": score, "quality_reason": reason,
                }
                self.skill_store.save(skill)
                self.skill_store.set_status(name, "pending")
                summary = f"技能 {name} 已生成但未通过质量门控（{reason}），已加入审查队列"
                self.memory.add_node(
                    content=json.dumps(evaluation, ensure_ascii=False),
                    node_type="burn_skill_queued",
                    metadata={"skill": name, "score": score},
                    summary=summary[:180],
                )
                return {
                    "ok": True, "skill": name, "queued_for_review": True,
                    "evaluation": evaluation, "summary": summary, "estimated_tokens": tokens,
                }

            skill = {
                "name": name, "trigger": parsed.get("trigger", "manual"),
                "steps": steps, "status": "approved",
                "reference_agent": "MiMo-Burn", "description": parsed.get("description", ""),
                "quality_score": score, "quality_reason": reason,
            }
            self.skill_store.save(skill)
            self.skill_store.set_status(name, "approved")

            exec_result = await self._execute_skill_steps(steps)
            summary = f"技能 {name} 通过质量门控（评分 {score:.0%}）已审批并执行：{'成功' if exec_result.get('ok') else '部分失败'}"
            self.memory.add_node(content=json.dumps(exec_result, ensure_ascii=False), node_type="burn_skill_exec", metadata={"skill": name, "score": score}, summary=summary[:180])
            return {"ok": True, "skill": name, "executed": exec_result, "evaluation": evaluation, "estimated_tokens": tokens}
        except Exception as exc:
            return {"ok": False, "summary": str(exc), "estimated_tokens": 0}

    async def _execute_skill_steps(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        results = []
        ok = True
        for step in steps:
            tool = str(step.get("tool", ""))
            args = dict(step.get("args", {}))
            if not tool:
                results.append({"ok": False, "error": "no tool specified"})
                ok = False
                continue
            try:
                obs = await self.dispatcher.dispatch(tool, args)
                results.append(obs)
                if not obs.get("ok"):
                    ok = False
            except Exception as exc:
                results.append({"ok": False, "error": str(exc)})
                ok = False
        return {"ok": ok, "results": results}

    # ── Deep reflection → auto-approve pending skills ─────────────

    async def _deep_reflection_and_approve(self, dry_run: bool = True) -> dict[str, Any]:
        pending = self.skill_store.list(status="pending")
        traces = self.dispatcher.recent_traces(limit=20)
        trace_text = json.dumps(traces, ensure_ascii=False, indent=2)

        pending_list = [
            {
                "name": s.get("name"),
                "trigger": s.get("trigger"),
                "steps": str(s.get("body", s).get("steps", "")[:200]),
            }
            for s in pending[:8]
        ]
        prompt = f"""审查以下 pending 技能，决定哪些可以自动审批执行。

Pending 技能：{json.dumps(pending_list, ensure_ascii=False)}
最近轨迹：{trace_text[:2000]}

返回 JSON（只返回 JSON）：
{{
  "approve": ["可以审批的技能名列表"],
  "reject": ["应该拒绝的技能名列表"],
  "reason": "审批理由"
}}"""

        try:
            reply = await self._call_llm(prompt, system="你是冷小北的技能审批引擎。安全第一，只审批低风险技能。")
            tokens = _estimate_tokens(prompt) + _estimate_tokens(reply)
            parsed = self._safe_json(reply)
            approved_names = parsed.get("approve", [])
            reason = parsed.get("reason", "")

            if dry_run:
                summary = f"深度反思完成（dry-run）：建议审批 {len(approved_names)} 个技能，理由：{reason}"
                self.memory.add_node(
                    content=json.dumps(parsed, ensure_ascii=False),
                    node_type="burn_reflection_dry",
                    metadata={"approved": approved_names},
                    summary=summary[:180],
                )
                return {"ok": True, "summary": summary, "would_approve": approved_names, "dry_run": True, "estimated_tokens": tokens}

            results = []
            for name in approved_names:
                skill = self.skill_store.load(name)
                if not skill:
                    results.append({"name": name, "ok": False, "reason": "not found"})
                    continue
                self.skill_store.set_status(name, "approved")
                exec_r = await self._execute_skill_steps(skill.get("steps", []))
                results.append({"name": name, "ok": True, "executed": exec_r})
            summary = f"自动审批 {len(approved_names)} 个技能，执行完成"
            return {"ok": True, "summary": summary, "approved": results, "estimated_tokens": tokens}
        except Exception as exc:
            return {"ok": False, "summary": str(exc), "estimated_tokens": 0}

    # ── Plan goals → inject into autonomy state ───────────────────

    async def _plan_and_inject_goals(self, dry_run: bool = True) -> dict[str, Any]:
        current_goals = self.state.get("goals", [])

        prompt = f"""当前自治目标：{json.dumps([g.get('id','') for g in current_goals[:10]], ensure_ascii=False)}

你是冷小北的进化规划器。基于当前项目状态，提出 2 个新的自治目标。

当前项目是 LengXiaobei，一个本地 Agent 总控系统。项目结构：backend/（Python FastAPI），frontend/（React TypeScript），对接 OpenClaw/Hermes/OpenHuman。

返回 JSON（只返回 JSON）：
{{
  "goals": [
    {{"id": "goal-id", "title": "目标标题", "objective": "目标描述", "reference": "OpenClaw/Hermes/OpenHuman", "priority": 10, "next_actions": ["具体可执行步骤"]}}
  ]
}}"""

        try:
            reply = await self._call_llm(prompt, system="你是冷小北的进化规划器。生成具体、可执行的自治目标。")
            tokens = _estimate_tokens(prompt) + _estimate_tokens(reply)
            parsed = self._safe_json(reply)
            new_goals = parsed.get("goals", [])
            if not new_goals:
                return {"ok": False, "summary": "未生成新目标", "estimated_tokens": tokens}

            if dry_run:
                for goal in new_goals:
                    self.review_queue.add("goal", goal)
                summary = f"目标规划完成（dry-run）：{len(new_goals)} 个目标已加入待审队列"
                self.memory.add_node(content=json.dumps(new_goals, ensure_ascii=False), node_type="burn_goals_dry", metadata={"source": "autonomy"}, summary=summary[:180])
                return {"ok": True, "summary": summary, "goals": new_goals, "dry_run": True, "estimated_tokens": tokens}

            existing_ids = {g.get("id") for g in self.state.get("goals", [])}
            for goal in new_goals:
                goal.setdefault("status", "pending")
                goal.setdefault("attempts", 0)
                goal.setdefault("evidence", [])
                if goal["id"] not in existing_ids:
                    self.state["goals"].append(goal)
                    existing_ids.add(goal["id"])
            self._save_state()

            summary = f"已注入 {len(new_goals)} 个新自治目标"
            self.memory.add_node(content=json.dumps(new_goals, ensure_ascii=False), node_type="burn_goals", metadata={"source": "autonomy"}, summary=summary[:180])
            return {"ok": True, "summary": summary, "goals": new_goals, "estimated_tokens": tokens}
        except Exception as exc:
            return {"ok": False, "summary": str(exc), "estimated_tokens": 0}

    # ── Pending review queue (approve / reject) ───────────────────

    def pending_review(self) -> list[dict[str, Any]]:
        """Return all pending changes for human review."""
        return self.review_queue.pending()

    async def approve(self, indices: list[int] | None = None, confirm_all: bool = False) -> dict[str, Any]:
        """Apply pending changes. Must pass explicit indices or confirm_all=True."""
        try:
            to_apply, remaining = self.review_queue.approve(indices=indices, confirm_all=confirm_all)
        except ValueError as exc:
            return {"ok": False, "summary": str(exc), "pending_count": len(self.review_queue.pending())}

        if not to_apply:
            return {"ok": True, "summary": "无待审项目", "applied": 0}

        applied = []
        final_remaining = list(remaining)
        for i, item in enumerate(to_apply):
            try:
                result = await self._apply_pending_item(item)
                applied.append({"type": item["type"], "result": result})
            except Exception as exc:
                applied.append({"type": item["type"], "ok": False, "error": str(exc)})
                final_remaining.append(item)

        self.review_queue.save(final_remaining)
        summary = f"审批完成：{len(applied)} 个项目已处理，{len(final_remaining)} 个仍在队列"
        return {"ok": True, "summary": summary, "applied": applied, "remaining": len(final_remaining)}

    async def reject(self, indices: list[int] | None = None) -> dict[str, Any]:
        """Reject (remove) pending changes without applying."""
        removed = self.review_queue.reject(indices=indices)
        return {"ok": True, "summary": f"已拒绝 {removed} 个项目"}

    async def _apply_pending_item(self, item: dict[str, Any]) -> dict[str, Any]:
        """Apply a single pending review item."""
        item_type = item["type"]
        data = item["data"]

        if item_type == "code_change":
            return self._apply_code_change(data)

        elif item_type == "skill":
            name = data["name"]
            skill = {
                "name": name, "trigger": data.get("trigger", "manual"),
                "steps": data.get("steps", []), "status": "approved",
                "reference_agent": "MiMo-Burn", "description": data.get("description", ""),
                "quality_score": data.get("quality_score", 0), "quality_reason": data.get("quality_reason", ""),
            }
            self.skill_store.save(skill)
            self.skill_store.set_status(name, "approved")
            exec_result = await self._execute_skill_steps(data.get("steps", []))
            return {"ok": True, "skill": name, "executed": exec_result}

        elif item_type == "goal":
            goal = data
            goal.setdefault("status", "pending")
            goal.setdefault("attempts", 0)
            goal.setdefault("evidence", [])
            existing_ids = {g.get("id") for g in self.state.get("goals", [])}
            if goal["id"] not in existing_ids:
                self.state["goals"].append(goal)
            self._save_state()
            return {"ok": True, "goal": goal.get("id")}

        return {"ok": False, "reason": f"unknown type: {item_type}"}

    # ── Skill quality evaluation ──────────────────────────────────

    def _evaluate_skill_quality(self, parsed: dict[str, Any]) -> dict[str, Any]:
        from backend.evolution.evaluator import staged_quality

        name = str(parsed.get("name", "")).strip()
        steps = parsed.get("steps", [])
        description = str(parsed.get("description", "")).strip()
        trigger = str(parsed.get("trigger", "")).strip()

        syntax_ok = bool(name) and isinstance(steps, list) and len(steps) > 0

        placeholder_names = {"技能名", "skill_name", "new_skill", "test", "untitled", ""}
        function_exists = (
            syntax_ok
            and name.lower() not in placeholder_names
            and len(name) >= 2
        )

        callable_ok = function_exists and all(
            bool(str(step.get("tool", "")).strip()) for step in steps
        )

        placeholder_descs = {"技能说明", "skill description", "description", ""}
        semantic_ok = (
            callable_ok
            and description.lower() not in placeholder_descs
            and len(description) >= 4
            and len(trigger) >= 1
        )

        known_tools: set[str] = set()
        if hasattr(self.dispatcher, "list_tools"):
            try:
                known_tools = set(self.dispatcher.list_tools())
            except Exception:
                pass
        if known_tools and callable_ok:
            integrated_ok = all(
                str(step.get("tool", "")).strip() in known_tools for step in steps
            )
        else:
            integrated_ok = callable_ok

        signals = staged_quality(
            syntax_ok=syntax_ok,
            function_exists=function_exists,
            callable_ok=callable_ok,
            semantic_ok=semantic_ok,
            integrated_ok=integrated_ok,
        )

        passed_count = sum(1 for v in signals.values() if v)
        score = passed_count / len(signals)
        passed = score >= self.quality_threshold

        failed = [k for k, v in signals.items() if not v]
        if passed:
            reason = f"质量评分 {score:.0%}（{passed_count}/5 信号通过），达到阈值 {self.quality_threshold:.0%}，自动审批"
        else:
            reason = f"质量评分 {score:.0%}（{passed_count}/5 信号通过），低于阈值 {self.quality_threshold:.0%}，加入审查队列。未通过：{', '.join(failed)}"

        return {"signals": signals, "score": score, "passed": passed, "reason": reason}

    # ── Helpers ───────────────────────────────────────────────────

    async def _call_llm(self, prompt: str, system: str = "") -> str:
        if not self.llm_completer:
            raise RuntimeError("No llm_completer configured on AutonomyEngine")
        return await self.llm_completer(prompt, system=system)

    @staticmethod
    def _safe_json(text: str) -> dict[str, Any]:
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        return json.loads(text)

    @staticmethod
    def _safe_name(name: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_")[:80] or "burn_skill"
