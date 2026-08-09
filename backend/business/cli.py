"""Local CLI for Revenue Genesis business-run state."""

from __future__ import annotations

import argparse
import base64
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Sequence

from backend.memory.sqlite_backend import SQLiteBackend


def _minor(value: str) -> int:
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("amount must be a decimal number") from exc
    if amount < 0:
        raise argparse.ArgumentTypeError("amount must be non-negative")
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _json_value(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError("value must be valid JSON") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lengxiaobei-business")
    parser.add_argument("--db", type=Path, help="SQLite path; defaults to data/sqlite/agent.db")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="initialize business tables in the canonical database")

    create = sub.add_parser("run-create", help="create a durable commercial task")
    create.add_argument("--code", required=True)
    create.add_argument("--objective", required=True)
    create.add_argument("--budget-cny", type=_minor, default=0)
    create.add_argument("--success-metric", default="paid_orders")
    create.add_argument("--success-target", type=int, default=3)

    show = sub.add_parser("run-show", help="show a commercial dashboard")
    show.add_argument("run")

    start = sub.add_parser("run-start", help="start a planned commercial task")
    start.add_argument("run")

    metric = sub.add_parser("metric", help="record one measured funnel value")
    metric.add_argument("run")
    metric.add_argument("--name", required=True)
    metric.add_argument("--value", type=float, required=True)
    metric.add_argument("--source", required=True)

    evidence = sub.add_parser("evidence", help="append immutable evidence")
    evidence.add_argument("run")
    evidence.add_argument("--kind", required=True)
    evidence.add_argument("--label", required=True)
    evidence.add_argument("--value", type=_json_value, required=True)
    evidence.add_argument("--source", default="")

    cost = sub.add_parser("cost", help="record provider usage under the run budget")
    cost.add_argument("run")
    cost.add_argument("--provider", required=True)
    cost.add_argument("--model", required=True)
    cost.add_argument("--amount-cny", type=_minor, required=True)
    cost.add_argument("--input-tokens", type=int, default=0)
    cost.add_argument("--output-tokens", type=int, default=0)
    cost.add_argument("--external-ref")
    cost.add_argument("--action-id")

    revenue = sub.add_parser("revenue", help="record one real payment")
    revenue.add_argument("run")
    revenue.add_argument("--source", required=True)
    revenue.add_argument("--amount-cny", type=_minor, required=True)
    revenue.add_argument("--external-ref", required=True)
    revenue.add_argument("--evidence-id", required=True)

    propose = sub.add_parser("action-propose", help="classify and persist an action plan")
    propose.add_argument("run")
    propose.add_argument("--type", required=True, dest="action_type")
    propose.add_argument("--target", required=True)
    propose.add_argument("--payload", type=_json_value, default={})
    propose.add_argument("--max-spend-cny", type=_minor, default=0)
    propose.add_argument("--approver", default="owner")
    propose.add_argument("--expires-in", type=int, default=1800)

    action_show = sub.add_parser("action-show", help="show action and bytes to sign")
    action_show.add_argument("action_id")

    approve = sub.add_parser("action-approve", help="verify external Ed25519 approval")
    approve.add_argument("action_id")
    approve.add_argument("--key-id", required=True)
    approve.add_argument("--signature-base64", required=True)

    execute = sub.add_parser("action-execute", help="consume an approved action once")
    execute.add_argument("action_id")
    execute.add_argument("--evidence-id")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    backend = SQLiteBackend(args.db) if args.db else SQLiteBackend()
    store = backend.business

    if args.command == "init":
        result: Any = {"ok": True, "db_path": str(backend.db_path), "business_runs": len(store.list_runs())}
    elif args.command == "run-create":
        result = store.create_run(
            code=args.code,
            objective=args.objective,
            budget_limit_minor=args.budget_cny,
            success_metric=args.success_metric,
            success_target=args.success_target,
        )
    elif args.command == "run-show":
        result = store.dashboard(args.run)
    elif args.command == "run-start":
        result = store.set_run_status(args.run, "running")
    elif args.command == "metric":
        result = store.record_metric(args.run, name=args.name, value=args.value, source_uri=args.source)
    elif args.command == "evidence":
        result = store.add_evidence(
            args.run,
            kind=args.kind,
            label=args.label,
            value=args.value,
            source_uri=args.source,
        )
    elif args.command == "cost":
        result = store.record_cost(
            args.run,
            provider=args.provider,
            model=args.model,
            amount_minor=args.amount_cny,
            input_tokens=args.input_tokens,
            output_tokens=args.output_tokens,
            external_ref=args.external_ref,
            action_id=args.action_id,
        )
    elif args.command == "revenue":
        result = store.record_revenue(
            args.run,
            source=args.source,
            amount_minor=args.amount_cny,
            external_ref=args.external_ref,
            evidence_id=args.evidence_id,
        )
    elif args.command == "action-propose":
        import time

        result = store.propose_action(
            args.run,
            action_type=args.action_type,
            target=args.target,
            payload=args.payload,
            max_spend_minor=args.max_spend_cny,
            required_approver=args.approver,
            expires_at=time.time() + args.expires_in,
        )
    elif args.command == "action-show":
        action = store.get_action(args.action_id)
        if action is None:
            raise SystemExit(f"action not found: {args.action_id}")
        result = {
            "action": action,
            "signing_payload_base64": base64.b64encode(
                store.signing_payload(args.action_id)
            ).decode("ascii"),
        }
    elif args.command == "action-approve":
        result = store.approve_action(
            args.action_id,
            key_id=args.key_id,
            signature_b64=args.signature_base64,
        )
    elif args.command == "action-execute":
        result = store.execute_action(args.action_id, result_evidence_id=args.evidence_id)
    else:  # pragma: no cover - argparse guarantees the command
        raise AssertionError(args.command)

    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
