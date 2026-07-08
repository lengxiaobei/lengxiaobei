from __future__ import annotations

from backend.config import get_settings


def test_backend_cors_origins_accept_csv_env(monkeypatch):
    monkeypatch.setenv(
        "BACKEND_CORS_ORIGINS",
        "http://127.0.0.1:15804,http://localhost:15804",
    )
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.backend_cors_origins == [
            "http://127.0.0.1:15804",
            "http://localhost:15804",
        ]
    finally:
        get_settings.cache_clear()


def test_backend_cors_origins_accept_json_env(monkeypatch):
    monkeypatch.setenv(
        "BACKEND_CORS_ORIGINS",
        '["http://127.0.0.1:5173", "http://localhost:5173"]',
    )
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.backend_cors_origins == [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ]
    finally:
        get_settings.cache_clear()
