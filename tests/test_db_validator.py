"""Tests for pizzapulse.db.validator: what generated SQL may and may not do."""

from __future__ import annotations

import pytest

from pizzapulse.db.validator import SQLValidationError, ValidatedQuery, validate_sql

MAX = 500

# Realistic analytics queries the LLM is expected to write. All must pass.
ALLOWED_QUERIES = [
    "SELECT count(*) FROM orders",
    "SELECT * FROM analytics.stores",
    "SELECT store_id, sum(total_amount) AS revenue FROM orders WHERE status = 'completed' "
    "GROUP BY store_id ORDER BY revenue DESC",
    "SELECT date_trunc('week', ordered_at AT TIME ZONE 'Asia/Kolkata') AS wk, count(*) "
    "FROM orders GROUP BY 1 ORDER BY 1",
    "SELECT to_char(order_date_ist, 'YYYY-MM') AS month, round(avg(total_amount), 2) "
    "FROM orders GROUP BY 1",
    "WITH daily AS (SELECT order_date_ist AS d, count(*) AS n FROM orders GROUP BY 1) "
    "SELECT d, n, lag(n) OVER (ORDER BY d) AS prev FROM daily",
    "SELECT m.product_name, sum(oi.quantity) FROM order_items oi "
    "JOIN menu_items m USING (menu_item_id) JOIN orders o USING (order_id, store_id) "
    "WHERE m.category = 'pizza' AND o.order_date_ist BETWEEN '2026-11-09' AND '2026-11-15' "
    "GROUP BY 1 ORDER BY 2 DESC LIMIT 5",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY total_amount) FROM orders",
    "SELECT count(*) FILTER (WHERE status = 'cancelled') * 100.0 / count(*) FROM orders",
    "SELECT extract(hour FROM ordered_at AT TIME ZONE 'Asia/Kolkata') AS h, count(*) "
    "FROM orders GROUP BY 1",
    "SELECT g.d::date AS day, coalesce(count(o.order_id), 0) FROM generate_series("
    "'2026-11-01'::date, '2026-11-07'::date, interval '1 day') AS g(d) LEFT JOIN orders o "
    "ON o.order_date_ist = g.d::date GROUP BY 1 ORDER BY 1",
    "SELECT string_agg(store_name, ', ' ORDER BY store_name) FROM stores",
    "SELECT * FROM stores WHERE store_name ILIKE '%hills%'",
    "SELECT avg(extract(epoch FROM d.delivered_at - o.ordered_at) / 60) FROM deliveries d "
    "JOIN orders o USING (order_id) WHERE d.delivery_status = 'delivered'",
    "SELECT 'app' AS ch, count(*) FROM orders WHERE channel = 'app' "
    "UNION ALL SELECT 'web', count(*) FROM orders WHERE channel = 'website'",
    "SELECT count(DISTINCT customer_id) FROM orders WHERE customer_id IS NOT NULL",
    "SELECT name, day FROM special_days WHERE day >= current_date - interval '30 days'",
    "SELECT * FROM orders o "
    "WHERE EXISTS (SELECT 1 FROM deliveries d WHERE d.order_id = o.order_id)",
    "SELECT rank() OVER (ORDER BY count(*) DESC), store_id FROM orders GROUP BY store_id",
    "SELECT CASE WHEN total_amount > 1000 THEN 'big' ELSE 'small' END, count(*) FROM orders "
    "GROUP BY 1",
    "SELECT nullif(count(*), 0), greatest(1, 2), coalesce(max(customer_rating), 0) FROM deliveries",
    "(SELECT count(*) FROM orders)",
    "SELECT count(*) FROM orders;",
    "SELECT current_date, now()",
]

# (sql, expected error code)
REJECTED_QUERIES = [
    # writes and DDL
    ("INSERT INTO orders (order_id) VALUES (1)", "not_a_query"),
    ("UPDATE stores SET store_name = 'x'", "not_a_query"),
    ("DELETE FROM orders", "not_a_query"),
    ("DROP TABLE orders", "not_a_query"),
    ("TRUNCATE orders", "not_a_query"),
    ("ALTER TABLE orders ADD COLUMN x int", "not_a_query"),
    ("CREATE TABLE x AS SELECT * FROM orders", "not_a_query"),
    ("GRANT SELECT ON pii.customer_contacts TO PUBLIC", "not_a_query"),
    ("COPY orders TO '/tmp/orders.csv'", "not_a_query"),
    ("SET search_path = pii", "not_a_query"),
    ("SET LOCAL app.store_ids = '1,2,3'", "not_a_query"),
    ("RESET ROLE", "not_a_query"),
    ("EXPLAIN ANALYZE DELETE FROM orders", "not_a_query"),
    ("VACUUM orders", "not_a_query"),
    ("CALL do_something()", "not_a_query"),
    ("VALUES (1)", "not_a_query"),
    # multiple statements and hidden writes
    ("SELECT 1; DROP TABLE orders", "multiple_statements"),
    ("SELECT 1; SELECT 2", "multiple_statements"),
    ("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d", "forbidden_statement"),
    ("WITH u AS (UPDATE stores SET store_name = 'x' RETURNING *) SELECT 1", "forbidden_statement"),
    ("SELECT * INTO new_table FROM orders", "forbidden_statement"),
    ("SELECT * FROM orders FOR UPDATE", "forbidden_statement"),
    ("SELECT * FROM orders FOR SHARE", "forbidden_statement"),
    # store-scope tampering and dangerous functions
    ("SELECT set_config('app.store_ids', '1,2,3,4,5,6,7,8,9,10', true)", "forbidden_function"),
    (
        "SELECT count(*) FROM orders WHERE set_config('app.store_ids', '2', true) IS NOT NULL",
        "forbidden_function",
    ),
    ("SELECT pg_catalog.set_config('app.store_ids', '2', true)", "forbidden_function"),
    ("SELECT current_setting('app.store_ids')", "forbidden_function"),
    ("SELECT pg_sleep(60)", "forbidden_function"),
    ("SELECT pg_read_file('/etc/passwd')", "forbidden_function"),
    ("SELECT lo_import('/etc/passwd')", "forbidden_function"),
    (
        "SELECT query_to_xml('select * from pii.customer_contacts', true, true, '')",
        "forbidden_function",
    ),
    ("SELECT * FROM dblink('host=evil', 'select 1') AS t(x int)", "forbidden_function"),
    ("SELECT nextval('analytics.orders_order_id_seq')", "forbidden_function"),
    ("SELECT analytics.allowed_store_ids()", "forbidden_function"),
    ("SELECT pg_terminate_backend(1)", "forbidden_function"),
    ("SELECT md5(store_name) FROM stores", "forbidden_function"),
    # forbidden tables and schemas
    ("SELECT * FROM pii.customer_contacts", "forbidden_table"),
    (
        "SELECT o.* FROM orders o JOIN pii.customer_contacts c USING (customer_id)",
        "forbidden_table",
    ),
    (
        "SELECT * FROM orders WHERE customer_id IN (SELECT customer_id FROM pii.customer_contacts)",
        "forbidden_table",
    ),
    ("SELECT * FROM app.managers", "forbidden_table"),
    ("SELECT * FROM customer_contacts", "forbidden_table"),
    ("SELECT * FROM pg_roles", "forbidden_table"),
    ("SELECT * FROM pg_catalog.pg_stat_activity", "forbidden_table"),
    ("SELECT * FROM pg_stat_activity", "forbidden_table"),
    ("SELECT * FROM information_schema.tables", "forbidden_table"),
    ("SELECT * FROM otherdb.analytics.orders", "forbidden_table"),
    ('SELECT * FROM "Orders"', "forbidden_table"),
    ("SELECT pii.customer_contacts.phone FROM orders", "forbidden_table"),
    # CTE scoping tricks: a CTE body can't see its own name, so this reads the real pg_roles
    ("WITH pg_roles AS (SELECT * FROM pg_roles) SELECT * FROM pg_roles", "forbidden_table"),
    (
        "SELECT * FROM (WITH pg_user AS (SELECT 1) SELECT * FROM pg_user) a, pg_user",
        "forbidden_table",
    ),
    # syntax we refuse
    ("SELECT * FROM orders WHERE store_id = $1", "parameters"),
    ("SELECT * FROM orders WHERE store_id = %s", "parameters"),
    ("SELECT * FROM orders FETCH FIRST 5 ROWS ONLY", "fetch"),
    ('SELECT * FROM U&"\\0070ii".customer_contacts', "parse_error"),
    ("SELEC * FROM orders", "parse_error"),
    ("", "empty"),
    ("   ", "empty"),
    ("SELECT 1\x00", "bad_characters"),
]


@pytest.mark.parametrize("sql", ALLOWED_QUERIES)
def test_allowed_queries_pass(sql: str) -> None:
    v = validate_sql(sql, max_rows=MAX)
    assert v.sql.upper().startswith(("SELECT", "WITH", "("))
    assert "LIMIT" in v.sql.upper()


@pytest.mark.parametrize(("sql", "code"), REJECTED_QUERIES)
def test_rejected_queries(sql: str, code: str) -> None:
    with pytest.raises(SQLValidationError) as info:
        validate_sql(sql, max_rows=MAX)
    assert info.value.code == code
    assert info.value.reason  # always a human-readable reason for the repair loop


def test_tables_are_reported() -> None:
    v = validate_sql(
        "WITH x AS (SELECT * FROM orders) SELECT * FROM x JOIN analytics.stores USING (store_id)",
        max_rows=MAX,
    )
    assert v.tables == frozenset({"orders", "stores"})


class TestLimit:
    def test_added_when_missing(self) -> None:
        v = validate_sql("SELECT * FROM orders", max_rows=50)
        assert v.limit == 50 and v.limit_applied
        assert v.sql.endswith("LIMIT 50")

    def test_kept_when_smaller(self) -> None:
        v = validate_sql("SELECT * FROM orders LIMIT 5 OFFSET 10", max_rows=50)
        assert v.limit == 5 and not v.limit_applied
        assert "LIMIT 5" in v.sql and "OFFSET 10" in v.sql

    def test_lowered_when_larger(self) -> None:
        v = validate_sql("SELECT * FROM orders LIMIT 100000", max_rows=50)
        assert v.limit == 50 and v.limit_applied and "100000" not in v.sql

    @pytest.mark.parametrize("clause", ["LIMIT ALL", "LIMIT 10 + 5", "LIMIT NULL"])
    def test_non_literal_limit_replaced(self, clause: str) -> None:
        v = validate_sql(f"SELECT * FROM orders {clause}", max_rows=50)
        assert v.sql.endswith("LIMIT 50")

    def test_applies_to_outer_union(self) -> None:
        v = validate_sql("SELECT 1 AS x UNION SELECT 2", max_rows=50)
        assert v.sql.endswith("LIMIT 50")

    def test_inner_limits_untouched(self) -> None:
        v = validate_sql("SELECT * FROM (SELECT * FROM orders LIMIT 100000) t LIMIT 3", max_rows=50)
        assert "LIMIT 100000" in v.sql and v.sql.endswith("LIMIT 3")


def test_regenerated_sql_drops_comments_and_hidden_text() -> None:
    v = validate_sql("SELECT 1 /* ; DROP TABLE orders */ -- trailing", max_rows=MAX)
    assert "DROP" not in v.sql and "--" not in v.sql


def test_dollar_quoted_text_stays_a_string() -> None:
    v = validate_sql("SELECT $$; DROP TABLE orders; $$ AS s", max_rows=MAX)
    assert v.sql.startswith("SELECT '; DROP TABLE orders; ' AS s")


def test_too_long_rejected() -> None:
    with pytest.raises(SQLValidationError) as info:
        validate_sql("SELECT " + "1 + " * 50 + "1", max_rows=MAX, max_length=100)
    assert info.value.code == "too_long"


def test_validated_query_cannot_be_forged() -> None:
    with pytest.raises(TypeError):
        ValidatedQuery(
            sql="DELETE FROM orders",
            original_sql="",
            tables=frozenset(),
            limit=1,
            limit_applied=False,
        )


def test_max_rows_must_be_positive() -> None:
    with pytest.raises(ValueError):
        validate_sql("SELECT 1", max_rows=0)
