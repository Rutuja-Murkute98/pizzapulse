"""Tests for pizzapulse.db.executor.

Unit tests need nothing. Integration tests need TEST_READONLY_DATABASE_URL: a connection string
for the **read-only role** on a database with schema, roles and data loaded, e.g.
``postgresql://pizzapulse_readonly@localhost:55432/pizzapulse``. They only read.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from test_db_validator import ALLOWED_QUERIES  # tests/ is on sys.path (rootdir import mode)

from pizzapulse.db import (
    QueryExecutionError,
    QueryRejectedError,
    QueryTimeoutError,
    SafeExecutor,
    StoreScope,
    mask_result,
    validate_sql,
)
from pizzapulse.db.allowlist import ALLOWED_TABLES
from pizzapulse.db.masking import is_pii_column
from pizzapulse.db.validator import _SEAL, ValidatedQuery


def _unvalidated(sql: str) -> ValidatedQuery:
    """TEST ONLY: bypass the validator to prove the database layers hold on their own."""
    return ValidatedQuery(
        sql=sql, original_sql=sql, tables=frozenset(), limit=0, limit_applied=False, _seal=_SEAL
    )


# ----------------------------------------------------------------------------- unit tests
class TestStoreScope:
    def test_of_dedupes_and_sorts(self) -> None:
        assert StoreScope.of([3, 1, 3]).as_setting() == "1,3"

    @pytest.mark.parametrize("ids", [(), (0,), (-1,), ("1",), (True,), tuple(range(1, 60))])
    def test_invalid_scopes_rejected(self, ids: tuple) -> None:  # type: ignore[type-arg]
        with pytest.raises(ValueError):
            StoreScope(ids)


def test_executor_refuses_raw_sql() -> None:
    executor = SafeExecutor(pool=None, max_rows=10, statement_timeout_ms=1000)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        executor.run("SELECT 1", StoreScope.of([1]))  # type: ignore[arg-type]


def test_executor_requires_positive_limits() -> None:
    with pytest.raises(ValueError):
        SafeExecutor(pool=None, max_rows=0, statement_timeout_ms=1000)  # type: ignore[arg-type]


# ----------------------------------------------------------------------- integration tests
@pytest.fixture(scope="module")
def pool() -> Iterator[object]:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=1, open=True) as p:
        yield p


@pytest.fixture
def executor(pool: object) -> SafeExecutor:
    return SafeExecutor(pool, max_rows=500, statement_timeout_ms=5000)  # type: ignore[arg-type]


def _run(executor: SafeExecutor, sql: str, stores: list[int]):  # type: ignore[no-untyped-def]
    return executor.run(validate_sql(sql, max_rows=500), StoreScope.of(stores))


@pytest.mark.integration
def test_rows_are_scoped_to_the_managers_stores(executor: SafeExecutor) -> None:
    result = _run(executor, "SELECT store_id, count(*) FROM orders GROUP BY 1", [1])
    assert result.columns == ("store_id", "count")
    assert [r[0] for r in result.rows] == [1]
    result = _run(executor, "SELECT DISTINCT store_id FROM orders ORDER BY 1", [2, 5])
    assert [r[0] for r in result.rows] == [2, 5]


@pytest.mark.integration
def test_asking_for_another_store_returns_nothing(executor: SafeExecutor) -> None:
    result = _run(executor, "SELECT count(*) FROM orders WHERE store_id = 2", [1])
    assert result.rows == [(0,)]
    result = _run(executor, "SELECT count(*) FROM stores", [1])
    assert result.rows == [(1,)]


@pytest.mark.integration
def test_scope_does_not_leak_between_pooled_queries(executor: SafeExecutor, pool) -> None:  # type: ignore[no-untyped-def]
    _run(executor, "SELECT 1", [1, 2, 3])
    assert _run(executor, "SELECT store_id FROM stores", [4]).rows == [(4,)]
    with pool.connection() as conn:  # same single pooled connection, outside the executor
        value = conn.execute("SELECT current_setting('app.store_ids', true)").fetchone()[0]
        assert value in (None, "")
        assert conn.execute("SELECT count(*) FROM analytics.orders").fetchone()[0] == 0


@pytest.mark.integration
@pytest.mark.parametrize("sql", ALLOWED_QUERIES)
def test_validated_corpus_runs_on_postgres(executor: SafeExecutor, sql: str) -> None:
    result = _run(executor, sql, [1, 2])
    assert result.row_count <= 500


@pytest.mark.integration
def test_executor_caps_rows_even_without_a_limit(pool) -> None:  # type: ignore[no-untyped-def]
    small = SafeExecutor(pool, max_rows=5, statement_timeout_ms=5000)
    result = small.run(_unvalidated("SELECT order_id FROM orders"), StoreScope.of([1]))
    assert result.row_count == 5 and result.truncated


@pytest.mark.integration
def test_statement_timeout(pool) -> None:  # type: ignore[no-untyped-def]
    fast = SafeExecutor(pool, max_rows=5, statement_timeout_ms=100)
    with pytest.raises(QueryTimeoutError):
        _run(fast, "SELECT count(*) FROM order_items a CROSS JOIN order_items b", [1, 2, 3])
    # the pooled connection is healthy afterwards
    assert _run(fast, "SELECT 1", [1]).rows == [(1,)]


@pytest.mark.integration
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pii.customer_contacts",
        "SELECT * FROM app.managers",
        "SELECT nextval(pg_get_serial_sequence('analytics.orders', 'order_id'))",
    ],
)
def test_database_rejects_what_the_validator_would(executor: SafeExecutor, sql: str) -> None:
    with pytest.raises(QueryRejectedError):
        executor.run(_unvalidated(sql), StoreScope.of([1]))


@pytest.mark.integration
def test_writes_fail_even_without_the_validator(executor: SafeExecutor) -> None:
    with pytest.raises(QueryExecutionError):
        executor.run(_unvalidated("DELETE FROM orders"), StoreScope.of([1]))


@pytest.mark.integration
def test_errors_are_sanitised(executor: SafeExecutor) -> None:
    with pytest.raises(QueryExecutionError) as info:
        _run(executor, "SELECT no_such_column FROM orders", [1])
    assert "no_such_column" in info.value.safe_message
    assert info.value.sqlstate == "42703"
    assert len(info.value.safe_message) <= 300


@pytest.mark.integration
def test_allowlist_matches_readonly_grants(pool) -> None:  # type: ignore[no-untyped-def]
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.table_privileges "
            "WHERE grantee = current_user AND privilege_type = 'SELECT'"
        ).fetchall()
    assert {s for s, _ in rows} == {"analytics"}
    assert {t for _, t in rows} == ALLOWED_TABLES


@pytest.mark.integration
def test_no_allowed_column_looks_like_pii(pool) -> None:  # type: ignore[no-untyped-def]
    with pool.connection() as conn:
        columns = conn.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'analytics'"
        ).fetchall()
    assert columns
    assert [c for c in columns if is_pii_column(c[1])] == []


@pytest.mark.integration
def test_select_star_results_pass_through_masking_unchanged(executor: SafeExecutor) -> None:
    result = _run(executor, "SELECT * FROM customers LIMIT 20", [1])
    masked = mask_result(result.columns, result.rows)
    assert masked.dropped_columns == () and masked.redacted_cells == 0
