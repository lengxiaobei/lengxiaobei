"""Shell tool wrapper.

Re-exports the sandboxed shell primitives from ``backend.tools.sandbox``
so callers (notably ``backend/tools/registry.py``) can keep importing
them from the ``builtin`` namespace.  ``__all__`` makes the re-export
visible to static analyzers (ruff F401) so they don't strip it.
"""

from backend.tools.sandbox import run_project_command, run_readonly

__all__ = ["run_project_command", "run_readonly"]
