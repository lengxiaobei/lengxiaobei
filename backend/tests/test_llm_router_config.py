from __future__ import annotations

import backend.core.llm.router as router_mod


def test_primary_provider_reads_provider_specific_models(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "minimax")
    monkeypatch.setenv("LLM_MODEL", "MiniMax-M3")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.minimax.io/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MINIMAX_MODELS", "MiniMax-M3,MiniMax-M2.7")
    monkeypatch.setenv("LLM_MINIMAX_PROTOCOL", "openai")
    router_mod.get_settings.cache_clear()

    router = router_mod.ProviderRouter()
    router.load_from_config()
    status = router.get_status()

    assert status["primary"] == "minimax"
    assert status["providers"]["minimax"]["models"] == ["MiniMax-M3", "MiniMax-M2.7"]
    assert status["providers"]["minimax"]["protocol"] == "openai"


def test_primary_provider_reads_dotenv_extra_models(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "minimax")
    monkeypatch.setenv("LLM_MODEL", "MiniMax-M3")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.minimax.chat/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MINIMAX_MODELS", raising=False)
    monkeypatch.setattr(
        router_mod,
        "_load_dotenv",
        lambda _path: {
            "LLM_MINIMAX_MODELS": "MiniMax-M3,MiniMax-M2.7,MiniMax-M2.7-highspeed",
            "LLM_MINIMAX_PROTOCOL": "openai",
        },
    )
    router_mod.get_settings.cache_clear()

    router = router_mod.ProviderRouter()
    router.load_from_config()
    status = router.get_status()

    assert status["providers"]["minimax"]["models"] == [
        "MiniMax-M3",
        "MiniMax-M2.7",
        "MiniMax-M2.7-highspeed",
    ]
    assert "" not in status["providers"]
