"""Learning from use: answer feedback, admin-approved learned examples, embedding retrieval.

* ``embeddings`` - Voyage AI embeddings (optional; ``EMBEDDINGS_PROVIDER=voyage``)
* ``store``      - feedback, learned examples and the embedding cache in the ``app`` schema
* ``selector``   - few-shot example choice: keyword + embedding ranking, merged with RRF
"""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from pizzapulse.config import EmbeddingSettings
from pizzapulse.learning.embeddings import Embedder, EmbeddingError, VoyageEmbedder
from pizzapulse.learning.selector import HybridExampleSelector, content_hash, fuse
from pizzapulse.learning.store import (
    ExampleBank,
    LearnedExample,
    LearningStore,
    PgLearningStore,
    question_key,
)
from pizzapulse.semantic.catalog import Catalog


def create_embedder(settings: EmbeddingSettings) -> Embedder | None:
    """The configured embedder, or None (keyword ranking only)."""
    if not settings.enabled:
        return None
    return VoyageEmbedder(settings.api_key, settings.model, timeout_s=settings.timeout_s)


def create_selector(
    catalog: Catalog, app_pool: ConnectionPool, settings: EmbeddingSettings
) -> HybridExampleSelector:
    """Production selector: catalog + approved learned examples, with embeddings if configured."""
    return HybridExampleSelector(catalog, PgLearningStore(app_pool), create_embedder(settings))


__all__ = [
    "Embedder",
    "EmbeddingError",
    "ExampleBank",
    "HybridExampleSelector",
    "LearnedExample",
    "LearningStore",
    "PgLearningStore",
    "VoyageEmbedder",
    "content_hash",
    "create_embedder",
    "create_selector",
    "fuse",
    "question_key",
]
