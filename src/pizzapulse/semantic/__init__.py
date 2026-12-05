"""Semantic layer: what the data means, in business terms (ADR-0008/0009).

* ``catalog``   - loads the YAML definitions (tables, metrics, glossary, stores, examples)
* ``dates``     - turns date phrases into concrete IST ranges
* ``stores``    - matches store mentions to the manager's stores
* ``retrieval`` - builds the prompt context (stable schema text + relevant examples)
"""

from pizzapulse.semantic.catalog import Catalog, CatalogError, Example, Metric, load_catalog
from pizzapulse.semantic.dates import (
    DatePhraseError,
    DateRange,
    find_date_phrases,
    resolve_date_phrase,
)
from pizzapulse.semantic.retrieval import ExampleSelector, PromptContext, build_prompt_context
from pizzapulse.semantic.stores import StoreResolution, VisibleStore, resolve_stores

__all__ = [
    "Catalog",
    "CatalogError",
    "DatePhraseError",
    "DateRange",
    "Example",
    "ExampleSelector",
    "Metric",
    "PromptContext",
    "StoreResolution",
    "VisibleStore",
    "build_prompt_context",
    "find_date_phrases",
    "load_catalog",
    "resolve_date_phrase",
    "resolve_stores",
]
