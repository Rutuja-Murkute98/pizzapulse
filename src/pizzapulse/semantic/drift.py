"""Check that the semantic layer (``tables.yaml``) and the allowlist match the real database.

    python -m pizzapulse.semantic.drift                  # report; exit code 1 if anything drifted
    python -m pizzapulse.semantic.drift --draft new.yaml # also write YAML stubs for what's missing

Connects as the **read-only role** (``DB_READONLY_*`` / ``POSTGRES_*``), so it sees exactly the
tables and columns that generated SQL can see. It never edits ``tables.yaml``: the draft is a
starting point for a person to describe the new columns in business terms (ADR-0008). Column
comments (``COMMENT ON COLUMN``) are used as draft descriptions when present.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from pizzapulse.db.allowlist import ALLOWED_SCHEMA, ALLOWED_TABLES
from pizzapulse.semantic.catalog import Catalog, load_catalog

logger = logging.getLogger(__name__)

# tables.yaml type names -> information_schema.columns.data_type
PG_TYPES: dict[str, str] = {
    "integer": "integer",
    "bigint": "bigint",
    "smallint": "smallint",
    "text": "text",
    "date": "date",
    "boolean": "boolean",
    "numeric": "numeric",
    "timestamptz": "timestamp with time zone",
}
_YAML_TYPES = {v: k for k, v in PG_TYPES.items()}

COLUMNS_SQL = """
SELECT c.table_name, c.column_name, c.data_type,
       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass,
                       c.ordinal_position)
FROM information_schema.columns c
WHERE c.table_schema = %s
ORDER BY c.table_name, c.ordinal_position
"""


@dataclass(frozen=True)
class DbColumn:
    """A column as the database reports it."""

    table: str
    name: str
    data_type: str
    comment: str | None = None


@dataclass
class DriftReport:
    """Differences between the database, ``tables.yaml`` and the allowlist."""

    undocumented_tables: list[str] = field(default_factory=list)
    stale_tables: list[str] = field(default_factory=list)
    undocumented_columns: list[tuple[str, str]] = field(default_factory=list)
    stale_columns: list[tuple[str, str]] = field(default_factory=list)
    type_mismatches: list[tuple[str, str, str, str]] = field(default_factory=list)
    not_allowlisted: list[str] = field(default_factory=list)
    allowlisted_but_missing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when everything matches."""
        return not any(vars(self).values())

    def lines(self) -> list[str]:
        """Human-readable findings, one per line."""
        out: list[str] = []
        out += [
            f"table in the database but not in tables.yaml: {t}" for t in self.undocumented_tables
        ]
        out += [f"table in tables.yaml but not in the database: {t}" for t in self.stale_tables]
        out += [f"column not in tables.yaml: {t}.{c}" for t, c in self.undocumented_columns]
        out += [
            f"column in tables.yaml but not in the database: {t}.{c}" for t, c in self.stale_columns
        ]
        out += [
            f"type differs for {t}.{c}: tables.yaml says {doc}, database has {db}"
            for t, c, doc, db in self.type_mismatches
        ]
        out += [f"table readable but not on the allowlist: {t}" for t in self.not_allowlisted]
        out += [f"allowlisted table the role can't read: {t}" for t in self.allowlisted_but_missing]
        return out


def compare(
    catalog: Catalog,
    columns: Iterable[DbColumn],
    allowed: frozenset[str] = ALLOWED_TABLES,
) -> DriftReport:
    """Compare documented tables/columns/types with the database's."""
    db: dict[str, dict[str, DbColumn]] = {}
    for col in columns:
        db.setdefault(col.table, {})[col.name] = col
    docs = {t.name: {c.name: c for c in t.columns} for t in catalog.tables}
    report = DriftReport()
    report.undocumented_tables = sorted(set(db) - set(docs))
    report.stale_tables = sorted(set(docs) - set(db))
    report.not_allowlisted = sorted(set(db) - allowed)
    report.allowlisted_but_missing = sorted(allowed - set(db))
    for table in sorted(set(db) & set(docs)):
        db_cols, doc_cols = db[table], docs[table]
        report.undocumented_columns += [(table, c) for c in db_cols if c not in doc_cols]
        report.stale_columns += [(table, c) for c in doc_cols if c not in db_cols]
        for name in db_cols.keys() & doc_cols.keys():
            documented = PG_TYPES.get(doc_cols[name].type, doc_cols[name].type)
            if documented != db_cols[name].data_type:
                report.type_mismatches.append(
                    (table, name, doc_cols[name].type, db_cols[name].data_type)
                )
    report.type_mismatches.sort()
    return report


def draft(report: DriftReport, columns: Iterable[DbColumn]) -> dict[str, Any]:
    """YAML stubs (``tables.yaml`` shape) for undocumented tables and columns."""
    by_table: dict[str, list[DbColumn]] = {}
    for col in columns:
        by_table.setdefault(col.table, []).append(col)
    wanted = {(t, c) for t, c in report.undocumented_columns}
    tables: dict[str, Any] = {}
    for table in sorted({*report.undocumented_tables, *(t for t, _ in wanted)}):
        cols = {
            c.name: {
                "type": _YAML_TYPES.get(c.data_type, c.data_type),
                "description": c.comment or "TODO: describe in business terms",
            }
            for c in by_table.get(table, [])
            if table in report.undocumented_tables or (table, c.name) in wanted
        }
        entry: dict[str, Any] = {"columns": cols}
        if table in report.undocumented_tables:
            entry = {"description": "TODO: what one row means, in business terms", **entry}
        tables[table] = entry
    return {"tables": tables}


def fetch_columns(conn: Any, schema: str = ALLOWED_SCHEMA) -> list[DbColumn]:
    """Columns (with comments) of every table in ``schema`` that the connection can see."""
    rows = conn.execute(COLUMNS_SQL, (schema,)).fetchall()
    return [DbColumn(str(t), str(c), str(d), cm) for t, c, d, cm in rows]


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: 0 = no drift, 1 = drift found."""
    import psycopg
    from dotenv import load_dotenv

    from pizzapulse.config import load_settings

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--draft", type=Path, help="write YAML stubs for undocumented items")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    load_dotenv()
    settings = load_settings()
    with psycopg.connect(settings.database.readonly_conninfo()) as conn:
        columns = fetch_columns(conn)
    report = compare(load_catalog(), columns)
    if report.ok:
        logger.info("tables.yaml and the allowlist match the database (%d columns)", len(columns))
        return 0
    for line in report.lines():
        logger.warning("%s", line)
    if args.draft:
        args.draft.write_text(
            "# Draft entries for tables.yaml - describe each one, then copy it in by hand.\n"
            + yaml.safe_dump(draft(report, columns), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        logger.info("wrote draft entries to %s", args.draft)
    return 1


if __name__ == "__main__":
    sys.exit(main())
