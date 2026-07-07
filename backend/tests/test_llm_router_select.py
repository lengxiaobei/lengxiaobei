from __future__ import annotations

import pytest

from backend.core.llm.router import ModelSpec, ProviderConfig, ProviderRouter


def test_select_primary_rejects_unusable_provider() -> None:
    router = ProviderRouter()
    router.register(
        ProviderConfig(
            name="token-plan",
            base_url="https://example.test/v1",
            api_key="bad-key",
            models=[ModelSpec(id="mimo-v2.5-pro")],
        )
    )

    with pytest.raises(RuntimeError, match="not usable"):
        router.select_primary("token-plan", "mimo-v2.5-pro")


def test_select_primary_accepts_verified_provider() -> None:
    router = ProviderRouter()
    provider = ProviderConfig(
        name="minimax",
        base_url="https://example.test/v1",
        api_key="ok-key",
        models=[ModelSpec(id="MiniMax-M1"), ModelSpec(id="MiniMax-Text-01")],
    )
    provider._healthy = True
    router.register(provider)

    status = router.select_primary("minimax", "MiniMax-Text-01")

    assert status["primary"] == "minimax"
    assert status["providers"]["minimax"]["usable"] is True
    assert status["providers"]["minimax"]["models"][0] == "MiniMax-Text-01"
