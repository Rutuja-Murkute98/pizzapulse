"""Pick few-shot examples from the catalog *and* admin-approved learned examples.

Two rankings are merged with reciprocal rank fusion (RRF, k=60):

* keyword: the transparent scoring in ``semantic.retrieval.rank_examples`` (always available);
* semantic: cosine distance between Voyage embeddings of the question and of each example
  question, computed by pgvector (only when embeddings are configured).

Anything that goes wrong on the semantic side (no API key, Voyage down, database error) is
logged and the keyword ranking is used alone, so a question is never blocked by retrieval.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Sequence

import psycopg
from psycopg_pool import PoolTimeout

from pizzapulse.learning.embeddings import Embedder, EmbeddingError
from pizzapulse.learning.store import ExampleBank, LearnedExample
from pizzapulse.semantic.catalog import Catalog, Example
from pizzapulse.semantic.retrieval import rank_examples

logger = logging.getLogger(__name__)

RRF_K = 60
REFRESH_S = 60.0  # how long approved examples are cached per process
_FAILURES = (EmbeddingError, psycopg.Error, PoolTimeout)


def content_hash(text: str) -> str:
    """Cache key for an embedded text."""
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def as_example(learned: LearnedExample) -> Example:
    """A learned example in the catalog's shape (untrusted: escaped in prompts)."""
    return Example(
        id=f"learned-{learned.example_id}",
        question=learned.question,
        sql=learned.sql,
        tags=(),
        context=learned.context,
        trusted=False,
    )


def fuse(rankings: Sequence[Sequence[Example]]) -> list[Example]:
    """Reciprocal rank fusion; ties keep the order of the first ranking."""
    scores: dict[str, float] = {}
    first: dict[str, tuple[int, Example]] = {}
    for ranking in rankings:
        for rank, ex in enumerate(ranking):
            scores[ex.id] = scores.get(ex.id, 0.0) + 1.0 / (RRF_K + rank + 1)
            first.setdefault(ex.id, (len(first), ex))
    return [
        ex for _, (_, ex) in sorted(first.items(), key=lambda item: (-scores[item[0]], item[1][0]))
    ]


class HybridExampleSelector:
    """``ExampleSelector`` over catalog + approved learned examples."""

    def __init__(
        self,
        catalog: Catalog,
        bank: ExampleBank | None,
        embedder: Embedder | None = None,
        *,
        refresh_s: float = REFRESH_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.catalog = catalog
        self._bank = bank
        self._embedder = embedder
        self._refresh_s = refresh_s
        self._clock = clock
        self._lock = threading.Lock()
        self._learned: list[Example] = []
        self._loaded_at: float | None = None
        self._embedded: set[str] = set()

    # ---------------------------------------------------------------- selection
    def select(self, question: str, metric_keys: tuple[str, ...], k: int) -> tuple[Example, ...]:
        """The k best examples for the question."""
        candidates = [*self.catalog.examples, *self.learned()]
        keyword = rank_examples(question, candidates, metric_keys=metric_keys)
        semantic = self._semantic(question, candidates)
        ranked = fuse([keyword, semantic]) if semantic else keyword
        chosen = tuple(ranked[:k])
        logger.info(
            "examples: %s (semantic=%s, learned=%d)",
            [ex.id for ex in chosen],
            bool(semantic),
            sum(not ex.trusted for ex in candidates),
        )
        return chosen

    def learned(self) -> list[Example]:
        """Approved learned examples (cached for ``refresh_s``; stale copy kept on errors)."""
        if self._bank is None:
            return []
        now = self._clock()
        with self._lock:
            fresh = self._loaded_at is not None and now - self._loaded_at < self._refresh_s
            if fresh:
                return list(self._learned)
            try:
                self._learned = [as_example(e) for e in self._bank.examples("approved")]
            except _FAILURES as exc:
                logger.warning("could not load learned examples: %s", type(exc).__name__)
            self._loaded_at = now
            return list(self._learned)

    def _semantic(self, question: str, candidates: Sequence[Example]) -> list[Example]:
        # User-derived examples can contain personal data. Keep them out of external embeddings.
        candidates = [ex for ex in candidates if ex.trusted]
        if self._embedder is None or self._bank is None or not candidates:
            return []
        model = self._embedder.model
        by_hash = {content_hash(ex.question): ex for ex in candidates}
        try:
            self._ensure_embedded(model, by_hash)
            query = self._embedder.embed([question], "query")[0]
            order = self._bank.nearest(model, query, list(by_hash), limit=len(by_hash))
        except _FAILURES as exc:
            logger.warning("semantic example ranking unavailable: %s", type(exc).__name__)
            return []
        return [by_hash[h] for h in order if h in by_hash]

    def _ensure_embedded(self, model: str, by_hash: dict[str, Example]) -> None:
        assert self._bank is not None and self._embedder is not None
        unknown = [h for h in by_hash if h not in self._embedded]
        if not unknown:
            return
        have = self._bank.embedded_hashes(model, unknown)
        missing = [h for h in unknown if h not in have]
        if missing:
            vectors = self._embedder.embed([by_hash[h].question for h in missing], "document")
            self._bank.put_embeddings(model, dict(zip(missing, vectors, strict=True)))
            logger.info("embedded %d example questions with %s", len(missing), model)
        with self._lock:
            self._embedded.update(unknown)
