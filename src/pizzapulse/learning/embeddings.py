"""Text embeddings for example retrieval, from the Voyage AI REST API (no SDK dependency).

Only example questions and the manager's question (after phone/e-mail scrubbing) are sent;
never result rows, SQL results or anything from the ``pii`` schema.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any, Literal, Protocol

logger = logging.getLogger(__name__)

VOYAGE_URL = "https://api.voyageai.com/v1/embeddings"
MAX_BATCH = 128  # Voyage allows 1000 inputs per request; examples are short
InputType = Literal["query", "document"]


class EmbeddingError(Exception):
    """Embeddings could not be computed (callers fall back to keyword ranking)."""


class Embedder(Protocol):
    """Turns texts into vectors."""

    model: str

    def embed(self, texts: Sequence[str], input_type: InputType) -> list[list[float]]:
        """One vector per text, in order. Raises EmbeddingError."""
        ...


Opener = Callable[..., Any]


class VoyageEmbedder:
    """``Embedder`` backed by ``POST /v1/embeddings``. Retries once on 429 and 5xx."""

    def __init__(
        self,
        api_key: str,
        model: str = "voyage-4",
        *,
        timeout_s: float = 5.0,
        opener: Opener | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("a Voyage API key is required")
        self.model = model
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._open = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        return f"VoyageEmbedder(model={self.model!r}, api_key=***)"

    def embed(self, texts: Sequence[str], input_type: InputType) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), MAX_BATCH):
            vectors.extend(self._batch(list(texts[start : start + MAX_BATCH]), input_type))
        return vectors

    def _batch(self, texts: list[str], input_type: InputType) -> list[list[float]]:
        if not texts:
            return []
        body = json.dumps({"input": texts, "model": self.model, "input_type": input_type})
        request = urllib.request.Request(
            VOYAGE_URL,
            data=body.encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
        )
        payload = self._send(request)
        try:
            data = sorted(payload["data"], key=lambda d: d["index"])
            vectors = [[float(x) for x in d["embedding"]] for d in data]
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbeddingError("unexpected response from the Voyage API") from exc
        if len(vectors) != len(texts):
            raise EmbeddingError(f"expected {len(texts)} embeddings, got {len(vectors)}")
        tokens = (payload.get("usage") or {}).get("total_tokens")
        logger.info("embeddings model=%s inputs=%d tokens=%s", self.model, len(texts), tokens)
        return vectors

    def _send(self, request: urllib.request.Request) -> dict[str, Any]:
        for attempt in (1, 2):
            started = time.perf_counter()
            try:
                with self._open(request, timeout=self._timeout_s) as response:
                    payload = json.loads(response.read().decode())
                    if not isinstance(payload, dict):
                        raise EmbeddingError("unexpected response from the Voyage API")
                    return payload
            except urllib.error.HTTPError as exc:
                retryable = exc.code == 429 or exc.code >= 500
                logger.warning("Voyage API returned %s (attempt %d)", exc.code, attempt)
                if not retryable or attempt == 2:
                    raise EmbeddingError(f"the Voyage API returned {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                logger.warning(
                    "Voyage API unreachable after %.0f ms: %s",
                    (time.perf_counter() - started) * 1000,
                    type(exc).__name__,
                )
                if attempt == 2:
                    raise EmbeddingError("could not reach the Voyage API") from exc
            time.sleep(0.5)
        raise EmbeddingError("could not reach the Voyage API")  # pragma: no cover
