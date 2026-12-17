"""Pick the semantic context for one question and render it as prompt text (ADR-0003/0008).

The schema is small, so the full curated schema, metric definitions and glossary are always
included. They form a **byte-stable prefix** that is identical for every question, which is
what makes prompt caching work. Only the few-shot examples (and the detected metrics/tables,
for logging) vary per question, and they are rendered separately to go after the cached part.

Example selection is a transparent keyword score: shared words, matching metric aliases and
matching kinds of date phrase. No embeddings are needed at this size.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from pizzapulse.semantic.catalog import Catalog, Example, load_catalog
from pizzapulse.semantic.dates import find_date_phrases

DEFAULT_EXAMPLES = 4

_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "at", "be", "by", "did", "do", "does", "for", "from", "how",
        "i", "in", "is", "it", "last", "me", "my", "of", "on", "or", "our", "show", "the",
        "this", "to", "us", "was", "we", "were", "what", "when", "which", "who", "why", "with",
        "you", "your",
    }  # fmt: skip
)
# Keywords that point at a table, beyond what metric definitions already imply.
_TABLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "deliveries": (
        "delivery",
        "deliveries",
        "deliver",
        "rider",
        "riders",
        "late",
        "rating",
        "ratings",
        "area",
        "areas",
        "locality",
        "distance",
    ),
    "staff": ("rider", "riders", "staff", "employee", "employees", "team"),
    "customers": ("customer", "customers", "loyalty", "member", "members", "repeat", "new"),
    "promotions": (
        "promo",
        "promotion",
        "promotions",
        "offer",
        "offers",
        "coupon",
        "discount",
        "campaign",
    ),
    "menu_items": (
        "pizza",
        "pizzas",
        "item",
        "items",
        "menu",
        "product",
        "products",
        "veg",
        "size",
        "sizes",
        "combo",
        "combos",
        "side",
        "sides",
        "drink",
        "dessert",
    ),
    "order_items": ("pizza", "pizzas", "item", "items", "product", "products", "sold", "units"),
    "stores": ("store", "stores", "outlet", "outlets", "branch", "compare"),
    "special_days": (
        "festival",
        "holiday",
        "diwali",
        "christmas",
        "eid",
        "sankranti",
        "match",
        "ipl",
        "final",
        "valentine",
    ),
}


class ExampleSelector(Protocol):
    """Picks the few-shot examples for a question (keyword scoring by default)."""

    def select(self, question: str, metric_keys: tuple[str, ...], k: int) -> tuple[Example, ...]:
        """The k most relevant examples, best first."""
        ...


@dataclass(frozen=True)
class PromptContext:
    """Semantic context for one question."""

    static_text: str  # schema + metrics + glossary: identical for every question (cacheable)
    examples: tuple[Example, ...]
    metric_keys: tuple[str, ...]
    tables: tuple[str, ...]

    def examples_text(self) -> str:
        """The selected few-shot examples, rendered for the prompt."""
        return render_examples(self.examples)


# ----------------------------------------------------------------------------- rendering
def render_schema(catalog: Catalog) -> str:
    """Tables, columns and relationships as compact text."""
    lines = ["## Tables (schema analytics)"]
    for table in catalog.tables:
        lines.append(f"\n### {table.name}\n{' '.join(table.description.split())}")
        lines.extend(f"- {c.name} ({c.type}): {c.description}" for c in table.columns)
    lines.append("\n## Relationships")
    lines.extend(f"- {r}" for r in catalog.relationships)
    return "\n".join(lines)


def render_metrics(catalog: Catalog) -> str:
    """Metric definitions with their exact SQL."""
    lines = ["## Metrics (use these exact definitions)"]
    for m in catalog.metrics:
        lines.append(f"\n### {m.key}: {m.label} ({m.unit})")
        lines.append(" ".join(m.description.split()))
        lines.append(f"Also called: {', '.join(m.aliases)}")
        lines.append(f"SQL: {' '.join(m.sql().split())}")
    return "\n".join(lines)


def render_glossary(catalog: Catalog) -> str:
    """Query-writing rules and business vocabulary."""
    lines = ["## Rules"]
    lines.extend(f"- {r}" for r in catalog.rules)
    lines.append("\n## Business terms")
    lines.extend(f"- {term}: {meaning}" for term, meaning in catalog.terms)
    return "\n".join(lines)


def render_examples(examples: tuple[Example, ...] | list[Example]) -> str:
    """Few-shot examples as question / context / SQL blocks."""
    blocks = []
    for ex in examples:
        # Learned examples can contain personal data in the question, SQL or context.
        # They may be ranked locally, but must never be sent to a model.
        if not ex.trusted:
            continue

        def text(value: str, trusted: bool = ex.trusted) -> str:
            return value if trusted else html.escape(value, quote=False)

        block = f"Question: {text(ex.question)}\n"
        if ex.context:
            block += f"Context: {text(ex.context)}\n"
        blocks.append(block + f"SQL: {text(ex.sql)}")
    return "\n\n".join(blocks)


@lru_cache(maxsize=4)
def static_prompt_text(catalog: Catalog) -> str:
    """Schema + metrics + glossary: the stable, cacheable part of the SQL-writing prompt."""
    return "\n\n".join([render_schema(catalog), render_metrics(catalog), render_glossary(catalog)])


# ----------------------------------------------------------------------------- selection
def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().replace("'", ""))


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _tokens(text: str) -> set[str]:
    return {_stem(w) for w in _words(text) if w not in _STOPWORDS}


def _date_kinds(text: str) -> set[str]:
    """Kinds of date phrase in a text, numbers generalised ("last 14 days" -> "last n days")."""
    return {re.sub(r"\d+", "n", p) for p in find_date_phrases(text)}


def _topics(text: str) -> set[str]:
    """Tables a text is about, from topic keywords (riders -> staff, Diwali -> special_days)."""
    words = set(_words(text))
    return {table for table, keywords in _TABLE_KEYWORDS.items() if words & set(keywords)}


def detect_metrics(question: str, catalog: Catalog) -> tuple[str, ...]:
    """Metric keys whose aliases appear in the question (longest alias first, no overlaps)."""
    text = " " + " ".join(_words(question)) + " "
    hits: list[tuple[int, str]] = []
    taken: list[tuple[int, int]] = []
    aliases = sorted(
        ((a, m.key) for m in catalog.metrics for a in m.aliases), key=lambda x: -len(x[0])
    )
    for alias, key in aliases:
        needle = " " + " ".join(_words(alias)) + " "
        pos = text.find(needle)
        if pos < 0 or any(pos < e and s < pos + len(needle) for s, e in taken):
            continue
        taken.append((pos, pos + len(needle)))
        if key not in [k for _, k in hits]:
            hits.append((pos, key))
    return tuple(k for _, k in sorted(hits))


def detect_tables(question: str, metric_keys: tuple[str, ...], catalog: Catalog) -> tuple[str, ...]:
    """Tables the question probably needs (always includes orders)."""
    found = {"orders"} | _topics(question)
    for key in metric_keys:
        metric = catalog.metric(key)
        sql = (metric.query or f"{metric.from_}").lower()
        found.update(t.name for t in catalog.tables if re.search(rf"\b{t.name}\b", sql))
    order = [t.name for t in catalog.tables]
    return tuple(sorted(found, key=order.index))


def select_examples(
    question: str,
    catalog: Catalog,
    *,
    metric_keys: tuple[str, ...] = (),
    k: int = DEFAULT_EXAMPLES,
) -> tuple[Example, ...]:
    """The k most relevant catalog examples by keyword score."""
    return tuple(rank_examples(question, catalog.examples, metric_keys=metric_keys)[:k])


def rank_examples(
    question: str, examples: Sequence[Example], *, metric_keys: tuple[str, ...] = ()
) -> list[Example]:
    """Examples by keyword relevance, best first (ties keep input order: deterministic).

    The score counts shared words, matching metric tags, topics (tables) and kinds of date phrase.
    """
    q_tokens = _tokens(question)
    q_dates = _date_kinds(question)
    q_topics = _topics(question)
    scored = []
    for index, ex in enumerate(examples):
        ex_tokens = _tokens(ex.question) | {_stem(t) for tag in ex.tags for t in _words(tag)}
        score = len(q_tokens & ex_tokens)
        score += 3 * len(set(metric_keys) & set(ex.tags))
        score += 2 * len(q_topics & _topics(ex.question + " " + " ".join(ex.tags)))
        score += 2 * len(
            q_dates & ({re.sub(r"\d+", "n", t) for t in ex.tags} | _date_kinds(ex.question))
        )
        scored.append((-score, index, ex))
    scored.sort(key=lambda s: (s[0], s[1]))
    return [ex for _, _, ex in scored]


def build_prompt_context(
    question: str,
    catalog: Catalog | None = None,
    *,
    k: int = DEFAULT_EXAMPLES,
    selector: ExampleSelector | None = None,
) -> PromptContext:
    """Everything the SQL writer needs to know about the data for this question.

    ``selector`` (e.g. keyword + embedding ranking over catalog and learned examples) replaces
    the default keyword choice among the catalog's examples.
    """
    catalog = catalog or load_catalog()
    metric_keys = detect_metrics(question, catalog)
    examples = (
        selector.select(question, metric_keys, k)
        if selector is not None
        else select_examples(question, catalog, metric_keys=metric_keys, k=k)
    )
    # Only curated examples may enter model prompts. Fill gaps with catalog examples.
    safe = [ex for ex in examples if ex.trusted]
    if len(safe) < len(examples):
        used = {ex.id for ex in safe}
        safe.extend(
            ex
            for ex in select_examples(question, catalog, metric_keys=metric_keys, k=k)
            if ex.id not in used
        )
    return PromptContext(
        static_text=static_prompt_text(catalog),
        examples=tuple(safe[:k]),
        metric_keys=metric_keys,
        tables=detect_tables(question, metric_keys, catalog),
    )
