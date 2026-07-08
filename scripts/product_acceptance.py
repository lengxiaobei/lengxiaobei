#!/usr/bin/env python3
"""Run the product acceptance gate for LengXiaobei."""

from __future__ import annotations

import os
import subprocess

from product_acceptance_scenarios import ROOT, Command, SCENARIOS


def run_command(command: Command) -> int:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    print(f"$ {' '.join(command.argv)}", flush=True)
    proc = subprocess.run(command.argv, cwd=ROOT, env=env, text=True, check=False)
    return proc.returncode


def main() -> int:
    failed: list[str] = []
    print("LengXiaobei product acceptance gate")
    print(f"root: {ROOT}")
    print()

    for scenario in SCENARIOS:
        print(f"== {scenario.name}: {scenario.promise}", flush=True)
        for command in scenario.commands:
            code = run_command(command)
            if code != 0:
                failed.append(scenario.name)
                print(f"FAILED {scenario.name} with exit code {code}", flush=True)
                break
        else:
            print(f"OK {scenario.name}", flush=True)
        print()

    if failed:
        print("Acceptance failed:")
        for name in failed:
            print(f"- {name}")
        return 1

    print("Acceptance passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
