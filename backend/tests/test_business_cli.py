from __future__ import annotations

import json

from backend.business.cli import main


def test_cli_creates_and_starts_revenue_genesis(tmp_path, capsys):
    db = tmp_path / "agent.db"
    assert main(
        [
            "--db",
            str(db),
            "run-create",
            "--code",
            "revenue-genesis-location-vpn",
            "--objective",
            "get three real payments",
            "--budget-cny",
            "0",
        ]
    ) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["budget_limit_minor"] == 0
    assert created["success_target"] == 3

    assert main(["--db", str(db), "run-start", created["id"]]) == 0
    started = json.loads(capsys.readouterr().out)
    assert started["status"] == "running"

    assert main(["--db", str(db), "run-show", created["id"]]) == 0
    dashboard = json.loads(capsys.readouterr().out)
    assert dashboard["success_met"] is False
    assert dashboard["paid_orders"] == 0
