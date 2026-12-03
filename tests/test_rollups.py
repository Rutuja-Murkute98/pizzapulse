"""Summary tables: refresh range, agent context, and (with PostgreSQL) equality with raw data."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from agent_fakes import FakeExecutor, make_agent, rows_handler
from test_agent_graph import ask, happy_llm

from data.refresh_rollups import refresh_range
from pizzapulse.agent.context import summary_line
from pizzapulse.config import load_settings
from pizzapulse.db import QueryExecutionError, SafeExecutor, StoreScope, validate_sql


# ------------------------------------------------------------------------------- units
def test_refresh_range_covers_complete_days_only() -> None:
    today = date(2026, 11, 16)
    assert refresh_range(None, today) == (None, today)
    assert refresh_range(3, today) == (date(2026, 11, 13), today)
    with pytest.raises(ValueError):
        refresh_range(0, today)


def test_summary_line_states_the_exclusive_end() -> None:
    line = summary_line(date(2026, 11, 14))
    assert "cover dates before 2026-11-15" in line and "daily_store_sales" in line
    assert "not available" in summary_line(None)


def test_generate_prompt_mentions_summary_coverage() -> None:
    llm = happy_llm()
    ask(make_agent(llm, FakeExecutor(rows_handler(("n",), [(1,)]))))
    assert "Summary tables (daily_store_sales" in llm.request("generate_sql").user
    assert "cover dates before 2026-11-15" in llm.request("generate_sql").user


def test_missing_summary_tables_degrade_gracefully() -> None:
    class NoSummary(FakeExecutor):
        def run(self, query, scope):  # type: ignore[no-untyped-def]
            if "AS summary_through" in query.sql:
                raise QueryExecutionError('relation "daily_store_sales" does not exist')
            return super().run(query, scope)

    llm = happy_llm()
    r = ask(make_agent(llm, NoSummary(rows_handler(("n",), [(1,)]))))
    assert r.status == "answered"
    assert (
        "Summary tables (daily_store_sales, hourly_store_orders, daily_item_sales): not available"
        in (llm.request("generate_sql").user)
    )


def test_result_cache_setting() -> None:
    env = {"POSTGRES_DB": "pp", "DB_READONLY_USER": "ro", "DB_APP_USER": "app"}
    assert load_settings(env).safety.result_cache_ttl_s == 60
    assert load_settings({**env, "RESULT_CACHE_TTL_S": "0"}).safety.result_cache_ttl_s == 0


# ------------------------------------------------------------------------- PostgreSQL
ALL_STORES = StoreScope.of(range(1, 11))


@pytest.fixture
def executor() -> Iterator[SafeExecutor]:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=2) as pool:
        yield SafeExecutor(pool, max_rows=5000, statement_timeout_ms=30000)


def _rows(executor: SafeExecutor, sql: str, scope: StoreScope = ALL_STORES) -> list[tuple]:  # type: ignore[type-arg]
    return executor.run(validate_sql(sql, max_rows=5000), scope).rows


@pytest.mark.integration
def test_daily_store_sales_equal_the_orders_table(executor) -> None:  # type: ignore[no-untyped-def]
    summary = _rows(
        executor,
        "SELECT store_id, DATE_TRUNC('month', order_date_ist)::date, SUM(completed_orders), "
        "SUM(cancelled_orders), SUM(revenue), SUM(gross_sales), SUM(discounts), "
        "SUM(amount_collected), SUM(delivery_orders + takeaway_orders + dine_in_orders) "
        "FROM daily_store_sales GROUP BY 1, 2 ORDER BY 1, 2",
    )
    raw = _rows(
        executor,
        "SELECT store_id, DATE_TRUNC('month', order_date_ist)::date, "
        "COUNT(*) FILTER (WHERE status = 'completed'), "
        "COUNT(*) FILTER (WHERE status = 'cancelled'), "
        "SUM(items_subtotal - discount_amount) FILTER (WHERE status = 'completed'), "
        "SUM(items_subtotal) FILTER (WHERE status = 'completed'), "
        "SUM(discount_amount) FILTER (WHERE status = 'completed'), "
        "SUM(total_amount) FILTER (WHERE status = 'completed'), "
        "COUNT(*) FILTER (WHERE status = 'completed') "
        "FROM orders GROUP BY 1, 2 ORDER BY 1, 2",
    )
    assert summary and summary == raw


@pytest.mark.integration
def test_hourly_and_item_summaries_equal_raw_data(executor) -> None:  # type: ignore[no-untyped-def]
    hourly = _rows(
        executor,
        "SELECT order_hour_ist, SUM(completed_orders), SUM(revenue) FROM hourly_store_orders "
        "GROUP BY 1 ORDER BY 1",
    )
    raw_hourly = _rows(
        executor,
        "SELECT order_hour_ist, COUNT(*), SUM(items_subtotal - discount_amount) FROM orders "
        "WHERE status = 'completed' GROUP BY 1 ORDER BY 1",
    )
    assert hourly and hourly == raw_hourly
    items = _rows(
        executor,
        "SELECT menu_item_id, SUM(quantity), SUM(item_revenue) FROM daily_item_sales "
        "GROUP BY 1 ORDER BY 1",
    )
    raw_items = _rows(
        executor,
        "SELECT oi.menu_item_id, SUM(oi.quantity), SUM(oi.line_total) FROM order_items oi "
        "JOIN orders o ON o.order_id = oi.order_id AND o.store_id = oi.store_id "
        "WHERE o.status = 'completed' GROUP BY 1 ORDER BY 1",
    )
    assert items and items == raw_items


@pytest.mark.integration
def test_summary_tables_respect_store_scope(executor) -> None:  # type: ignore[no-untyped-def]
    one = StoreScope.of([1])
    for table in ("daily_store_sales", "hourly_store_orders", "daily_item_sales"):
        stores = {r[0] for r in _rows(executor, f"SELECT DISTINCT store_id FROM {table}", one)}
        assert stores == {1}, table
    total = _rows(executor, "SELECT SUM(revenue) FROM daily_store_sales", one)[0][0]
    assert isinstance(total, Decimal) and total > 0
