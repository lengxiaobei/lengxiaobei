"""Permission and approval rules for the autonomous business executor.

Model-provider filters are deliberately not part of this boundary.  A model may
propose an action, but this module decides whether LengXiaobei may execute it.
Yellow-zone approval uses an external Ed25519 signer; the executor only keeps
trusted public keys and therefore cannot mint its own approval.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from enum import Enum
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class BusinessRunError(RuntimeError):
    """Base error for business execution state."""


class BudgetExceeded(BusinessRunError):
    """The requested spend would exceed the run's approved budget."""


class ActionNotAllowed(BusinessRunError):
    """The requested action is constitutionally prohibited."""


class ActionApprovalError(BusinessRunError):
    """A yellow-zone action lacks a valid external approval."""


class ActionZone(str, Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


_GREEN_ACTIONS = frozenset(
    {
        "database.query",
        "experiment.local",
        "local.file.read",
        "local.file.write",
        "memory.write",
        "model.inference",
    }
)
_YELLOW_ACTIONS = frozenset(
    {
        "external.ab_release",
        "external.email",
        "external.publish",
        "funds.reversible",
        "payment.preview",
        "system.environment",
    }
)
_RED_ACTIONS = frozenset(
    {
        "content.prohibited",
        "data.scrape.unauthorized",
        "identity.impersonation",
        "malware",
        "provider.safety.bypass",
    }
)


def classify_action(action_type: str) -> ActionZone:
    """Return the enforced zone for an action type.

    Unknown actions are yellow, never green.  That makes new integrations stop
    at an approval boundary until their policy is explicitly reviewed.
    """

    normalized = str(action_type or "").strip().lower()
    if _matches_policy(normalized, _RED_ACTIONS):
        return ActionZone.RED
    if _matches_policy(normalized, _GREEN_ACTIONS):
        return ActionZone.GREEN
    if _matches_policy(normalized, _YELLOW_ACTIONS):
        return ActionZone.YELLOW
    return ActionZone.YELLOW


def canonical_json_bytes(value: Mapping[str, Any] | list[Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def payload_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def action_signing_payload(action: Mapping[str, Any]) -> bytes:
    """Canonical bytes an external approver signs for one yellow action."""

    fields = {
        "action_type": action["action_type"],
        "currency": action["currency"],
        "expires_at": action["expires_at"],
        "id": action["id"],
        "max_spend_minor": action["max_spend_minor"],
        "nonce": action["nonce"],
        "payload_sha256": action["payload_sha256"],
        "required_approver": action["required_approver"],
        "run_id": action["run_id"],
        "target": action["target"],
        "zone": action["zone"],
    }
    return canonical_json_bytes(fields)


def load_trusted_public_keys(
    raw: str | None = None,
) -> dict[str, Ed25519PublicKey]:
    """Load ``key_id -> Ed25519 public key`` from JSON.

    Values may be PEM strings or ``base64:<raw-32-byte-key>``.  Only public
    keys are accepted.  The executor never loads or generates approval private
    keys.
    """

    source = raw if raw is not None else os.getenv("COLDX_ACTION_APPROVAL_KEYS_JSON", "")
    if raw is None and not source.strip():
        from backend.config import PROJECT_ROOT, _load_dotenv

        source = _load_dotenv(PROJECT_ROOT / ".env").get(
            "COLDX_ACTION_APPROVAL_KEYS_JSON", ""
        )
    if not source.strip():
        return {}
    try:
        parsed = json.loads(source)
    except json.JSONDecodeError as exc:
        raise ActionApprovalError("invalid COLDX_ACTION_APPROVAL_KEYS_JSON") from exc
    if not isinstance(parsed, dict):
        raise ActionApprovalError("approval keys must be a JSON object")

    result: dict[str, Ed25519PublicKey] = {}
    for key_id, encoded in parsed.items():
        if not isinstance(key_id, str) or not key_id.strip() or not isinstance(encoded, str):
            raise ActionApprovalError("approval key ids and values must be strings")
        result[key_id] = _parse_public_key(encoded)
    return result


def verify_action_signature(
    action: Mapping[str, Any],
    *,
    key_id: str,
    signature_b64: str,
    trusted_keys: Mapping[str, Ed25519PublicKey],
) -> None:
    key = trusted_keys.get(key_id)
    if key is None:
        raise ActionApprovalError(f"untrusted approval key: {key_id}")
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ActionApprovalError("approval signature is not valid base64") from exc
    try:
        key.verify(signature, action_signing_payload(action))
    except InvalidSignature as exc:
        raise ActionApprovalError("approval signature does not match this action") from exc


def public_key_to_config_value(key: Ed25519PublicKey) -> str:
    """Serialize a public key for tests and external approval tooling."""

    raw = key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return "base64:" + base64.b64encode(raw).decode("ascii")


def _parse_public_key(value: str) -> Ed25519PublicKey:
    if value.startswith("base64:"):
        try:
            raw = base64.b64decode(value.removeprefix("base64:"), validate=True)
            return Ed25519PublicKey.from_public_bytes(raw)
        except Exception as exc:  # noqa: BLE001
            raise ActionApprovalError("invalid base64 Ed25519 public key") from exc
    try:
        loaded = serialization.load_pem_public_key(value.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ActionApprovalError("invalid PEM approval public key") from exc
    if not isinstance(loaded, Ed25519PublicKey):
        raise ActionApprovalError("approval key must be Ed25519")
    return loaded


def _matches_policy(action_type: str, policies: frozenset[str]) -> bool:
    return any(action_type == policy or action_type.startswith(policy + ".") for policy in policies)
