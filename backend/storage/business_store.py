"""Durable commercial-task, evidence, budget, revenue, and action-plan store."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from backend.business.governance import (
    ActionApprovalError,
    ActionNotAllowed,
    ActionZone,
    BudgetExceeded,
    BusinessRunError,
    action_signing_payload,
    classify_action,
    load_trusted_public_keys,
    payload_sha256,
    verify_action_signature,
)


_RUN_TRANSITIONS = {
    "planned": {"running", "stopped"},
    "running": {"blocked", "failed", "stopped", "succeeded"},
    "blocked": {"running", "failed", "stopped"},
    "failed": set(),
    "stopped": set(),
    "succeeded": set(),
}


class SQLiteBusinessStore:
    """Single source of truth for Revenue Genesis and later business runs."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        *,
        approval_keys: Mapping[str, Ed25519PublicKey] | None = None,
    ) -> None:
        self._connect = connect
        self._approval_keys = dict(approval_keys or load_trusted_public_keys())

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS business_runs (
                id TEXT PRIMARY KEY,
                code TEXT NOT NULL UNIQUE,
                objective TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'planned',
                budget_currency TEXT NOT NULL DEFAULT 'CNY',
                budget_limit_minor INTEGER NOT NULL DEFAULT 0,
                spent_minor INTEGER NOT NULL DEFAULT 0,
                revenue_minor INTEGER NOT NULL DEFAULT 0,
                success_metric TEXT NOT NULL,
                success_target INTEGER NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                CHECK (budget_limit_minor >= 0),
                CHECK (spent_minor >= 0),
                CHECK (revenue_minor >= 0),
                CHECK (success_target >= 0)
            );
            CREATE INDEX IF NOT EXISTS idx_business_runs_status
                ON business_runs(status, updated_at DESC);

            CREATE TABLE IF NOT EXISTS business_evidence (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                label TEXT NOT NULL,
                value_json TEXT NOT NULL,
                source_uri TEXT,
                content_sha256 TEXT NOT NULL,
                observed_at REAL NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (run_id) REFERENCES business_runs(id)
            );
            CREATE INDEX IF NOT EXISTS idx_business_evidence_run
                ON business_evidence(run_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS business_metrics (
                run_id TEXT NOT NULL,
                name TEXT NOT NULL,
                value REAL NOT NULL,
                evidence_id TEXT NOT NULL,
                observed_at REAL NOT NULL,
                PRIMARY KEY (run_id, name),
                FOREIGN KEY (run_id) REFERENCES business_runs(id),
                FOREIGN KEY (evidence_id) REFERENCES business_evidence(id)
            );

            CREATE TABLE IF NOT EXISTS business_budget_entries (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                amount_minor INTEGER NOT NULL,
                currency TEXT NOT NULL,
                external_ref TEXT,
                action_id TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                FOREIGN KEY (run_id) REFERENCES business_runs(id),
                CHECK (input_tokens >= 0),
                CHECK (output_tokens >= 0),
                CHECK (amount_minor >= 0)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_business_budget_external_ref
                ON business_budget_entries(run_id, external_ref)
                WHERE external_ref IS NOT NULL;
            CREATE TABLE IF NOT EXISTS business_revenue_entries (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                source TEXT NOT NULL,
                amount_minor INTEGER NOT NULL,
                currency TEXT NOT NULL,
                external_ref TEXT NOT NULL,
                evidence_id TEXT,
                received_at REAL NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (run_id) REFERENCES business_runs(id),
                FOREIGN KEY (evidence_id) REFERENCES business_evidence(id),
                UNIQUE (run_id, external_ref),
                CHECK (amount_minor > 0)
            );

            CREATE TABLE IF NOT EXISTS business_action_plans (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                zone TEXT NOT NULL,
                action_type TEXT NOT NULL,
                target TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                max_spend_minor INTEGER NOT NULL DEFAULT 0,
                currency TEXT NOT NULL,
                required_approver TEXT NOT NULL,
                nonce TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                expires_at REAL NOT NULL,
                approved_by_key_id TEXT,
                signature_b64 TEXT,
                created_at REAL NOT NULL,
                approved_at REAL,
                executed_at REAL,
                result_evidence_id TEXT,
                FOREIGN KEY (run_id) REFERENCES business_runs(id),
                FOREIGN KEY (result_evidence_id) REFERENCES business_evidence(id),
                CHECK (max_spend_minor >= 0)
            );
            CREATE INDEX IF NOT EXISTS idx_business_actions_run
                ON business_action_plans(run_id, status, created_at DESC);
            """
        )
        SQLiteBusinessStore._migrate_budget_entries(conn)

    @staticmethod
    def _migrate_budget_entries(conn: sqlite3.Connection) -> None:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(business_budget_entries)")
        }
        if "action_id" not in columns:
            conn.execute("ALTER TABLE business_budget_entries ADD COLUMN action_id TEXT")
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_business_budget_action
               ON business_budget_entries(action_id) WHERE action_id IS NOT NULL"""
        )

    def create_run(
        self,
        *,
        code: str,
        objective: str,
        budget_limit_minor: int,
        success_metric: str,
        success_target: int,
        currency: str = "CNY",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not code.strip() or not objective.strip() or not success_metric.strip():
            raise ValueError("code, objective, and success_metric are required")
        if budget_limit_minor < 0 or success_target < 0:
            raise ValueError("budget and success target must be non-negative")
        now = time.time()
        run_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO business_runs (
                    id, code, objective, budget_currency, budget_limit_minor,
                    success_metric, success_target, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    code.strip(),
                    objective.strip(),
                    currency.upper(),
                    budget_limit_minor,
                    success_metric.strip(),
                    success_target,
                    _json(metadata or {}),
                    now,
                    now,
                ),
            )
        return self.get_run(run_id)  # type: ignore[return-value]

    def get_run(self, run_id_or_code: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM business_runs WHERE id=? OR code=?",
                (run_id_or_code, run_id_or_code),
            ).fetchone()
        return _decode_run(row)

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM business_runs ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [_decode_run(row) for row in rows]

    def set_run_status(self, run_id_or_code: str, status: str) -> dict[str, Any]:
        run = self._require_run(run_id_or_code)
        current = run["status"]
        if status not in _RUN_TRANSITIONS.get(current, set()):
            raise BusinessRunError(f"invalid run transition: {current} -> {status}")
        now = time.time()
        started_at = now if status == "running" and run["started_at"] is None else run["started_at"]
        finished_at = now if status in {"failed", "stopped", "succeeded"} else None
        with self._connect() as conn:
            conn.execute(
                """UPDATE business_runs
                   SET status=?, started_at=?, finished_at=?, updated_at=? WHERE id=?""",
                (status, started_at, finished_at, now, run["id"]),
            )
        return self._require_run(run["id"])

    def add_evidence(
        self,
        run_id_or_code: str,
        *,
        kind: str,
        label: str,
        value: Any,
        source_uri: str = "",
        observed_at: float | None = None,
    ) -> dict[str, Any]:
        run = self._require_run(run_id_or_code)
        with self._connect() as conn:
            evidence_id = self._insert_evidence(
                conn,
                run_id=run["id"],
                kind=kind,
                label=label,
                value=value,
                source_uri=source_uri,
                observed_at=observed_at,
            )
        return self.get_evidence(evidence_id)  # type: ignore[return-value]

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM business_evidence WHERE id=?", (evidence_id,)
            ).fetchone()
        return _decode_evidence(row)

    def list_evidence(self, run_id_or_code: str, limit: int = 100) -> list[dict[str, Any]]:
        run = self._require_run(run_id_or_code)
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM business_evidence
                   WHERE run_id=? ORDER BY created_at DESC LIMIT ?""",
                (run["id"], max(1, min(limit, 500))),
            ).fetchall()
        return [_decode_evidence(row) for row in rows]

    def record_metric(
        self,
        run_id_or_code: str,
        *,
        name: str,
        value: float,
        source_uri: str,
        observed_at: float | None = None,
    ) -> dict[str, Any]:
        if not name.strip() or not source_uri.strip():
            raise ValueError("metric name and source_uri are required")
        run = self._require_run(run_id_or_code)
        observed = observed_at or time.time()
        with self._connect() as conn:
            evidence_id = self._insert_evidence(
                conn,
                run_id=run["id"],
                kind="metric",
                label=name.strip(),
                value={"value": value},
                source_uri=source_uri,
                observed_at=observed,
            )
            conn.execute(
                """INSERT INTO business_metrics (run_id, name, value, evidence_id, observed_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(run_id, name) DO UPDATE SET
                     value=excluded.value,
                     evidence_id=excluded.evidence_id,
                     observed_at=excluded.observed_at""",
                (run["id"], name.strip(), value, evidence_id, observed),
            )
            conn.execute(
                "UPDATE business_runs SET updated_at=? WHERE id=?",
                (time.time(), run["id"]),
            )
        return self.dashboard(run["id"])

    def record_cost(
        self,
        run_id_or_code: str,
        *,
        provider: str,
        model: str,
        amount_minor: int,
        currency: str = "CNY",
        input_tokens: int = 0,
        output_tokens: int = 0,
        external_ref: str | None = None,
        action_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if min(amount_minor, input_tokens, output_tokens) < 0:
            raise ValueError("cost and token counts must be non-negative")
        run = self._require_run(run_id_or_code)
        self._require_currency(run, currency)
        action = self._require_action(action_id) if action_id else None
        if action:
            if action["run_id"] != run["id"]:
                raise BusinessRunError("action plan does not belong to this business run")
            if action["status"] != "approved":
                raise ActionApprovalError("paid action must be approved before cost reservation")
            if amount_minor > action["max_spend_minor"]:
                raise BudgetExceeded("cost exceeds the action plan's signed maximum")
        entry_id = uuid.uuid4().hex
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT * FROM business_runs WHERE id=?", (run["id"],)
            ).fetchone()
            if external_ref:
                existing = conn.execute(
                    """SELECT * FROM business_budget_entries
                       WHERE run_id=? AND external_ref=?""",
                    (run["id"], external_ref),
                ).fetchone()
                if existing:
                    return dict(existing)
            if action_id:
                existing = conn.execute(
                    "SELECT * FROM business_budget_entries WHERE action_id=?", (action_id,)
                ).fetchone()
                if existing:
                    return dict(existing)
            if current["spent_minor"] + amount_minor > current["budget_limit_minor"]:
                raise BudgetExceeded(
                    f"budget exceeded: {current['spent_minor']} + {amount_minor} > "
                    f"{current['budget_limit_minor']} {current['budget_currency']} minor units"
                )
            conn.execute(
                """INSERT INTO business_budget_entries (
                    id, run_id, provider, model, input_tokens, output_tokens,
                    amount_minor, currency, external_ref, action_id, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    entry_id,
                    run["id"],
                    provider,
                    model,
                    input_tokens,
                    output_tokens,
                    amount_minor,
                    currency.upper(),
                    external_ref,
                    action_id,
                    _json(metadata or {}),
                    now,
                ),
            )
            conn.execute(
                """UPDATE business_runs
                   SET spent_minor=spent_minor+?, updated_at=? WHERE id=?""",
                (amount_minor, now, run["id"]),
            )
        return self._get_budget_entry(entry_id)

    def record_revenue(
        self,
        run_id_or_code: str,
        *,
        source: str,
        amount_minor: int,
        external_ref: str,
        currency: str = "CNY",
        evidence_id: str,
        received_at: float | None = None,
    ) -> dict[str, Any]:
        if amount_minor <= 0 or not external_ref.strip():
            raise ValueError("positive revenue and a payment reference are required")
        run = self._require_run(run_id_or_code)
        self._require_currency(run, currency)
        entry_id = uuid.uuid4().hex
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                """SELECT * FROM business_revenue_entries
                   WHERE run_id=? AND external_ref=?""",
                (run["id"], external_ref),
            ).fetchone()
            if existing:
                return dict(existing)
            self._require_evidence_for_run(conn, evidence_id, run["id"])
            conn.execute(
                """INSERT INTO business_revenue_entries (
                    id, run_id, source, amount_minor, currency, external_ref,
                    evidence_id, received_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    entry_id,
                    run["id"],
                    source,
                    amount_minor,
                    currency.upper(),
                    external_ref,
                    evidence_id,
                    received_at or now,
                    now,
                ),
            )
            conn.execute(
                """UPDATE business_runs
                   SET revenue_minor=revenue_minor+?, updated_at=? WHERE id=?""",
                (amount_minor, now, run["id"]),
            )
        return self._get_revenue_entry(entry_id)

    def propose_action(
        self,
        run_id_or_code: str,
        *,
        action_type: str,
        target: str,
        payload: Mapping[str, Any],
        max_spend_minor: int = 0,
        currency: str = "CNY",
        required_approver: str = "owner",
        expires_at: float | None = None,
    ) -> dict[str, Any]:
        run = self._require_run(run_id_or_code)
        self._require_currency(run, currency)
        if max_spend_minor < 0:
            raise ValueError("max_spend_minor must be non-negative")
        if not action_type.strip() or not target.strip():
            raise ValueError("action_type and target are required")
        remaining = run["budget_limit_minor"] - run["spent_minor"]
        if max_spend_minor > remaining:
            raise BudgetExceeded("action plan exceeds the run's remaining budget")
        zone = classify_action(action_type)
        if zone is ActionZone.RED:
            raise ActionNotAllowed(f"red-zone action is prohibited: {action_type}")
        now = time.time()
        expiry = expires_at if expires_at is not None else now + 30 * 60
        if expiry <= now:
            raise ValueError("action plan must expire in the future")
        action_id = uuid.uuid4().hex
        status = "approved" if zone is ActionZone.GREEN else "proposed"
        payload_dict = dict(payload)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO business_action_plans (
                    id, run_id, zone, action_type, target, payload_json,
                    payload_sha256, max_spend_minor, currency, required_approver,
                    nonce, status, expires_at, created_at, approved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    action_id,
                    run["id"],
                    zone.value,
                    action_type,
                    target,
                    _json(payload_dict),
                    payload_sha256(payload_dict),
                    max_spend_minor,
                    currency.upper(),
                    required_approver,
                    uuid.uuid4().hex,
                    status,
                    expiry,
                    now,
                    now if status == "approved" else None,
                ),
            )
        return self.get_action(action_id)  # type: ignore[return-value]

    def get_action(self, action_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM business_action_plans WHERE id=?", (action_id,)
            ).fetchone()
        return _decode_action(row)

    def approve_action(
        self,
        action_id: str,
        *,
        key_id: str,
        signature_b64: str,
    ) -> dict[str, Any]:
        action = self._require_action(action_id)
        if action["zone"] != ActionZone.YELLOW.value:
            raise ActionApprovalError("only yellow-zone actions accept external approval")
        if action["status"] != "proposed":
            raise ActionApprovalError(f"action is not awaiting approval: {action['status']}")
        if action["expires_at"] <= time.time():
            raise ActionApprovalError("action plan has expired")
        verify_action_signature(
            action,
            key_id=key_id,
            signature_b64=signature_b64,
            trusted_keys=self._approval_keys,
        )
        now = time.time()
        with self._connect() as conn:
            cursor = conn.execute(
                """UPDATE business_action_plans
                   SET status='approved', approved_by_key_id=?, signature_b64=?, approved_at=?
                   WHERE id=? AND status='proposed'""",
                (key_id, signature_b64, now, action_id),
            )
            if cursor.rowcount != 1:
                raise ActionApprovalError("action approval raced with another state change")
        return self._require_action(action_id)

    def claim_action(
        self,
        action_id: str,
    ) -> dict[str, Any]:
        """Atomically claim one approved action for its registered handler."""

        action = self._require_action(action_id)
        if action["status"] != "approved":
            raise ActionApprovalError(f"action is not approved: {action['status']}")
        if action["expires_at"] <= time.time():
            raise ActionApprovalError("action approval has expired")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if action["max_spend_minor"] > 0:
                cost = conn.execute(
                    "SELECT id FROM business_budget_entries WHERE action_id=?", (action_id,)
                ).fetchone()
                if cost is None:
                    raise ActionApprovalError(
                        "paid action requires a budget entry before execution"
                    )
            cursor = conn.execute(
                """UPDATE business_action_plans
                   SET status='executing'
                   WHERE id=? AND status='approved'""",
                (action_id,),
            )
            if cursor.rowcount != 1:
                raise ActionApprovalError("action was already consumed")
        return self._require_action(action_id)

    def complete_action(
        self,
        action_id: str,
        *,
        result_evidence_id: str,
    ) -> dict[str, Any]:
        """Mark a claimed action complete only after result evidence exists."""

        action = self._require_action(action_id)
        if action["status"] != "executing":
            raise ActionApprovalError(f"action is not executing: {action['status']}")
        with self._connect() as conn:
            self._require_evidence_for_run(conn, result_evidence_id, action["run_id"])
            cursor = conn.execute(
                """UPDATE business_action_plans
                   SET status='executed', executed_at=?, result_evidence_id=?
                   WHERE id=? AND status='executing'""",
                (time.time(), result_evidence_id, action_id),
            )
            if cursor.rowcount != 1:
                raise ActionApprovalError("action completion raced with another state change")
        return self._require_action(action_id)

    def fail_action(
        self,
        action_id: str,
        *,
        result_evidence_id: str,
    ) -> dict[str, Any]:
        action = self._require_action(action_id)
        if action["status"] != "executing":
            raise ActionApprovalError(f"action is not executing: {action['status']}")
        with self._connect() as conn:
            self._require_evidence_for_run(conn, result_evidence_id, action["run_id"])
            conn.execute(
                """UPDATE business_action_plans
                   SET status='failed', executed_at=?, result_evidence_id=?
                   WHERE id=? AND status='executing'""",
                (time.time(), result_evidence_id, action_id),
            )
        return self._require_action(action_id)

    def dashboard(self, run_id_or_code: str) -> dict[str, Any]:
        run = self._require_run(run_id_or_code)
        with self._connect() as conn:
            metric_rows = conn.execute(
                "SELECT name, value, observed_at FROM business_metrics WHERE run_id=?",
                (run["id"],),
            ).fetchall()
            evidence_count = conn.execute(
                "SELECT COUNT(*) FROM business_evidence WHERE run_id=?", (run["id"],)
            ).fetchone()[0]
            paid_orders = conn.execute(
                "SELECT COUNT(*) FROM business_revenue_entries WHERE run_id=?", (run["id"],)
            ).fetchone()[0]
            action_counts = {
                row["status"]: row["count"]
                for row in conn.execute(
                    """SELECT status, COUNT(*) AS count FROM business_action_plans
                       WHERE run_id=? GROUP BY status""",
                    (run["id"],),
                ).fetchall()
            }
        metrics = {row["name"]: row["value"] for row in metric_rows}
        current_value = paid_orders if run["success_metric"] == "paid_orders" else metrics.get(
            run["success_metric"], 0
        )
        return {
            "run": run,
            "metrics": metrics,
            "paid_orders": paid_orders,
            "evidence_count": evidence_count,
            "action_counts": action_counts,
            "budget_remaining_minor": run["budget_limit_minor"] - run["spent_minor"],
            "success_current": current_value,
            "success_met": current_value >= run["success_target"],
        }

    def signing_payload(self, action_id: str) -> bytes:
        return action_signing_payload(self._require_action(action_id))

    def _require_run(self, run_id_or_code: str) -> dict[str, Any]:
        run = self.get_run(run_id_or_code)
        if run is None:
            raise BusinessRunError(f"business run not found: {run_id_or_code}")
        return run

    def _require_action(self, action_id: str) -> dict[str, Any]:
        action = self.get_action(action_id)
        if action is None:
            raise BusinessRunError(f"action plan not found: {action_id}")
        return action

    @staticmethod
    def _require_currency(run: Mapping[str, Any], currency: str) -> None:
        if run["budget_currency"] != currency.upper():
            raise ValueError(
                f"currency mismatch: run uses {run['budget_currency']}, got {currency.upper()}"
            )

    @staticmethod
    def _require_evidence_for_run(
        conn: sqlite3.Connection, evidence_id: str, run_id: str
    ) -> None:
        row = conn.execute(
            "SELECT run_id FROM business_evidence WHERE id=?", (evidence_id,)
        ).fetchone()
        if row is None or row["run_id"] != run_id:
            raise BusinessRunError("evidence does not belong to this business run")

    @staticmethod
    def _insert_evidence(
        conn: sqlite3.Connection,
        *,
        run_id: str,
        kind: str,
        label: str,
        value: Any,
        source_uri: str,
        observed_at: float | None,
    ) -> str:
        evidence_id = uuid.uuid4().hex
        observed = observed_at or time.time()
        created = time.time()
        value_json = _json(value)
        digest = payload_sha256(
            {
                "kind": kind,
                "label": label,
                "observed_at": observed,
                "source_uri": source_uri,
                "value": value,
            }
        )
        conn.execute(
            """INSERT INTO business_evidence (
                id, run_id, kind, label, value_json, source_uri,
                content_sha256, observed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                evidence_id,
                run_id,
                kind,
                label,
                value_json,
                source_uri or None,
                digest,
                observed,
                created,
            ),
        )
        return evidence_id

    def _get_budget_entry(self, entry_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM business_budget_entries WHERE id=?", (entry_id,)
            ).fetchone()
        return dict(row)

    def _get_revenue_entry(self, entry_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM business_revenue_entries WHERE id=?", (entry_id,)
            ).fetchone()
        return dict(row)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decode_run(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    result = dict(row)
    result["metadata"] = json.loads(result.pop("metadata_json"))
    return result


def _decode_evidence(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    result = dict(row)
    result["value"] = json.loads(result.pop("value_json"))
    return result


def _decode_action(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    result = dict(row)
    result["payload"] = json.loads(result.pop("payload_json"))
    return result
