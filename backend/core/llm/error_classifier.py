"""Structured error classification for LLM API failures."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass


class FailoverReason(str, enum.Enum):
    """LLM API failure taxonomy."""
    AUTH = "auth"                    # 401, invalid API key
    BILLING = "billing"              # 402, quota exhausted
    RATE_LIMIT = "rate_limit"        # 429, too many requests
    CONTEXT_OVERFLOW = "context_overflow"  # context too large
    PAYLOAD_TOO_LARGE = "payload_too_large"  # request body too large
    CONTENT_POLICY = "content_policy"  # content policy violation
    MODEL_NOT_FOUND = "model_not_found"  # 404, model doesn't exist
    TIMEOUT = "timeout"              # request timeout
    SERVER_ERROR = "server_error"    # 500, 502, 503, 504
    OVERLOADED = "overloaded"        # provider overloaded
    UNKNOWN = "unknown"


@dataclass
class ClassifiedError:
    """Classification result with recovery action flags."""
    reason: FailoverReason
    retryable: bool
    should_compress: bool      # trigger context compression
    should_rotate_credential: bool  # rotate API key
    should_fallback: bool      # try next provider
    retry_after_seconds: float  # backoff duration (0 = immediate)
    message: str


# Patterns for classification
_CONTEXT_OVERFLOW_PATTERNS = [
    r"context.*(?:length|window|too long|exceed)",
    r"(?:max|maximum).*tokens.*exceed",
    r"token.*limit.*exceed",
    r"request.*too large",
    r"payload.*too large",
    r"context_length_exceeded",
    r"maximum.context.length",
]

_RATE_LIMIT_PATTERNS = [
    r"rate.?limit",
    r"too many requests",
    r"quota.*exceed",
    r"throttl",
    r"please.*slow.*down",
]

_BILLING_PATTERNS = [
    r"billing",
    r"insufficient.*(?:funds|credit|quota)",
    r"payment.*required",
    r"subscription.*(?:expired|inactive)",
    r"usage.*limit.*exceed",
]

_CONTENT_POLICY_PATTERNS = [
    r"content.*policy",
    r"safety.*(?:violation|block|filter)",
    r"harmful.*content",
    r"blocked.*(?:content|output)",
    r"content_filter",
]


def classify_api_error(error: Exception | str, status_code: int = 0) -> ClassifiedError:
    """Classify an LLM API error into a structured FailoverReason.

    Args:
        error: The exception or error message string.
        status_code: HTTP status code if available.

    Returns:
        ClassifiedError with recovery action flags.
    """
    text = str(error).lower()
    status = status_code or _extract_status_code(text)

    # 401 — Auth
    if status == 401 or "unauthorized" in text or re.search(r"invalid.*(?:api.?key|token)", text):
        return ClassifiedError(
            reason=FailoverReason.AUTH,
            retryable=False,
            should_compress=False,
            should_rotate_credential=True,
            should_fallback=True,
            retry_after_seconds=0,
            message=str(error)[:200],
        )

    # 402 — Billing vs rate limit disambiguation
    if status == 402:
        if _matches_any(text, _BILLING_PATTERNS):
            return ClassifiedError(
                reason=FailoverReason.BILLING,
                retryable=False,
                should_compress=False,
                should_rotate_credential=True,
                should_fallback=True,
                retry_after_seconds=0,
                message=str(error)[:200],
            )
        # 402 without billing keywords is likely transient usage limit
        return ClassifiedError(
            reason=FailoverReason.RATE_LIMIT,
            retryable=True,
            should_compress=False,
            should_rotate_credential=False,
            should_fallback=False,
            retry_after_seconds=30,
            message=str(error)[:200],
        )

    # 404 — Model not found
    if status == 404 or re.search(r"model.*not.*found", text):
        return ClassifiedError(
            reason=FailoverReason.MODEL_NOT_FOUND,
            retryable=False,
            should_compress=False,
            should_rotate_credential=False,
            should_fallback=True,
            retry_after_seconds=0,
            message=str(error)[:200],
        )

    # 429 — Rate limit
    if status == 429 or _matches_any(text, _RATE_LIMIT_PATTERNS):
        retry_after = _extract_retry_after(text)
        return ClassifiedError(
            reason=FailoverReason.RATE_LIMIT,
            retryable=True,
            should_compress=False,
            should_rotate_credential=False,
            should_fallback=False,
            retry_after_seconds=retry_after,
            message=str(error)[:200],
        )

    # Context overflow (usually 400 or custom error)
    if _matches_any(text, _CONTEXT_OVERFLOW_PATTERNS):
        return ClassifiedError(
            reason=FailoverReason.CONTEXT_OVERFLOW,
            retryable=True,
            should_compress=True,
            should_rotate_credential=False,
            should_fallback=False,
            retry_after_seconds=0,
            message=str(error)[:200],
        )

    # Content policy
    if _matches_any(text, _CONTENT_POLICY_PATTERNS):
        return ClassifiedError(
            reason=FailoverReason.CONTENT_POLICY,
            retryable=False,
            should_compress=False,
            should_rotate_credential=False,
            should_fallback=True,
            retry_after_seconds=0,
            message=str(error)[:200],
        )

    # 5xx — Server error, including provider-specific codes like 529.
    if 500 <= status < 600:
        return ClassifiedError(
            reason=FailoverReason.SERVER_ERROR,
            retryable=True,
            should_compress=False,
            should_rotate_credential=False,
            should_fallback=True,
            retry_after_seconds=5,
            message=str(error)[:200],
        )

    # Timeout
    if "timeout" in text or "timed out" in text:
        return ClassifiedError(
            reason=FailoverReason.TIMEOUT,
            retryable=True,
            should_compress=False,
            should_rotate_credential=False,
            should_fallback=False,
            retry_after_seconds=3,
            message=str(error)[:200],
        )

    # Billing (non-402 patterns)
    if _matches_any(text, _BILLING_PATTERNS):
        return ClassifiedError(
            reason=FailoverReason.BILLING,
            retryable=False,
            should_compress=False,
            should_rotate_credential=True,
            should_fallback=True,
            retry_after_seconds=0,
            message=str(error)[:200],
        )

    # Default — unknown
    return ClassifiedError(
        reason=FailoverReason.UNKNOWN,
        retryable=True,
        should_compress=False,
        should_rotate_credential=False,
        should_fallback=True,
        retry_after_seconds=2,
        message=str(error)[:200],
    )


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text) for p in patterns)


def _extract_status_code(text: str) -> int:
    """Try to extract HTTP status code from error text."""
    leading = re.match(r"\s*(\d{3})\b", text)
    if leading:
        code = int(leading.group(1))
        if 400 <= code < 600:
            return code
    match = re.search(r"(?:status.*?|code.*?)(\d{3})", text)
    if match:
        code = int(match.group(1))
        if 400 <= code < 600:
            return code
    return 0


def _extract_retry_after(text: str) -> float:
    """Try to extract retry-after seconds from error text."""
    match = re.search(r"retry.*?(\d+)", text)
    if match:
        return float(match.group(1))
    return 15  # default backoff
