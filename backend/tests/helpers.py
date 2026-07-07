class MemoryStub:
    def add_node(self, **kwargs):
        return {"id": "node"}

    def search(self, *args, **kwargs):
        return []


class CodeEngineerDispatcherStub:
    def __init__(self, *, ok=True, files_changed=None, error=""):
        self.calls = []
        self.ok = ok
        self.files_changed = files_changed if files_changed is not None else ["frontend/src/pages/ChatPage.tsx"]
        self.error = error

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "code_engineer"
        if not self.ok:
            return {
                "ok": False,
                "tool": name,
                "result": {
                    "ok": False,
                    "files_changed": self.files_changed,
                    "error": self.error or "code_engineer produced no edit/write file changes",
                    "summary": "Verification passed, but no real source files were changed.",
                },
            }
        return {
            "ok": True,
            "tool": name,
            "result": {
                "ok": True,
                "files_changed": self.files_changed,
                "summary": "Task completed in 1 iteration(s)",
                "verification": {
                    "ok": True,
                    "checks": [
                        {
                            "name": "project_check",
                            "result": {
                                "ok": True,
                                "returncode": 0,
                                "stdout": "✓ 1614 modules transformed\n✓ built in 650ms\n",
                                "stderr": "",
                            },
                        },
                        {
                            "name": "backend_tests",
                            "result": {
                                "ok": True,
                                "returncode": 0,
                                "stdout": "23 passed in 0.10s\n",
                                "stderr": "",
                            },
                        },
                    ],
                },
            },
        }
