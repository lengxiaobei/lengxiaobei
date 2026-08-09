"""Real action-handler gateway for governed business execution.

An ActionPlan row is not work.  This gateway is the only supported path from
an approved plan to an executed state: it claims the plan once, invokes an
explicitly registered handler, records immutable result evidence, and only then
marks the action executed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.business.governance import BusinessRunError
from backend.storage.business_store import SQLiteBusinessStore


ActionHandler = Callable[[dict[str, Any]], Any]


class ActionHandlerMissing(BusinessRunError):
    """No reviewed adapter owns this action type."""


class BusinessActionExecutor:
    """Dispatch approved plans only to explicit, reviewed action adapters."""

    def __init__(self, store: SQLiteBusinessStore) -> None:
        self._store = store
        self._handlers: dict[str, ActionHandler] = {}

    def register(self, action_type: str, handler: ActionHandler) -> None:
        normalized = str(action_type or "").strip().lower()
        if not normalized:
            raise ValueError("action_type is required")
        if normalized in self._handlers:
            raise ValueError(f"action handler already registered: {normalized}")
        self._handlers[normalized] = handler

    def execute(self, action_id: str) -> dict[str, Any]:
        action = self._store.get_action(action_id)
        if action is None:
            raise BusinessRunError(f"action plan not found: {action_id}")
        handler = self._handlers.get(action["action_type"].strip().lower())
        if handler is None:
            raise ActionHandlerMissing(
                f"no reviewed handler for action type: {action['action_type']}"
            )

        claimed = self._store.claim_action(action_id)
        try:
            result = handler(claimed)
        except Exception as exc:
            evidence = self._store.add_evidence(
                claimed["run_id"],
                kind="action_failure",
                label=claimed["action_type"],
                value={"error_type": type(exc).__name__, "error": str(exc)},
                source_uri=f"handler:{claimed['action_type']}",
            )
            self._store.fail_action(action_id, result_evidence_id=evidence["id"])
            raise

        evidence = self._store.add_evidence(
            claimed["run_id"],
            kind="action_result",
            label=claimed["action_type"],
            value=result,
            source_uri=f"handler:{claimed['action_type']}",
        )
        return self._store.complete_action(action_id, result_evidence_id=evidence["id"])
