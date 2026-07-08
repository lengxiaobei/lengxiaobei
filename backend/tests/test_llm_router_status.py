from __future__ import annotations

import asyncio

import httpx

from backend.core.llm.error_classifier import FailoverReason, classify_api_error
from backend.core.llm.router import ModelSpec, ProviderConfig, ProviderRouter


def test_invalid_api_key_text_is_auth() -> None:
    classified = classify_api_error("Invalid API Key")
    assert classified.reason == FailoverReason.AUTH
    assert classified.retryable is False
    assert classified.should_rotate_credential is True


def test_provider_specific_5xx_is_server_error() -> None:
    classified = classify_api_error("529 Unknown Status Code")

    assert classified.reason == FailoverReason.SERVER_ERROR
    assert classified.retryable is True


async def _raise_401(*args, **kwargs):
    request = httpx.Request("POST", "https://example.test/v1/chat/completions")
    response = httpx.Response(401, request=request, json={"error": {"message": "Invalid API Key"}})
    raise httpx.HTTPStatusError("401 Unauthorized", request=request, response=response)


def test_auth_failure_marks_provider_unusable(monkeypatch) -> None:
    router = ProviderRouter()
    provider = ProviderConfig(
        name="token-plan",
        base_url="https://example.test/v1",
        api_key="bad-key",
        models=[ModelSpec(id="mimo-v2.5-pro")],
    )
    router.register(provider)
    router.set_primary("token-plan")
    monkeypatch.setattr(router, "_call_provider", _raise_401)

    result = asyncio.run(router.chat([{"role": "user", "content": "ping"}]))
    status = router.get_status()["providers"]["token-plan"]

    assert result["error"]
    assert result["error_reason"] == "auth"
    assert status["healthy"] is False
    assert status["usable"] is False
    assert status["last_error_reason"] == "auth"
