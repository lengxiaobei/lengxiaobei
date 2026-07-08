"""Code engineering tools and workflow engine.

参考来源：Claude Code / Codex / Aider 的工作方式：
1. 读代码理解上下文
2. 规划修改
3. 精确编辑（非全文覆盖）
4. 运行验证（编译/测试）
5. 失败时分析并修复

植入目标：让 lengxiaobei 拥有自我修改源码的能力，不依赖外部 Claude API。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from backend.core.project_checks import project_check_commands
from backend.tools.builtin import filesystem


# ── Low-level code tools ────────────────────────────────────────────

def search_files(pattern: str, path: str = ".", root: Path | None = None) -> dict[str, Any]:
    """Search for a pattern in project files using ripgrep or grep.

    Returns matching lines with file paths and line numbers.
    """
    target_root = root or Path(".")
    target = filesystem._resolve_local_path(path, target_root)

    # Try ripgrep first, fall back to grep
    for cmd_name in ["rg", "grep"]:
        cmd_path = _which(cmd_name)
        if cmd_path:
            break
    else:
        return {"error": "no search tool found (rg or grep)", "matches": []}

    if cmd_name == "rg":
        cmd = [
            str(cmd_path), "-n", "--with-filename", "--color=never", "--max-count", "50",
            "-g", "!*.lock", "-g", "!node_modules", "-g", "!__pycache__",
            pattern, str(target),
        ]
    else:
        cmd = [
            str(cmd_path), "-rn", "--color=never", "--max-count=50",
            "--exclude-dir=node_modules", "--exclude-dir=__pycache__",
            "--exclude-dir=.git", "--exclude=*.lock",
            pattern, str(target),
        ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        matches = []
        for line in result.stdout.strip().split("\n"):
            if not line:
                continue
            # Parse "path:line:text" or "path-line-text" (rg format)
            parts = line.split(":", 2)
            if len(parts) >= 3:
                file_path, lineno, text = parts[0], parts[1], parts[2]
                matches.append({"file": file_path, "line": int(lineno) if lineno.isdigit() else 0, "text": text})
        return {"pattern": pattern, "matches": matches, "total": len(matches)}
    except subprocess.TimeoutExpired:
        return {"error": "search timeout", "matches": []}
    except Exception as exc:
        return {"error": str(exc), "matches": []}


def _which(cmd: str) -> Path | None:
    """Find command in PATH."""
    try:
        result = subprocess.run(["which", cmd], capture_output=True, text=True)
        path = result.stdout.strip()
        return Path(path) if path else None
    except Exception:
        return None


# ── CodeEngineer workflow ───────────────────────────────────────────

@dataclass
class CodeTask:
    """A code modification task."""

    description: str
    target_files: list[str] = field(default_factory=list)
    max_iterations: int = 3


@dataclass
class CodeStep:
    """One step in the code engineering plan."""

    action: str  # "read" | "edit" | "write" | "run" | "verify"
    file: str = ""
    old_string: str = ""
    new_string: str = ""
    command: list[str] = field(default_factory=list)
    reason: str = ""


class CodeEngineer:
    """Software engineering agent inspired by Claude Code / Codex.

    Workflow:
        1. Analyze task with LLM -> generate plan
        2. Execute plan step by step
        3. Run verification (compile / test / lint)
        4. If verification fails, analyze error and retry
        5. Repeat up to max_iterations
    """

    def __init__(
        self,
        project_root: Path,
        llm_chat: Callable[..., Any],
        dispatcher: Any | None = None,
    ):
        self.project_root = Path(project_root)
        self.llm_chat = llm_chat
        self.dispatcher = dispatcher

    async def execute(self, task: CodeTask) -> dict[str, Any]:
        """Execute a code modification task end-to-end."""
        iterations = []
        current_description = task.description

        for i in range(task.max_iterations):
            # Step 1: Plan
            plan = await self._plan(current_description, task.target_files)
            if not plan:
                return {
                    "ok": False,
                    "iterations": iterations,
                    "files_changed": self._files_changed_from_iterations(iterations),
                    "summary": "No executable code plan was generated.",
                    "error": "code_engineer could not produce a concrete edit/write plan",
                }

            # Step 2: Execute plan
            snapshots = self._snapshot_plan_files(plan)
            execution_log = self._execute_plan(plan)
            iteration_changes = self._files_changed_from_execution(execution_log)
            if not iteration_changes:
                verification = self._skipped_verification_no_changes()
                iterations.append({
                    "iteration": i + 1,
                    "plan": [self._step_to_dict(s) for s in plan],
                    "execution": execution_log,
                    "verification": verification,
                })
                current_description = self._build_retry_prompt(
                    task.description, execution_log, verification
                )
                continue

            # Step 3: Verify
            verification = self._verify()
            if not verification.get("ok"):
                rollback = self._restore_snapshots(snapshots, iteration_changes)
                if rollback.get("files"):
                    execution_log.append(rollback)
                    verification = {
                        **verification,
                        "rolled_back_files": rollback.get("files", []),
                    }

            iteration = {
                "iteration": i + 1,
                "plan": [self._step_to_dict(s) for s in plan],
                "execution": execution_log,
                "verification": verification,
            }
            iterations.append(iteration)

            if verification.get("ok"):
                files_changed = self._files_changed_from_iterations(iterations)
                if not files_changed:
                    return {
                        "ok": False,
                        "iterations": iterations,
                        "files_changed": [],
                        "verification": verification,
                        "summary": "Verification passed, but no real source files were changed.",
                        "error": "code_engineer produced no edit/write file changes",
                    }
                return {
                    "ok": True,
                    "iterations": iterations,
                    "files_changed": files_changed,
                    "verification": verification,
                    "summary": f"Task completed in {i + 1} iteration(s)",
                }

            # Prepare for retry with error context
            current_description = self._build_retry_prompt(
                task.description, execution_log, verification
            )

        files_changed = self._files_changed_from_iterations(iterations)
        last_verification = (
            iterations[-1].get("verification")
            if iterations and isinstance(iterations[-1], dict)
            else {}
        )
        last_error = (
            str(last_verification.get("error") or "").strip()
            if isinstance(last_verification, dict)
            else ""
        )
        return {
            "ok": False,
            "iterations": iterations,
            "files_changed": files_changed,
            "verification": last_verification if isinstance(last_verification, dict) else {},
            "summary": f"Task failed after {task.max_iterations} iterations",
            "error": last_error or f"code_engineer failed after {task.max_iterations} iteration(s)",
        }

    # ------------------------------------------------------------------
    # Planning
    # ------------------------------------------------------------------

    async def _plan(self, description: str, target_files: list[str]) -> list[CodeStep]:
        """Use LLM to generate an execution plan."""
        context = self._gather_context(description, target_files)
        prompt = self._planning_prompt(description, context)

        try:
            response = await self.llm_chat(prompt)
        except Exception:
            return []

        plan = self._parse_plan(response)
        if plan:
            return plan
        repair_prompt = self._planning_repair_prompt(description, context, response)
        try:
            repaired = await self.llm_chat(repair_prompt)
        except Exception:
            return []
        return self._parse_plan(repaired)

    def _gather_context(self, description: str, target_files: list[str]) -> str:
        """Read relevant files to provide context for planning."""
        chunks = []
        scan_chars = 50000
        for pattern in target_files[:5]:
            try:
                text = filesystem.read_text(pattern, self.project_root, limit=scan_chars)
                chunks.append(f"--- {pattern} ---\n{self._context_excerpt(text, description)}\n")
            except Exception:
                continue
        if not chunks:
            # Try to find relevant files via search
            search = search_files(description[:30], root=self.project_root)
            for match in (search.get("matches") or [])[:3]:
                file_path = match.get("file", "")
                if file_path:
                    try:
                        rel = str(Path(file_path).relative_to(self.project_root.resolve()))
                        text = filesystem.read_text(rel, self.project_root, limit=2400)
                        chunks.append(f"--- {rel} ---\n{text[:1200]}\n")
                    except Exception:
                        continue
        return "\n".join(chunks) or "No target files provided."

    def _context_excerpt(self, text: str, description: str, max_chars: int = 900) -> str:
        """Keep file context compact while including likely edit locations."""
        head = text[:260]
        markers = self._context_markers(description)
        lines = text.splitlines()
        snippets: list[str] = []
        seen_ranges: list[tuple[int, int]] = []

        lowered_lines = [line.lower() for line in lines]
        lowered_markers = [marker.lower() for marker in markers if marker]
        for marker in lowered_markers:
            for index, line in enumerate(lowered_lines):
                if marker not in line:
                    continue
                start = max(0, index - 2)
                end = min(len(lines), index + 7)
                if any(not (end <= old_start or start >= old_end) for old_start, old_end in seen_ranges):
                    break
                seen_ranges.append((start, end))
                snippets.append(self._marker_snippet(lines, index, start, end))
                break
            if len(snippets) >= 3:
                break

        excerpt = head
        if snippets:
            excerpt = f"{head}\n\n...\n" + "\n\n...\n".join(snippets)
        return excerpt[:max_chars]

    @staticmethod
    def _marker_snippet(lines: list[str], marker_index: int, start: int, end: int) -> str:
        snippet = "\n".join(lines[start:end])
        if len(snippet) <= 520:
            return snippet
        marker_tail = "\n".join(lines[marker_index:end])
        return marker_tail[:520]

    @staticmethod
    def _context_markers(description: str) -> list[str]:
        raw = description or ""
        markers: list[str] = []
        candidates = [
            *re.findall(r"`([^`]{4,80})`", raw),
            *re.findall(r"['\"]([^'\"]{4,80})['\"]", raw),
            *re.findall(r"[A-Za-z_][A-Za-z0-9_]{4,}", raw),
        ]
        for span in re.findall(r"[\u4e00-\u9fff]{2,}", raw):
            if len(span) <= 4:
                candidates.append(span)
                continue
            for size in (4, 3, 2):
                for index in range(0, len(span) - size + 1):
                    candidates.append(span[index:index + size])
        for token in candidates:
            cleaned = token.strip()
            if not cleaned or cleaned in markers:
                continue
            markers.append(cleaned)
            if len(markers) >= 48:
                break
        return markers

    def _planning_prompt(self, description: str, context: str) -> str:
        return (
            "You are a software engineering agent. Analyze the task and generate a precise plan.\n\n"
            f"Task: {description}\n\n"
            f"Relevant code context:\n{context}\n\n"
            "Generate a plan as a JSON array of steps. Each step has:\n"
            '  {"action": "read|edit|write|run|verify", "file": "path", "old_string": "...", "new_string": "...", "command": ["cmd", "args"], "reason": "..."}\n\n'
            "Rules:\n"
            "- Use 'read' to examine files before editing\n"
            "- Use 'edit' with precise old_string/new_string for surgical changes\n"
            "- Use 'write' only for creating new files\n"
            "- Use 'run' for commands like ['python3', 'scripts/check_python_syntax.py', 'backend']\n"
            "- Use 'verify' for test commands\n"
            "- old_string must match exactly once in the file\n"
            "- Do not write audit reports, code snapshots, state files, or data/autonomy artifacts\n"
            'Output ONLY the JSON array, no markdown fences.'
        )

    def _planning_repair_prompt(self, description: str, context: str, previous: str) -> str:
        return (
            "Your previous response was not a JSON execution plan. Convert the task into the required JSON array now.\n\n"
            f"Task: {description}\n\n"
            f"Relevant code context:\n{context}\n\n"
            f"Previous invalid response:\n{previous[:1200]}\n\n"
            "Return ONLY a JSON array. Include at least one edit or write step for source files unless the task is impossible.\n"
            "Allowed actions: read, edit, write, run, verify. No markdown, no explanation."
        )

    def _parse_plan(self, response: str) -> list[CodeStep]:
        """Parse LLM response into a list of CodeSteps."""
        # Strip markdown fences if present
        text = response.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.endswith("```"):
            text = text.rsplit("\n", 1)[0] if "\n" in text else ""
        text = text.strip()

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Try to extract JSON array from text
            match = re.search(r"\[.*\]", text, re.DOTALL)
            if match:
                try:
                    data = json.loads(match.group())
                except json.JSONDecodeError:
                    return []
            else:
                return []

        steps = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            steps.append(CodeStep(
                action=item.get("action", ""),
                file=item.get("file") or item.get("path", ""),
                old_string=item.get("old_string", ""),
                new_string=item.get("new_string", ""),
                command=item.get("command", []),
                reason=item.get("reason", ""),
            ))
        return steps

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def _execute_plan(self, plan: list[CodeStep]) -> list[dict[str, Any]]:
        log = []
        for step in plan:
            result: dict[str, Any] = {"action": step.action, "ok": False}
            try:
                if step.action == "read":
                    content = filesystem.read_text(step.file, self.project_root, limit=12000)
                    result = {"action": "read", "file": step.file, "ok": True, "content_preview": content[:500]}
                elif step.action == "edit":
                    if self._is_self_report_artifact(step.file):
                        result = self._blocked_self_report_result(step)
                        log.append(result)
                        continue
                    if self._looks_like_placeholder_edit(step.new_string):
                        result = self._blocked_placeholder_result(step)
                        log.append(result)
                        continue
                    result = filesystem.edit_text(step.file, step.old_string, step.new_string, self.project_root)
                    result["action"] = "edit"
                    result["file"] = step.file
                    result["ok"] = True
                elif step.action == "write":
                    if self._is_self_report_artifact(step.file):
                        result = self._blocked_self_report_result(step)
                        log.append(result)
                        continue
                    if self._looks_like_placeholder_edit(step.new_string):
                        result = self._blocked_placeholder_result(step)
                        log.append(result)
                        continue
                    result = filesystem.write_text(step.file, step.new_string, self.project_root)
                    result["action"] = "write"
                    result["ok"] = True
                elif step.action == "run":
                    result = self._run_command(step.command)
                    result["action"] = "run"
                elif step.action == "verify":
                    result = self._run_command(step.command)
                    result["action"] = "verify"
                else:
                    result = {"action": step.action, "ok": False, "error": f"unknown action: {step.action}"}
            except Exception as exc:
                result = {"action": step.action, "ok": False, "error": str(exc)}
            log.append(result)
        return log

    def _snapshot_plan_files(self, plan: list[CodeStep]) -> dict[str, dict[str, Any]]:
        snapshots: dict[str, dict[str, Any]] = {}
        for step in plan:
            if step.action not in {"edit", "write"} or not step.file:
                continue
            if step.file in snapshots:
                continue
            target = self._resolve_local_path(step.file)
            if target.exists():
                snapshots[step.file] = {
                    "exists": True,
                    "content": target.read_text(encoding="utf-8", errors="replace"),
                }
            else:
                snapshots[step.file] = {"exists": False, "content": ""}
        return snapshots

    def _restore_snapshots(
        self,
        snapshots: dict[str, dict[str, Any]],
        changed_files: list[str],
    ) -> dict[str, Any]:
        restored: list[str] = []
        for file_path in changed_files:
            snapshot = snapshots.get(file_path)
            if not snapshot:
                continue
            target = self._resolve_local_path(file_path)
            if snapshot.get("exists"):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(snapshot.get("content") or ""), encoding="utf-8")
            elif target.exists():
                target.unlink()
            restored.append(file_path)
        return {"action": "rollback", "ok": True, "files": restored}

    def _resolve_local_path(self, path: str) -> Path:
        expanded = Path(path).expanduser()
        return (expanded if expanded.is_absolute() else self.project_root / expanded).resolve()

    @staticmethod
    def _blocked_self_report_result(step: CodeStep) -> dict[str, Any]:
        return {
            "action": step.action,
            "file": step.file,
            "ok": False,
            "error": "self-report artifacts are not valid code work",
        }

    @staticmethod
    def _blocked_placeholder_result(step: CodeStep) -> dict[str, Any]:
        return {
            "action": step.action,
            "file": step.file,
            "ok": False,
            "error": "placeholder edits are not valid code work",
        }

    @staticmethod
    def _looks_like_placeholder_edit(text: str) -> bool:
        normalized = (text or "").strip().lower()
        return normalized in {
            "placeholder",
            "placeholder_after_read",
            "todo",
            "tbd",
        }

    def _run_command(self, command: list[str]) -> dict[str, Any]:
        """Run a shell command inside the project root."""
        if not command:
            return {"ok": False, "error": "empty command"}
        try:
            result = subprocess.run(
                command,
                cwd=self.project_root,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=60,
            )
            return {
                "ok": result.returncode == 0,
                "command": " ".join(str(part) for part in command),
                "returncode": result.returncode,
                "stdout": result.stdout[:2000],
                "stderr": result.stderr[:2000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "command timeout"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _run_project_check_command(self, command: str, timeout: int) -> dict[str, Any]:
        """Run a fixed project-check command from ``project_checks``."""
        try:
            result = subprocess.run(
                command,
                cwd=self.project_root,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=timeout,
                shell=True,
            )
            return {
                "ok": result.returncode == 0,
                "command": command,
                "returncode": result.returncode,
                "stdout": result.stdout[:2000],
                "stderr": result.stderr[:2000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "command": command, "error": "command timeout"}
        except Exception as exc:
            return {"ok": False, "command": command, "error": str(exc)}

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------

    def _verify(self) -> dict[str, Any]:
        """Run the same project-level checks surfaced by ``project_check``."""
        checks = [
            {
                "name": label,
                "result": self._run_project_check_command(command, timeout),
            }
            for label, command, timeout in project_check_commands("full")
        ]
        ok = all(bool(check["result"].get("ok")) for check in checks)
        return {
            "ok": ok,
            "stage": "project_checks",
            "checks": checks,
        }

    @staticmethod
    def _skipped_verification_no_changes() -> dict[str, Any]:
        return {
            "ok": False,
            "stage": "skipped_no_changes",
            "checks": [],
            "error": "code_engineer produced no edit/write file changes",
        }

    def _build_retry_prompt(self, original: str, execution_log: list[dict[str, Any]], verification: dict[str, Any]) -> str:
        """Build a prompt for retrying with error context."""
        errors = [item for item in execution_log if not item.get("ok")]
        error_text = "\n".join(f"- {e.get('action')}: {e.get('error', 'unknown')}" for e in errors)
        if not error_text:
            error_text = self._verification_error_text(verification)
        return (
            f"Original task: {original}\n\n"
            f"Previous attempt failed with:\n{error_text}\n\n"
            "Please generate a corrected plan."
        )

    def _step_to_dict(self, step: CodeStep) -> dict[str, Any]:
        return {
            "action": step.action,
            "file": step.file,
            "old_string": step.old_string,
            "new_string": step.new_string,
            "command": step.command,
            "reason": step.reason,
        }

    @staticmethod
    def _verification_error_text(verification: dict[str, Any]) -> str:
        for check in verification.get("checks") or []:
            if not isinstance(check, dict):
                continue
            result = check.get("result")
            if not isinstance(result, dict) or result.get("ok"):
                continue
            command = result.get("command") or check.get("name") or "verification"
            stderr = str(result.get("stderr") or "").strip()
            stdout = str(result.get("stdout") or "").strip()
            detail = stderr or stdout or result.get("error") or "failed"
            return f"{command}: {str(detail)[:1600]}"
        return str(verification.get("stderr") or verification.get("error") or "verification failed")

    @staticmethod
    def _files_changed_from_iterations(iterations: list[dict[str, Any]]) -> list[str]:
        changed: list[str] = []
        seen: set[str] = set()
        for iteration in iterations:
            verification = iteration.get("verification") or {}
            if not isinstance(verification, dict) or verification.get("ok") is not True:
                continue
            for value in CodeEngineer._files_changed_from_execution(iteration.get("execution") or []):
                if value in seen:
                    continue
                seen.add(value)
                changed.append(value)
        return changed

    @staticmethod
    def _files_changed_from_execution(execution_log: list[dict[str, Any]]) -> list[str]:
        changed: list[str] = []
        for item in execution_log:
            if not isinstance(item, dict):
                continue
            if item.get("action") not in {"edit", "write"}:
                continue
            if item.get("ok") is not True:
                continue
            path = item.get("file") or item.get("path")
            if not path:
                continue
            value = str(path)
            if CodeEngineer._is_self_report_artifact(value):
                continue
            changed.append(value)
        return changed

    @staticmethod
    def _is_self_report_artifact(path: str) -> bool:
        normalized = path.replace("\\", "/").lower()
        report_names = (
            "code_snapshot.md",
            "capability_analysis.md",
            "reflection_hypotheses.md",
            "audit.jsonl",
            "state.json",
        )
        if any(normalized.endswith(name) for name in report_names):
            return True
        return "/data/autonomy/" in f"/{normalized}"
