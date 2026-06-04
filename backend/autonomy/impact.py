"""Impact tracking for the autonomy engine.

The old loop counted "files_changed" without checking whether those files
were the engine's own data dir, or whether anything the engine did was
actually useful.  This module categorizes every change so we can tell
the difference between "wrote a markdown report about itself" and
"fixed a real bug in the product code".

File change categories:
  self_ref     - autonomy's own bookkeeping (audit, snapshots, reports)
  test_added   - new test file appeared
  bug_fix      - real backend/frontend file changed, not in autonomy/
  feature      - real product file changed
  docs_only    - markdown / rst / txt outside data/autonomy/
  dep          - requirements.txt / package.json / pyproject.toml
  unknown      - anything we couldn't classify

The engine uses these categories to decide whether a goal is making
real progress or just spinning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


# ── Classification rules ──────────────────────────────────────────

_AUTONOMY_SELF_FILES = (
    "data/autonomy/audit.jsonl",
    "data/autonomy/code_snapshot.md",
    "data/autonomy/state.json",
    "data/autonomy/changelog.md",
    "data/autonomy/roadmap.md",
    "data/autonomy/curator_audit.jsonl",
)

# Anything under data/autonomy/ is self-referential unless explicitly
# tagged otherwise.  Reports land in data/autonomy/analysis_*.md, etc.
_AUTONOMY_SELF_PREFIXES = (
    "data/autonomy/",
)

_TEST_FILE_RE = re.compile(r"(^|/)test_[^/]+\.py$|(^|/)tests/.*\.py$")


@dataclass
class ImpactReport:
    """Categorized impact of a single autonomy tick."""

    files: list[str] = field(default_factory=list)
    by_category: dict[str, int] = field(default_factory=dict)
    tests_added: list[str] = field(default_factory=list)
    bugs_fixed: list[str] = field(default_factory=list)
    features: list[str] = field(default_factory=list)
    docs: list[str] = field(default_factory=list)
    self_refs: list[str] = field(default_factory=list)
    deps: list[str] = field(default_factory=list)

    def is_productive(self) -> bool:
        """Did this tick produce real product change (not just self-reports)?

        A tick counts as productive if it added tests, fixed bugs, or
        changed product code (backend/ or frontend/ excluding autonomy/).
        """
        return bool(self.tests_added or self.bugs_fixed or self.features)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files": self.files,
            "by_category": self.by_category,
            "tests_added": self.tests_added,
            "bugs_fixed": self.bugs_fixed,
            "features": self.features,
            "docs": self.docs,
            "self_refs": self.self_refs,
            "deps": self.deps,
            "productive": self.is_productive(),
        }


def classify_change(rel_path: str) -> str:
    """Classify a single relative path into one of the impact categories.

    Heuristics are deliberately conservative — when in doubt we call it
    "unknown" and don't count it as productive.
    """
    rel_path = (rel_path or "").strip()
    if not rel_path:
        return "unknown"
    rel_path = rel_path.lstrip("./")

    # 1. Autonomy's own bookkeeping — always self_ref
    if rel_path in _AUTONOMY_SELF_FILES:
        return "self_ref"
    for prefix in _AUTONOMY_SELF_PREFIXES:
        if rel_path.startswith(prefix):
            return "self_ref"

    # 2. Test files
    if _TEST_FILE_RE.search(rel_path):
        return "test_added"

    # 3. Dependency manifests
    base = rel_path.rsplit("/", 1)[-1]
    if base in {"requirements.txt", "pyproject.toml", "package.json", "package-lock.json", "yarn.lock", "uv.lock"}:
        return "dep"

    # 4. Pure docs (not in autonomy/)
    if rel_path.endswith((".md", ".rst", ".txt")) and not rel_path.startswith("backend/") and not rel_path.startswith("frontend/"):
        return "docs_only"

    # 5. Real product code: backend/ or frontend/ files that aren't in autonomy/
    if rel_path.startswith("backend/") or rel_path.startswith("frontend/"):
        if rel_path.startswith("backend/autonomy/"):
            # Files in the autonomy subsystem itself — could be productive
            # (new capability) but historically these are stubs; treat as feature
            # for the subsystem.  We can tighten this later.
            return "feature"
        return "bug_fix" if rel_path.endswith((".py", ".ts", ".tsx", ".js")) else "feature"

    # 6. Anything we don't recognize — don't claim productivity on it
    return "unknown"


def build_impact_report(files_changed: list[str]) -> ImpactReport:
    """Build a categorized report from a list of changed paths."""
    report = ImpactReport(files=list(files_changed or []))
    for rel in report.files:
        category = classify_change(rel)
        report.by_category[category] = report.by_category.get(category, 0) + 1
        bucket = {
            "self_ref": report.self_refs,
            "test_added": report.tests_added,
            "bug_fix": report.bugs_fixed,
            "feature": report.features,
            "docs_only": report.docs,
            "dep": report.deps,
        }.get(category)
        if bucket is not None:
            bucket.append(rel)
    return report


def is_goal_stalled(goal: dict[str, Any], window: int = 5) -> bool:
    """Decide whether a goal has been spinning without progress.

    A goal is "stalled" if its last *window* evidence entries all show
    zero productive impact (no tests, no real code changes).  Pure
    self-references don't count.

    A goal that the user has retired (status == completed/abandoned) is
    never stalled — those statuses are terminal exits, not failure modes.
    """
    status = goal.get("status")
    if status in ("completed", "abandoned"):
        return False
    evidence = goal.get("evidence") or []
    if len(evidence) < window:
        return False
    recent = evidence[-window:]
    for entry in recent:
        impact = entry.get("impact") or {}
        if impact.get("productive"):
            return False
    return True


def goal_status_summary(goal: dict[str, Any]) -> dict[str, Any]:
    """Roll up a goal's evidence into useful status for the UI / API."""
    evidence = goal.get("evidence") or []
    if not evidence:
        return {
            "attempts": goal.get("attempts", 0),
            "productive_ticks": 0,
            "tests_added_total": 0,
            "real_code_changes": 0,
            "self_ref_changes": 0,
            "stalled": False,
        }
    productive = sum(1 for e in evidence if (e.get("impact") or {}).get("productive"))
    tests = sum(len((e.get("impact") or {}).get("tests_added") or []) for e in evidence)
    real = sum(
        len((e.get("impact") or {}).get("features") or [])
        + len((e.get("impact") or {}).get("bugs_fixed") or [])
        + len((e.get("impact") or {}).get("tests_added") or [])
        for e in evidence
    )
    self_ref = sum(len((e.get("impact") or {}).get("self_refs") or []) for e in evidence)
    return {
        "attempts": goal.get("attempts", 0),
        "productive_ticks": productive,
        "tests_added_total": tests,
        "real_code_changes": real,
        "self_ref_changes": self_ref,
        "stalled": is_goal_stalled(goal),
    }
