"""Tests for the semantic catalog: YAML must agree with the allowlist, validator and database."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from data.reference import STORES
from pizzapulse.db import SafeExecutor, StoreScope, validate_sql
from pizzapulse.db.allowlist import ALLOWED_TABLES
from pizzapulse.db.masking import is_pii_column
from pizzapulse.semantic.catalog import CATALOG_DIR, CatalogError, load_catalog, load_catalog_from

CAT = load_catalog()
ALL_STORES = StoreScope.of(s.store_id for s in STORES)
PG_TYPES = {
    "integer": "integer",
    "bigint": "bigint",
    "smallint": "smallint",
    "text": "text",
    "date": "date",
    "boolean": "boolean",
    "numeric": "numeric",
    "timestamptz": "timestamp with time zone",
}


# ----------------------------------------------------------------------------- unit tests
def test_tables_match_allowlist() -> None:
    assert {t.name for t in CAT.tables} == ALLOWED_TABLES


def test_no_documented_column_is_pii_and_names_are_unique() -> None:
    for table in CAT.tables:
        names = [c.name for c in table.columns]
        assert len(names) == len(set(names)), table.name
        assert not [n for n in names if is_pii_column(n)], table.name


def test_relationships_reference_documented_columns() -> None:
    columns = {(t.name, c.name) for t in CAT.tables for c in t.columns}
    for rel in CAT.relationships:
        for table, column in re.findall(r"([a-z_]+)\.([a-z_]+)", rel):
            assert (table, column) in columns, rel


@pytest.mark.parametrize("metric", CAT.metrics, ids=lambda m: m.key)
def test_every_metric_passes_the_validator(metric) -> None:  # type: ignore[no-untyped-def]
    validate_sql(metric.sql("2026-10-01", "2026-11-01"), max_rows=500)


def test_metric_aliases_are_unambiguous() -> None:
    owner: dict[str, str] = {}
    for m in CAT.metrics:
        for alias in m.aliases:
            assert owner.setdefault(alias, m.key) == m.key, f"{alias!r} used by two metrics"


@pytest.mark.parametrize("example", CAT.examples, ids=lambda e: e.id)
def test_every_example_passes_the_validator(example) -> None:  # type: ignore[no-untyped-def]
    v = validate_sql(example.sql, max_rows=500)
    assert v.tables <= ALLOWED_TABLES
    assert "order_date_ist" in example.sql or "promo_code" in example.sql  # dates done right


def test_store_aliases_match_reference_stores() -> None:
    assert {(s.store_code, s.name) for s in CAT.stores} == {
        (s.store_code, s.store_name) for s in STORES
    }


def test_store_aliases_are_unambiguous() -> None:
    owner: dict[str, str] = {}
    for s in CAT.stores:
        for alias in s.aliases:
            assert owner.setdefault(alias, s.store_code) == s.store_code, alias


def test_static_lookups() -> None:
    assert CAT.table("orders").columns[0].name == "order_id"
    assert CAT.metric("revenue").unit == "INR"
    with pytest.raises(KeyError):
        CAT.metric("nope")


@pytest.mark.parametrize(
    ("filename", "old", "new"),
    [
        ("tables.yaml", "type: bigint", "type: biginteger"),
        ("metrics.yaml", "    select: SUM(o.items_subtotal)\n", ""),
        ("examples.yaml", "id: revenue_yesterday", "id: pizzas_store_last_week"),
        ("glossary.yaml", "rules:", "rulez:"),
        ("stores.yaml", "stores:", "storez:"),
        (
            "tables.yaml",
            "store_id: {type: integer, description: Primary key.}",
            "store_id: {type: integer, description: Primary key, oops: [}",
        ),
    ],
)
def test_malformed_catalog_is_rejected(tmp_path: Path, filename: str, old: str, new: str) -> None:
    broken = tmp_path / "defs"
    shutil.copytree(CATALOG_DIR, broken)
    path = broken / filename
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(CatalogError):
        load_catalog_from(broken)


# ----------------------------------------------------------------------- integration tests
@pytest.fixture(scope="module")
def executor() -> Iterator[SafeExecutor]:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=2, open=True) as pool:
        # These tests check correctness, not speed. Month-long example queries take ~0.6 s
        # warm but exceeded 10 s on a cold cache right after the heavy load tests.
        yield SafeExecutor(pool, max_rows=500, statement_timeout_ms=30000)


@pytest.mark.integration
def test_documented_columns_match_the_database(executor: SafeExecutor) -> None:
    sql = (
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'analytics' ORDER BY table_name, ordinal_position"
    )
    with executor._pool.connection() as conn:  # noqa: SLF001 - test-only introspection
        rows = conn.execute(sql).fetchall()
    actual = {(t, c, d) for t, c, d in rows if t in ALLOWED_TABLES}
    documented = {(t.name, c.name, PG_TYPES[c.type]) for t in CAT.tables for c in t.columns}
    assert documented == actual


@pytest.mark.integration
@pytest.mark.parametrize("example", CAT.examples, ids=lambda e: e.id)
def test_every_example_runs_and_returns_rows(executor: SafeExecutor, example) -> None:  # type: ignore[no-untyped-def]
    result = executor.run(validate_sql(example.sql, max_rows=500), ALL_STORES)
    assert result.rows, example.id
    assert any(v is not None for v in result.rows[0]), example.id


@pytest.mark.integration
@pytest.mark.parametrize("metric", CAT.metrics, ids=lambda m: m.key)
def test_every_metric_runs(executor: SafeExecutor, metric) -> None:  # type: ignore[no-untyped-def]
    sql = metric.sql("2026-10-01", "2026-11-01")
    if metric.query is None and "orders o" in metric.from_:  # restrict to October
        sql += (
            " AND "
            + "o.order_date_ist >= DATE '2026-10-01' AND o.order_date_ist < DATE '2026-11-01'"
        )
    result = executor.run(validate_sql(sql, max_rows=500), ALL_STORES)
    assert result.rows and result.rows[0][0] is not None, metric.key


@pytest.mark.integration
def test_store_catalog_matches_database(executor: SafeExecutor) -> None:
    result = executor.run(
        validate_sql("SELECT store_code, store_name FROM stores", max_rows=50), ALL_STORES
    )
    assert set(result.rows) == {(s.store_code, s.name) for s in CAT.stores}
