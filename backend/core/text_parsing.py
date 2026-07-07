"""Small shared text parsing helpers for deterministic planners."""

from __future__ import annotations

import re


def extract_labeled_line(text: str, label: str) -> str:
    """Return the single-line value after a Chinese/English style label."""
    pattern = re.compile(rf"^\s*{re.escape(label)}\s*[:：]\s*(.+?)\s*$", re.MULTILINE)
    match = pattern.search(text or "")
    return match.group(1).strip() if match else ""


def split_labeled_values(value: str) -> list[str]:
    """Split semicolon/newline separated label values without duplicates."""
    if not value:
        return []
    parts = re.split(r"[；;\n]+", value)
    unique: list[str] = []
    for part in parts:
        item = part.strip(" -\t")
        if item and item not in unique:
            unique.append(item)
    return unique
