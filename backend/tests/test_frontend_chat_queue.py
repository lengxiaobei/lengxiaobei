from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_frontend_chat_queue_drains_only_the_visible_session() -> None:
    script = textwrap.dedent(
        r"""
        const fs = require("fs");
        const ts = require("./frontend/node_modules/typescript");

        const source = fs.readFileSync("frontend/src/stores/chatQueue.ts", "utf8");
        const output = ts.transpileModule(source, {
          compilerOptions: {
            module: ts.ModuleKind.CommonJS,
            target: ts.ScriptTarget.ES2020,
          },
        }).outputText;

        const moduleShim = { exports: {} };
        new Function("exports", "require", "module", output)(
          moduleShim.exports,
          require,
          moduleShim,
        );

        const { nextQueuedForSession, popQueuedForSession } = moduleShim.exports;
        const queues = {
          sessionA: [{ id: "qa1", text: "A should wait" }],
          sessionB: [{ id: "qb1", text: "B should run", displayText: "B summary" }],
        };

        const next = nextQueuedForSession(queues, "sessionB");
        if (
          !next
          || next.sessionId !== "sessionB"
          || next.message.text !== "B should run"
          || next.message.displayText !== "B summary"
        ) {
          throw new Error(`expected visible session queue, got ${JSON.stringify(next)}`);
        }

        const afterPop = popQueuedForSession(queues, next.sessionId);
        if (afterPop.sessionB) {
          throw new Error(`expected sessionB queue to be empty, got ${JSON.stringify(afterPop)}`);
        }
        if (!afterPop.sessionA || afterPop.sessionA[0].text !== "A should wait") {
          throw new Error(`expected sessionA queue to stay untouched, got ${JSON.stringify(afterPop)}`);
        }

        const none = nextQueuedForSession(afterPop, "sessionB");
        if (none !== null) {
          throw new Error(`expected empty visible queue after pop, got ${JSON.stringify(none)}`);
        }
        """
    )

    result = subprocess.run(
        ["node", "-e", script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
