"""Atomic file-write helpers for the skill module.

Single source of truth so every mutating op (write_skill,
delete_skill, restore_skill, audit append, usage bump) uses the same
crash-safe write pattern instead of each handler reinventing it.

Pattern:
    write to a tempfile in the same dir → fsync the fd →
    os.replace() to swap into place atomically.

The temp file goes in the destination's parent directory so the
final rename is on the same filesystem (cross-device renames fall
back to copy + remove, which is not atomic and silently breaks the
guarantee).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write ``text`` to ``path``, atomically.

    A reader that opens ``path`` either sees the previous contents in
    full or the new contents in full — never a partial write — even
    if the process crashes mid-call.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path_str = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.tmp.",
        suffix="",
    )
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        # Best-effort cleanup; swallow because the outer exception is
        # the one the caller cares about.
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def append_atomic(path: Path, line: str, encoding: str = "utf-8") -> None:
    """Append a single line (newline-terminated) to ``path``.

    For audit logs.  Not atomic across crashes — multiple processes
    racing each call may interleave bytes — but each individual
    ``write`` is.  The skill module audit log is single-writer
    (the SkillLibrary instance), so this is sufficient.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not line.endswith("\n"):
        line = line + "\n"
    with open(path, "a", encoding=encoding) as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())
