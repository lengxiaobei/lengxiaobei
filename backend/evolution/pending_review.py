"""Pending review queue for self-modification proposals.

Extracted from BurnEngine to be shared by the unified AutonomyEngine.
Stores code changes, skills, and goals that await human approval.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class PendingReviewQueue:
    """File-backed queue of pending self-modification proposals."""

    def __init__(self, path: Path):
        self._path = Path(path)

    def load(self) -> list[dict[str, Any]]:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text())
            except Exception:
                return []
        return []

    def save(self, items: list[dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(items, ensure_ascii=False, indent=2))

    def add(self, item_type: str, data: dict[str, Any]) -> None:
        pending = self.load()
        pending.append({"type": item_type, "data": data, "status": "pending"})
        self.save(pending)

    def pending(self) -> list[dict[str, Any]]:
        return self.load()

    def approve(
        self,
        indices: list[int] | None = None,
        confirm_all: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return (items_to_apply, remaining_items).

        Caller must pass explicit *indices* or ``confirm_all=True`` to prevent
        accidental bulk approval.
        """
        pending = self.load()
        if not pending:
            return [], []

        if indices is None and not confirm_all:
            raise ValueError("Must pass indices or confirm_all=True")

        if indices is None:
            indices = list(range(len(pending)))

        to_apply = []
        remaining = []
        for i, item in enumerate(pending):
            if i in indices:
                to_apply.append(item)
            else:
                remaining.append(item)
        return to_apply, remaining

    def reject(self, indices: list[int] | None = None) -> int:
        """Remove items at *indices* (or all if *indices* is None). Returns count removed."""
        pending = self.load()
        if not pending:
            return 0
        if indices is None:
            self.save([])
            return len(pending)
        remaining = [item for i, item in enumerate(pending) if i not in indices]
        removed = len(pending) - len(remaining)
        self.save(remaining)
        return removed
