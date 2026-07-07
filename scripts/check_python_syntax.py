#!/usr/bin/env python3
"""Compile Python source in memory without writing __pycache__.

``python -m compileall`` is useful, but it writes ``.pyc`` files as a side
effect.  This project uses this script for repository checks so verification
does not create runtime trash in the working tree.
"""

from __future__ import annotations

import sys
import tokenize
from pathlib import Path


SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
    "data",
    "frontend/dist",
}


def _should_skip(path: Path) -> bool:
    rel = path.as_posix()
    parts = set(path.parts)
    return any(skip in parts or rel.startswith(f"{skip}/") for skip in SKIP_DIRS)


def _iter_python_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix == ".py" else []
    cwd = Path.cwd().resolve()
    paths = sorted(root.rglob("*.py"))
    result: list[Path] = []
    for path in paths:
        try:
            rel = path.resolve().relative_to(cwd)
        except ValueError:
            rel = path
        if not _should_skip(rel):
            result.append(path)
    return result


def main(argv: list[str]) -> int:
    roots = [Path(arg) for arg in argv[1:]] or [Path("backend"), Path("scripts")]
    failures: list[str] = []
    checked = 0

    for root in roots:
        for path in _iter_python_files(root):
            checked += 1
            try:
                with tokenize.open(path) as handle:
                    source = handle.read()
                compile(source, str(path), "exec")
            except SyntaxError as exc:
                failures.append(f"{path}:{exc.lineno}:{exc.offset}: {exc.msg}")
            except OSError as exc:
                failures.append(f"{path}: {exc}")

    if failures:
        print("Python syntax check failed:")
        for failure in failures:
            print(f"- {failure}")
        return 1

    print(f"Python syntax check passed ({checked} files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
