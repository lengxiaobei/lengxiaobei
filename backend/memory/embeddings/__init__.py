"""Pluggable embedding providers for the memory search roadmap.

Goal: replace the `HashEmbedding` fallback with a chain that prefers a real
remote provider (token-plan / OpenAI-compatible `/embeddings` endpoint),
falls back to a local model (`sentence-transformers/all-MiniLM-L6-v2`)
when the network is unavailable, and only as a last resort uses the
deterministic hash embedding so the system never hard-fails.

Public surface:
    EmbeddingProvider — protocol (encode(texts) -> list[list[float]])
    HashEmbeddingProvider — current 256-dim deterministic fallback
    OpenAICompatibleProvider — POST {base_url}/embeddings, OpenAI shape
    SentenceTransformerProvider — lazy-imports sentence-transformers
    build_default_provider(settings) — assembles the priority chain
    ProviderChain — tries members in order, caches embeddings per-text

Design notes:
- Encode operates on batches (`list[str]`) so providers can vectorize HTTP calls.
- `.name` and `.dims` are surfaced so callers (and the curator) can tell
  which backend produced a given embedding.
- The chain caches in-memory by text → embedding so the same query/text
  doesn't pay the round trip twice in a session.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading
from typing import Any, Protocol


logger = logging.getLogger(__name__)


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[一-鿿]+", re.UNICODE)
_CACHE_CAP = 4096


class EmbeddingProvider(Protocol):
    """Embedding backends must conform to this minimal interface."""

    name: str
    dims: int

    def encode(self, texts: list[str]) -> list[list[float]]: ...


# ── Provider implementations ───────────────────────────────────────


class HashEmbeddingProvider:
    """Deterministic 256-dim hash embedding — last-resort fallback.

    Equivalent to the original `HashEmbedding`.  Keyword overlap retrieval
    only; no semantic ability.  Kept so the system never hard-fails when
    network + sentence-transformers are both unavailable (CI, offline dev).
    """

    name = "hash"
    dims = 256

    def encode(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dims
            for token in _tokens_for_hash_embedding((text or "").lower()):
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                bucket = int.from_bytes(digest[:4], "big") % self.dims
                sign = 1.0 if digest[4] % 2 == 0 else -1.0
                vec[bucket] += sign
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out


def _tokens_for_hash_embedding(text: str) -> list[str]:
    tokens: list[str] = []
    for part in _TOKEN_RE.findall(text):
        if re.fullmatch(r"[一-鿿]+", part):
            tokens.extend(part)
            tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
        else:
            tokens.append(part)
    return tokens


class OpenAICompatibleProvider:
    """OpenAI-compatible /embeddings endpoint (token-plan, Ollama, vLLM, ...).

    POSTs a single batch per call.  Probes the endpoint once on init to
    fail fast if the model isn't available — callers can then drop this
    provider and continue down the chain.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 20.0,
    ):
        self.name = f"openai:{model}"
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        # Probe once so the chain can skip us if the endpoint rejects the model.
        self.dims = self._probe()

    def _probe(self) -> int:
        try:
            vec = self._call(["健康检查 probe"])[0]
            return len(vec)
        except Exception as exc:
            raise RuntimeError(f"embedding provider probe failed: {exc}") from exc

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._call(texts)

    def _call(self, texts: list[str]) -> list[list[float]]:
        import httpx  # local import so missing dep doesn't blow up at module load

        url = f"{self.base_url}/embeddings"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {"model": self.model, "input": texts}
        with httpx.Client(timeout=self.timeout) as client:
            res = client.post(url, json=body, headers=headers)
            res.raise_for_status()
            data = res.json()
        items = data.get("data") or []
        return [item["embedding"] for item in items]


class SentenceTransformerProvider:
    """Local sentence-transformers — offline semantic fallback.

    Lazy imports so we don't pull torch at module load.  Default model is
    `all-MiniLM-L6-v2` (≈ 90 MB, 384-dim).  Override via
    SENTENCE_TRANSFORMERS_MODEL env.
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer  # noqa: PLC0415

        self.name = f"local:{model_name}"
        self._model = SentenceTransformer(model_name)
        # Probe to know the dim
        probe = self._model.encode(["probe"], convert_to_numpy=True)
        self.dims = int(probe.shape[1])

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        arr = self._model.encode(texts, convert_to_numpy=True, normalize_embeddings=True)
        return [list(map(float, row)) for row in arr]


class FastEmbedProvider:
    """fastembed-backed local provider (ONNX runtime, no torch).

    Default model `BAAI/bge-small-zh-v1.5` is bilingual zh/en, 512 dims,
    ≈ 130 MB cached under `~/.cache/fastembed/`.  Heavier MiniLM-L6 (~90 MB)
    is the en-only alternative.  Override via FASTEMBED_MODEL env.
    """

    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5"):
        from fastembed import TextEmbedding  # noqa: PLC0415

        self.name = f"fastembed:{model_name.split('/')[-1]}"
        self._model = TextEmbedding(model_name=model_name)
        # Probe + cache dims so callers don't pay for it later.
        probe = next(iter(self._model.embed(["probe"])))
        self.dims = len(probe)

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [list(map(float, vec)) for vec in self._model.embed(texts)]


# ── Provider chain (the public face) ──────────────────────────────


class ProviderChain:
    """Try providers in order; cache results per text.

    .name reflects the *current* provider — if every member fails for a
    given call the chain drops to the next member in priority order and
    updates .name to reflect what actually answered.
    """

    def __init__(self, providers: list[EmbeddingProvider]):
        if not providers:
            raise ValueError("at least one provider is required")
        self._providers = providers
        self._lock = threading.Lock()
        self._cache: dict[str, list[float]] = {}
        # Surface the first provider's identity by default; encode() may shift
        # this if the head provider fails.
        self.name = providers[0].name
        self.dims = providers[0].dims

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        # Serve from cache where possible; collect misses to send to a provider.
        results: list[list[float] | None] = [None] * len(texts)
        miss_indices: list[int] = []
        miss_texts: list[str] = []
        for idx, t in enumerate(texts):
            cached = self._cache.get(t)
            if cached is not None:
                results[idx] = cached
            else:
                miss_indices.append(idx)
                miss_texts.append(t)

        if miss_texts:
            embeddings: list[list[float]] | None = None
            for provider in self._providers:
                try:
                    embeddings = provider.encode(miss_texts)
                    if embeddings is None or len(embeddings) != len(miss_texts):
                        raise RuntimeError(
                            f"{provider.name} returned {len(embeddings) if embeddings else 0} "
                            f"embeddings for {len(miss_texts)} texts"
                        )
                    # Pin the chain's surfaced name+dims to whoever actually served.
                    self.name = provider.name
                    self.dims = provider.dims
                    break
                except Exception as exc:
                    logger.warning("embedding provider %s failed, trying next: %s", provider.name, exc)
            if embeddings is None:
                # Should be unreachable thanks to HashEmbeddingProvider at the end.
                raise RuntimeError("all embedding providers failed")
            # Stash in cache + slot into results.
            with self._lock:
                if len(self._cache) > _CACHE_CAP:
                    self._cache.clear()
                for offset, vec in zip(miss_indices, embeddings):
                    results[offset] = vec
                    self._cache[texts[offset]] = vec

        return [r for r in results if r is not None]

    def encode_one(self, text: str) -> list[float]:
        return self.encode([text])[0]


# ── Factory ────────────────────────────────────────────────────────


def build_default_provider(settings: Any | None = None) -> ProviderChain:
    """Build the project-default chain: remote → fastembed (local ONNX) →
    sentence-transformers → hash.

    Reads either the passed `settings` object (preferred for tests / DI)
    or process env.  Returns a ProviderChain that always succeeds — at
    minimum the hash fallback answers.
    """
    base_url = _get(settings, "llm_base_url", "LLM_BASE_URL", "")
    api_key = _get(settings, "llm_api_key", "LLM_API_KEY", "")
    embedding_model = os.getenv("EMBEDDING_MODEL", "mimo-embedding-v1")
    fastembed_model = os.getenv("FASTEMBED_MODEL", "BAAI/bge-small-zh-v1.5")
    local_model = os.getenv("SENTENCE_TRANSFORMERS_MODEL", "all-MiniLM-L6-v2")

    providers: list[EmbeddingProvider] = []

    # Tier 1: remote (only if we have a base URL).  Probe inside the ctor —
    # any failure (model not served, network, …) drops it before we hand
    # the chain to callers.
    if base_url and not _flag("EMBEDDINGS_DISABLE_REMOTE"):
        try:
            providers.append(OpenAICompatibleProvider(
                base_url=base_url,
                api_key=api_key,
                model=embedding_model,
            ))
            logger.info("embedding tier 1: openai:%s @ %s", embedding_model, base_url)
        except Exception as exc:
            logger.info("embedding tier 1 unavailable (%s); falling through", exc)

    # Tier 2: fastembed (ONNX runtime, no torch — ~130MB cached model).
    # Preferred local backend because zh/en bilingual model is available
    # without pulling the full sentence-transformers stack.
    if not _flag("EMBEDDINGS_DISABLE_FASTEMBED"):
        try:
            providers.append(FastEmbedProvider(fastembed_model))
            logger.info("embedding tier 2: fastembed:%s", fastembed_model)
        except Exception as exc:
            logger.info("embedding tier 2 unavailable (%s)", exc)

    # Tier 3: sentence-transformers (pulls torch — ~1GB).  Off by default
    # so the chain falls past it unless explicitly enabled via
    # EMBEDDINGS_ENABLE_ST=1.
    if _flag("EMBEDDINGS_ENABLE_ST"):
        try:
            providers.append(SentenceTransformerProvider(local_model))
            logger.info("embedding tier 3: local:%s", local_model)
        except Exception as exc:
            logger.info("embedding tier 3 unavailable (%s)", exc)

    # Tier 4: deterministic hash — always available.
    providers.append(HashEmbeddingProvider())
    logger.info("embedding fallback: hash (always-on)")

    return ProviderChain(providers)


def _get(settings: Any | None, attr: str, env: str, default: str) -> str:
    if settings is not None:
        val = getattr(settings, attr, None)
        if val:
            return str(val)
    return os.getenv(env, default)


def _flag(name: str) -> bool:
    return os.getenv(name, "").lower() in ("1", "true", "yes")


__all__ = [
    "EmbeddingProvider",
    "HashEmbeddingProvider",
    "OpenAICompatibleProvider",
    "SentenceTransformerProvider",
    "FastEmbedProvider",
    "ProviderChain",
    "build_default_provider",
]
