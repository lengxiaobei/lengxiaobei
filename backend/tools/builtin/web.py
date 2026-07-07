"""Web fetch tool.

参考来源：OpenClaw web toolkit。这里只提供最小 HTTP fetch；生产环境应加 allowlist、缓存和清洗。
"""

from __future__ import annotations

import httpx


# Reasonable default UA — many sites 200/403 anonymous ``python-httpx``
# (or worse, redirect to a JS challenge) without one.  The same UA is
# used by the gpto/bing search backends via ``_http_get_text`` in
# ``backend/core/runtime_tools.py``; keep them in sync.
_DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)

# Cap chained redirects so a 301-loop doesn't pin a worker.  5 matches
# the RFC-recommended upper bound and is generous for the well-known
# ``http → https → www → path`` style chains.
_MAX_REDIRECTS = 5

# Cap response body — a 50 MB unfiltered HTML body is wasteful and
# risks OOM on the gateway.  Real pages rarely exceed 2 MB; 5 MB
# covers lazy-loaded SPAs comfortably.
_MAX_BODY_BYTES = 5 * 1024 * 1024


async def fetch(url: str, timeout: int = 20) -> str:
    """Fetch ``url`` and return its text body.

    Follows up to 5 redirects (so a 301 to a canonical host doesn't
    bubble up as an exception to the caller) and identifies as a
    normal Chrome on macOS so server-side bot challenges don't kick
    in.  4xx/5xx still raise — those are real failures.
    """
    async with httpx.AsyncClient(
        follow_redirects=True,
        max_redirects=_MAX_REDIRECTS,
        headers={
            "User-Agent": _DEFAULT_UA,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
        timeout=timeout,
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        # ``iter_text`` would let us stream, but ``text`` materialises
        # once and we cap with a slice below to keep memory bounded.
        body = resp.text
        if len(body) > _MAX_BODY_BYTES:
            body = body[:_MAX_BODY_BYTES]
        return body
