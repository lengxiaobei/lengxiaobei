"""Canonical ASGI entrypoint for the LengXiaobei local agent gateway.

Run with:
    uvicorn backend.main:app --reload --port 8000
"""

from backend.gateway.server import create_app

app = create_app()
