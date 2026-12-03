"""Tests for the schema drift check (pizzapulse.semantic.drift)."""

from __future__ import annotations

import os

import pytest
import yaml

from pizzapulse.db.allowlist import ALLOWED_TABLES
from pizzapulse.semantic import load_catalog
from pizzapulse.semantic.drift import PG_TYPES, DbColumn, compare, draft, fetch_columns

CAT = load_catalog()


def _documented() -> list[DbColumn]:
    return [DbColumn(t.name, c.name, PG_TYPES[c.type]) for t in CAT.tables for c in t.columns]


def test_documented_schema_has_no_drift() -> None:
    report = compare(CAT, _documented())
    assert report.ok and report.lines() == []


def test_new_table_and_column_are_reported_and_drafted() -> None:
    cols = [
        *_documented(),
        DbColumn("orders", "loyalty_points", "integer", "Points earned on this order."),
        DbColumn("refunds", "refund_id", "bigint"),
        DbColumn("refunds", "amount", "numeric", "Refunded amount in INR."),
    ]
    report = compare(CAT, cols)
    assert report.undocumented_tables == ["refunds"]
    assert report.undocumented_columns == [("orders", "loyalty_points")]
    assert report.not_allowlisted == ["refunds"]
    assert any("orders.loyalty_points" in line for line in report.lines())

    doc = draft(report, cols)["tables"]
    assert doc["orders"] == {
        "columns": {
            "loyalty_points": {"type": "integer", "description": "Points earned on this order."}
        }
    }
    assert doc["refunds"]["description"].startswith("TODO")
    assert doc["refunds"]["columns"]["refund_id"]["description"].startswith("TODO")
    assert doc["refunds"]["columns"]["amount"]["type"] == "numeric"
    yaml.safe_load(yaml.safe_dump({"tables": doc}))  # valid YAML


def test_removed_column_type_change_and_missing_table() -> None:
    cols = [c for c in _documented() if (c.table, c.name) != ("orders", "tax_amount")]
    cols = [
        (
            DbColumn(c.table, c.name, "text")
            if (c.table, c.name) == ("stores", "seating_capacity")
            else c
        )
        for c in cols
        if c.table != "special_days"
    ]
    report = compare(CAT, cols)
    assert report.stale_columns == [("orders", "tax_amount")]
    assert report.type_mismatches == [("stores", "seating_capacity", "integer", "text")]
    assert report.stale_tables == ["special_days"]
    assert report.allowlisted_but_missing == ["special_days"]
    assert not report.ok


# ------------------------------------------------------------------------- PostgreSQL
@pytest.mark.integration
def test_real_database_has_no_drift() -> None:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    import psycopg

    with psycopg.connect(url) as conn:
        columns = fetch_columns(conn)
    assert {c.table for c in columns} == ALLOWED_TABLES
    report = compare(CAT, columns)
    assert report.ok, report.lines()
    commented = [c for c in columns if c.comment]
    assert commented, "column comments should be readable for draft descriptions"
