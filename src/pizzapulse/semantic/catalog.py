"""Load and validate the semantic-layer YAML files (ADR-0008).

The catalog is read once and cached. ``load_catalog()`` fails loudly if a file is malformed, so
a broken edit is caught at start-up (and by the test suite) rather than mid-conversation.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CATALOG_DIR = Path(__file__).resolve().parent / "definitions"
COLUMN_TYPES = frozenset(
    {"integer", "bigint", "smallint", "text", "date", "boolean", "numeric", "timestamptz"}
)


class CatalogError(ValueError):
    """A semantic-layer file is missing or malformed."""


@dataclass(frozen=True)
class ColumnDoc:
    """One column as described to the LLM."""

    name: str
    type: str
    description: str


@dataclass(frozen=True)
class TableDoc:
    """One table as described to the LLM."""

    name: str
    description: str
    columns: tuple[ColumnDoc, ...]


@dataclass(frozen=True)
class Metric:
    """A canonical metric: an aggregate (select/from/where) or a full query template."""

    key: str
    label: str
    aliases: tuple[str, ...]
    description: str
    unit: str
    select: str | None = None
    from_: str | None = None
    where: str | None = None
    query: str | None = None

    def sql(self, start: str = "{start}", end: str = "{end}") -> str:
        """The metric as a complete SELECT (placeholders filled for query-style metrics)."""
        if self.query is not None:
            return " ".join(self.query.replace("{start}", start).replace("{end}", end).split())
        return f"SELECT {self.select} AS {self.key} FROM {self.from_} WHERE {self.where}"


@dataclass(frozen=True)
class StoreAliases:
    """How managers refer to one store."""

    store_code: str
    name: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Example:
    """A few-shot question -> SQL example."""

    id: str
    question: str
    sql: str
    tags: tuple[str, ...]
    context: str = ""
    # False for examples learned from users' questions: their text is escaped in prompts.
    trusted: bool = True


@dataclass(frozen=True)
class Catalog:
    """Everything in ``definitions/``."""

    tables: tuple[TableDoc, ...]
    relationships: tuple[str, ...]
    metrics: tuple[Metric, ...]
    rules: tuple[str, ...]
    terms: tuple[tuple[str, str], ...]
    stores: tuple[StoreAliases, ...]
    examples: tuple[Example, ...]

    def table(self, name: str) -> TableDoc:
        """Look up a table by name."""
        for t in self.tables:
            if t.name == name:
                return t
        raise KeyError(name)

    def metric(self, key: str) -> Metric:
        """Look up a metric by key."""
        for m in self.metrics:
            if m.key == key:
                return m
        raise KeyError(key)


def _read(directory: Path, name: str) -> dict[str, Any]:
    path = directory / name
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CatalogError(f"{name}: {exc}") from exc
    if not isinstance(data, dict):
        raise CatalogError(f"{name}: expected a mapping at the top level")
    return data


def _require(mapping: dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping or mapping[key] in (None, ""):
        raise CatalogError(f"{where}: missing '{key}'")
    return mapping[key]


def _tables(data: dict[str, Any]) -> tuple[TableDoc, ...]:
    tables = []
    for name, spec in _require(data, "tables", "tables.yaml").items():
        cols = []
        for col, cspec in _require(spec, "columns", f"tables.{name}").items():
            ctype = _require(cspec, "type", f"tables.{name}.{col}")
            if ctype not in COLUMN_TYPES:
                raise CatalogError(f"tables.{name}.{col}: unknown type {ctype!r}")
            cols.append(
                ColumnDoc(col, ctype, str(_require(cspec, "description", f"tables.{name}.{col}")))
            )
        tables.append(
            TableDoc(name, str(_require(spec, "description", f"tables.{name}")), tuple(cols))
        )
    return tuple(tables)


def _metrics(data: dict[str, Any]) -> tuple[Metric, ...]:
    metrics = []
    for key, spec in _require(data, "metrics", "metrics.yaml").items():
        where = f"metrics.{key}"
        has_query = "query" in spec
        has_parts = all(k in spec for k in ("select", "from", "where"))
        if has_query == has_parts:
            raise CatalogError(f"{where}: needs either 'query' or 'select'+'from'+'where'")
        metrics.append(
            Metric(
                key=key,
                label=str(_require(spec, "label", where)),
                aliases=tuple(str(a).lower() for a in _require(spec, "aliases", where)),
                description=str(_require(spec, "description", where)),
                unit=str(_require(spec, "unit", where)),
                select=spec.get("select"),
                from_=spec.get("from"),
                where=str(spec["where"]) if "where" in spec else None,
                query=spec.get("query"),
            )
        )
    return tuple(metrics)


def _stores(data: dict[str, Any]) -> tuple[StoreAliases, ...]:
    out = []
    for code, spec in _require(data, "stores", "stores.yaml").items():
        name = str(_require(spec, "name", f"stores.{code}"))
        aliases = tuple(
            dict.fromkeys([name.lower(), *(str(a).lower() for a in spec.get("aliases", []))])
        )
        out.append(StoreAliases(code, name, aliases))
    return tuple(out)


def _examples(data: dict[str, Any]) -> tuple[Example, ...]:
    out = []
    seen: set[str] = set()
    for spec in _require(data, "examples", "examples.yaml"):
        ex_id = str(_require(spec, "id", "examples"))
        if ex_id in seen:
            raise CatalogError(f"examples: duplicate id {ex_id!r}")
        seen.add(ex_id)
        out.append(
            Example(
                id=ex_id,
                question=str(_require(spec, "question", f"examples.{ex_id}")),
                sql=" ".join(str(_require(spec, "sql", f"examples.{ex_id}")).split()),
                tags=tuple(str(t).lower() for t in spec.get("tags", [])),
                context=" ".join(str(spec.get("context", "")).split()),
            )
        )
    return tuple(out)


def load_catalog_from(directory: Path) -> Catalog:
    """Load and validate every catalog file in ``directory`` (uncached)."""
    tables_data = _read(directory, "tables.yaml")
    glossary = _read(directory, "glossary.yaml")
    terms = _require(glossary, "terms", "glossary.yaml")
    return Catalog(
        tables=_tables(tables_data),
        relationships=tuple(str(r) for r in tables_data.get("relationships", [])),
        metrics=_metrics(_read(directory, "metrics.yaml")),
        rules=tuple(str(r) for r in _require(glossary, "rules", "glossary.yaml")),
        terms=tuple((str(k), " ".join(str(v).split())) for k, v in terms.items()),
        stores=_stores(_read(directory, "stores.yaml")),
        examples=_examples(_read(directory, "examples.yaml")),
    )


@lru_cache(maxsize=1)
def load_catalog() -> Catalog:
    """The packaged catalog, loaded once."""
    return load_catalog_from(CATALOG_DIR)
