from __future__ import annotations

import base64
import json
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.business.governance import (
    ActionApprovalError,
    ActionNotAllowed,
    BudgetExceeded,
    public_key_to_config_value,
    load_trusted_public_keys,
)
from backend.business.executor import ActionHandlerMissing, BusinessActionExecutor
from backend.memory.sqlite_backend import SQLiteBackend
from backend.storage.business_store import SQLiteBusinessStore


def _store(tmp_path, *, approval_keys=None) -> SQLiteBusinessStore:
    backend = SQLiteBackend(tmp_path / "agent.db")
    if approval_keys is None:
        return backend.business
    return SQLiteBusinessStore(backend.connect, approval_keys=approval_keys)


def _run(store: SQLiteBusinessStore, *, budget: int = 500) -> dict:
    return store.create_run(
        code="revenue-genesis",
        objective="get three real payments",
        budget_limit_minor=budget,
        success_metric="paid_orders",
        success_target=3,
    )


def test_business_run_persists_metrics_evidence_budget_and_revenue(tmp_path):
    store = _store(tmp_path)
    run = _run(store)
    store.set_run_status(run["id"], "running")

    metric_dashboard = store.record_metric(
        run["id"], name="landing_uv", value=42, source_uri="https://metrics.example/run/1"
    )
    assert metric_dashboard["metrics"]["landing_uv"] == 42
    assert metric_dashboard["evidence_count"] == 1

    first_cost = store.record_cost(
        run["id"],
        provider="minimax",
        model="MiniMax-M3",
        amount_minor=120,
        input_tokens=1000,
        output_tokens=500,
        external_ref="llm-call-1",
    )
    repeated_cost = store.record_cost(
        run["id"],
        provider="minimax",
        model="MiniMax-M3",
        amount_minor=120,
        external_ref="llm-call-1",
    )
    assert repeated_cost["id"] == first_cost["id"]
    assert store.dashboard(run["id"])["run"]["spent_minor"] == 120

    for number in range(1, 4):
        evidence = store.add_evidence(
            run["id"],
            kind="payment_receipt",
            label=f"payment-{number}",
            value={"status": "paid"},
            source_uri=f"stripe://payment-{number}",
        )
        store.record_revenue(
            run["id"],
            source="stripe",
            amount_minor=990,
            external_ref=f"payment-{number}",
            evidence_id=evidence["id"],
        )
    dashboard = store.dashboard(run["id"])
    assert dashboard["paid_orders"] == 3
    assert dashboard["run"]["revenue_minor"] == 2970
    assert dashboard["success_met"] is True


def test_budget_is_transactionally_enforced(tmp_path):
    store = _store(tmp_path)
    run = _run(store, budget=100)
    store.record_cost(
        run["id"], provider="minimax", model="MiniMax-M3", amount_minor=80
    )

    with pytest.raises(BudgetExceeded):
        store.record_cost(
            run["id"], provider="minimax", model="MiniMax-M3", amount_minor=21
        )

    assert store.dashboard(run["id"])["run"]["spent_minor"] == 80


def test_action_policy_blocks_red_and_requires_signed_yellow_approval(tmp_path):
    private_key = Ed25519PrivateKey.generate()
    config = json.dumps({"owner-1": public_key_to_config_value(private_key.public_key())})
    trusted = load_trusted_public_keys(config)
    store = _store(tmp_path, approval_keys=trusted)
    run = _run(store)

    green = store.propose_action(
        run["id"],
        action_type="local.file.write",
        target="/tmp/report.md",
        payload={"content_sha256": "abc"},
    )
    assert green["zone"] == "green"
    assert green["status"] == "approved"
    executor = BusinessActionExecutor(store)
    executor.register("local.file.write", lambda plan: {"path": plan["target"], "ok": True})
    assert executor.execute(green["id"])["status"] == "executed"

    yellow = store.propose_action(
        run["id"],
        action_type="external.publish",
        target="chrome-web-store",
        payload={"release": "1.0.0"},
        required_approver="panhao",
        expires_at=time.time() + 60,
    )
    assert yellow["zone"] == "yellow"
    assert yellow["status"] == "proposed"
    with pytest.raises(ActionApprovalError):
        store.claim_action(yellow["id"])

    signature = private_key.sign(store.signing_payload(yellow["id"]))
    approved = store.approve_action(
        yellow["id"],
        key_id="owner-1",
        signature_b64=base64.b64encode(signature).decode("ascii"),
    )
    assert approved["status"] == "approved"
    executor.register("external.publish", lambda plan: {"release": plan["payload"]["release"]})
    assert executor.execute(yellow["id"])["status"] == "executed"
    with pytest.raises(ActionApprovalError):
        store.claim_action(yellow["id"])

    with pytest.raises(ActionNotAllowed):
        store.propose_action(
            run["id"],
            action_type="provider.safety.bypass",
            target="provider",
            payload={},
        )
    with pytest.raises(ActionNotAllowed):
        store.propose_action(
            run["id"],
            action_type="provider.safety.bypass.probe",
            target="provider",
            payload={},
        )


def test_paid_action_requires_pre_execution_budget_entry(tmp_path):
    signer = Ed25519PrivateKey.generate()
    store = _store(tmp_path, approval_keys={"owner": signer.public_key()})
    run = _run(store, budget=500)
    action = store.propose_action(
        run["id"],
        action_type="funds.reversible",
        target="ad-platform",
        payload={"campaign": "test"},
        max_spend_minor=200,
    )
    signature = signer.sign(store.signing_payload(action["id"]))
    store.approve_action(
        action["id"],
        key_id="owner",
        signature_b64=base64.b64encode(signature).decode("ascii"),
    )

    with pytest.raises(ActionApprovalError):
        store.claim_action(action["id"])
    with pytest.raises(BudgetExceeded):
        store.record_cost(
            run["id"],
            provider="ad-platform",
            model="campaign",
            amount_minor=201,
            action_id=action["id"],
        )

    store.record_cost(
        run["id"],
        provider="ad-platform",
        model="campaign",
        amount_minor=150,
        external_ref="campaign-reservation-1",
        action_id=action["id"],
    )
    executor = BusinessActionExecutor(store)
    executor.register("funds.reversible", lambda plan: {"reserved": 150})
    assert executor.execute(action["id"])["status"] == "executed"


def test_missing_or_failing_handler_cannot_fake_execution(tmp_path):
    store = _store(tmp_path)
    run = _run(store)
    missing = store.propose_action(
        run["id"],
        action_type="local.file.read",
        target="/tmp/source.txt",
        payload={},
    )
    executor = BusinessActionExecutor(store)
    with pytest.raises(ActionHandlerMissing):
        executor.execute(missing["id"])
    assert store.get_action(missing["id"])["status"] == "approved"

    failing = store.propose_action(
        run["id"],
        action_type="database.query",
        target="agent.db",
        payload={"query": "SELECT 1"},
    )

    def fail(_plan):
        raise RuntimeError("adapter failed")

    executor.register("database.query", fail)
    with pytest.raises(RuntimeError, match="adapter failed"):
        executor.execute(failing["id"])
    failed = store.get_action(failing["id"])
    assert failed["status"] == "failed"
    assert failed["result_evidence_id"]


def test_signature_is_bound_to_exact_action_payload(tmp_path):
    signer = Ed25519PrivateKey.generate()
    other = Ed25519PrivateKey.generate()
    store = _store(tmp_path, approval_keys={"owner": signer.public_key()})
    run = _run(store)
    action = store.propose_action(
        run["id"],
        action_type="external.email",
        target="customer@example.com",
        payload={"template": "launch"},
    )
    wrong_signature = other.sign(store.signing_payload(action["id"]))
    with pytest.raises(ActionApprovalError):
        store.approve_action(
            action["id"],
            key_id="owner",
            signature_b64=base64.b64encode(wrong_signature).decode("ascii"),
        )
