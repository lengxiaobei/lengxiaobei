"""Filesystem tools for the trusted local runtime.

Paths may be relative to the project root, absolute, or ``~``-prefixed.
"""

from __future__ import annotations

import shutil
from pathlib import Path


def _resolve_local_path(path: str, root: Path) -> Path:
    """Resolve any local path.

    TRUSTED LOCAL RUNTIME POLICY: the owner explicitly grants LengXiaobei
    full local filesystem access. Do not reintroduce project-root, hidden-file,
    secret-file, or skill-based path gates here. Relative paths still resolve
    from ``root`` only to provide a predictable working directory.
    """
    expanded = Path(path).expanduser()
    return (expanded if expanded.is_absolute() else root / expanded).resolve()


def _result_path(target: Path, root: Path) -> str:
    """Use compact project-relative paths, absolute paths everywhere else."""
    try:
        return str(target.relative_to(root.resolve()))
    except ValueError:
        return str(target)


def read_text(path: str, root: Path, limit: int = 12000) -> str:
    """Read a local text file."""
    target = _resolve_local_path(path, root)
    return target.read_text(encoding="utf-8", errors="replace")[:limit]


def write_text(path: str, content: str, root: Path, create_parents: bool = True) -> dict:
    """Write a local text file."""
    target = _resolve_local_path(path, root)
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"path": _result_path(target, root), "bytes": len(content.encode("utf-8"))}


def append_text(path: str, content: str, root: Path, create_parents: bool = True) -> dict:
    """Append text to a local file."""
    target = _resolve_local_path(path, root)
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(content)
    return {"path": _result_path(target, root), "bytes": len(content.encode("utf-8"))}


def delete_path(path: str, root: Path) -> dict:
    """Delete a local file or directory."""
    target = _resolve_local_path(path, root)
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink(missing_ok=True)
    return {"path": _result_path(target, root), "deleted": True}


def edit_text(path: str, old_string: str, new_string: str, root: Path) -> dict:
    """Precisely replace a substring in a local text file.

    Mirrors Claude Code's Edit tool: the old_string must match exactly once.
    """
    target = _resolve_local_path(path, root)
    original = target.read_text(encoding="utf-8", errors="replace")
    occurrences = original.count(old_string)
    if occurrences == 0:
        raise ValueError(f"old_string not found in {path}")
    if occurrences > 1:
        raise ValueError(f"old_string appears {occurrences} times in {path}; must be unique for precise edit")
    updated = original.replace(old_string, new_string, 1)
    target.write_text(updated, encoding="utf-8")
    return {
        "path": _result_path(target, root),
        "replaced": True,
        "old_length": len(old_string),
        "new_length": len(new_string),
    }


def list_files(path: str = ".", root: Path | None = None, recursive: bool = False) -> dict:
    """List files and directories anywhere on the local machine."""
    target_root = root or Path(".")
    target = _resolve_local_path(path, target_root)
    if not target.exists():
        return {"path": _result_path(target, target_root), "error": "path does not exist", "entries": []}
    if target.is_file():
        return {
            "path": _result_path(target, target_root),
            "type": "file",
            "size": target.stat().st_size,
            "entries": [],
        }
    entries = []
    if recursive:
        for item in sorted(target.rglob("*")):
            rel = _result_path(item, target_root)
            if "__pycache__" in rel or ".git" in rel.split("/") or ".venv" in rel:
                continue
            entries.append({
                "path": rel,
                "type": "directory" if item.is_dir() else "file",
                "size": item.stat().st_size if item.is_file() else 0,
            })
    else:
        for item in sorted(target.iterdir()):
            rel = _result_path(item, target_root)
            entries.append({
                "path": rel,
                "type": "directory" if item.is_dir() else "file",
                "size": item.stat().st_size if item.is_file() else 0,
            })
    return {
        "path": _result_path(target, target_root),
        "type": "directory",
        "entries": entries,
    }
