-- =============================================================================
-- Migration 004: summary tables (daily_store_sales, hourly_store_orders, daily_item_sales)
-- with row-level security, and analytics.refresh_rollups().
-- Run as the admin/owner role, then re-run db/roles.sql (it grants SELECT on every analytics
-- table to the read-only role), then fill the tables:
--
--   psql -v ON_ERROR_STOP=1 -d pizzapulse -f db/migrations/004_rollups.sql
--   python -m data.refresh_rollups
-- Idempotent: safe to run twice.
-- =============================================================================

BEGIN;

-- =============================================================================
-- analytics: summary (rollup) tables - Tier 2 phase 3
-- Pre-aggregated per store and IST day, so common questions read a few thousand rows instead
-- of scanning every order. Same row-level security as the fact tables. Filled only by
-- analytics.refresh_rollups() (run by the owner after data loads / nightly); the read-only role
-- can SELECT them like any other analytics table.
-- =============================================================================

CREATE TABLE IF NOT EXISTS analytics.daily_store_sales (
    store_id          integer NOT NULL REFERENCES analytics.stores (store_id),
    order_date_ist    date    NOT NULL,
    completed_orders  integer NOT NULL,
    cancelled_orders  integer NOT NULL,
    gross_sales       numeric(14, 2) NOT NULL,
    discounts         numeric(14, 2) NOT NULL,
    revenue           numeric(14, 2) NOT NULL,
    amount_collected  numeric(14, 2) NOT NULL,
    delivery_orders   integer NOT NULL,
    takeaway_orders   integer NOT NULL,
    dine_in_orders    integer NOT NULL,
    PRIMARY KEY (store_id, order_date_ist)
);

COMMENT ON TABLE analytics.daily_store_sales IS
    'One row per store per IST day. Money and order counts from completed orders, plus cancellations.';

CREATE TABLE IF NOT EXISTS analytics.hourly_store_orders (
    store_id          integer  NOT NULL REFERENCES analytics.stores (store_id),
    order_date_ist    date     NOT NULL,
    order_hour_ist    smallint NOT NULL CHECK (order_hour_ist BETWEEN 0 AND 23),
    completed_orders  integer  NOT NULL,
    cancelled_orders  integer  NOT NULL,
    revenue           numeric(14, 2) NOT NULL,
    PRIMARY KEY (store_id, order_date_ist, order_hour_ist)
);

COMMENT ON TABLE analytics.hourly_store_orders IS
    'One row per store, IST day and hour that had orders. For busiest-hour and lunch/dinner questions.';

CREATE TABLE IF NOT EXISTS analytics.daily_item_sales (
    store_id        integer NOT NULL REFERENCES analytics.stores (store_id),
    order_date_ist  date    NOT NULL,
    menu_item_id    integer NOT NULL REFERENCES analytics.menu_items (menu_item_id),
    quantity        integer NOT NULL,
    item_revenue    numeric(14, 2) NOT NULL,
    PRIMARY KEY (store_id, order_date_ist, menu_item_id)
);

COMMENT ON TABLE analytics.daily_item_sales IS
    'Units and line value (before order discounts) per store, IST day and menu item; completed orders.';

ALTER TABLE analytics.daily_store_sales   ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.hourly_store_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.daily_item_sales    ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS store_scope ON analytics.daily_store_sales;
DROP POLICY IF EXISTS store_scope ON analytics.hourly_store_orders;
DROP POLICY IF EXISTS store_scope ON analytics.daily_item_sales;
CREATE POLICY store_scope ON analytics.daily_store_sales   FOR SELECT
    USING (store_id = ANY (analytics.allowed_store_ids()));
CREATE POLICY store_scope ON analytics.hourly_store_orders FOR SELECT
    USING (store_id = ANY (analytics.allowed_store_ids()));
CREATE POLICY store_scope ON analytics.daily_item_sales    FOR SELECT
    USING (store_id = ANY (analytics.allowed_store_ids()));

-- Rebuild the summary rows for IST days in [p_from, p_to); NULL = unbounded. Run as the owner
-- (who bypasses RLS and so sees every store). Returns the number of daily_store_sales rows.
CREATE OR REPLACE FUNCTION analytics.refresh_rollups(p_from date DEFAULT NULL, p_to date DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql
SET search_path = analytics, pg_temp
AS $fn$
DECLARE
    lo date := coalesce(p_from, '-infinity'::date);
    hi date := coalesce(p_to, 'infinity'::date);
    n  integer;
BEGIN
    DELETE FROM analytics.daily_store_sales   WHERE order_date_ist >= lo AND order_date_ist < hi;
    DELETE FROM analytics.hourly_store_orders WHERE order_date_ist >= lo AND order_date_ist < hi;
    DELETE FROM analytics.daily_item_sales    WHERE order_date_ist >= lo AND order_date_ist < hi;

    INSERT INTO analytics.daily_store_sales
    SELECT o.store_id, o.order_date_ist,
           count(*) FILTER (WHERE o.status = 'completed'),
           count(*) FILTER (WHERE o.status = 'cancelled'),
           coalesce(sum(o.items_subtotal) FILTER (WHERE o.status = 'completed'), 0),
           coalesce(sum(o.discount_amount) FILTER (WHERE o.status = 'completed'), 0),
           coalesce(sum(o.items_subtotal - o.discount_amount) FILTER (WHERE o.status = 'completed'), 0),
           coalesce(sum(o.total_amount) FILTER (WHERE o.status = 'completed'), 0),
           count(*) FILTER (WHERE o.status = 'completed' AND o.fulfilment_type = 'delivery'),
           count(*) FILTER (WHERE o.status = 'completed' AND o.fulfilment_type = 'takeaway'),
           count(*) FILTER (WHERE o.status = 'completed' AND o.fulfilment_type = 'dine_in')
    FROM analytics.orders o
    WHERE o.order_date_ist >= lo AND o.order_date_ist < hi
    GROUP BY o.store_id, o.order_date_ist;
    GET DIAGNOSTICS n = ROW_COUNT;

    INSERT INTO analytics.hourly_store_orders
    SELECT o.store_id, o.order_date_ist, o.order_hour_ist,
           count(*) FILTER (WHERE o.status = 'completed'),
           count(*) FILTER (WHERE o.status = 'cancelled'),
           coalesce(sum(o.items_subtotal - o.discount_amount) FILTER (WHERE o.status = 'completed'), 0)
    FROM analytics.orders o
    WHERE o.order_date_ist >= lo AND o.order_date_ist < hi
    GROUP BY o.store_id, o.order_date_ist, o.order_hour_ist;

    INSERT INTO analytics.daily_item_sales
    SELECT oi.store_id, o.order_date_ist, oi.menu_item_id, sum(oi.quantity), sum(oi.line_total)
    FROM analytics.order_items oi
    JOIN analytics.orders o ON o.order_id = oi.order_id AND o.store_id = oi.store_id
    WHERE o.status = 'completed' AND o.order_date_ist >= lo AND o.order_date_ist < hi
    GROUP BY oi.store_id, o.order_date_ist, oi.menu_item_id;

    RETURN n;
END
$fn$;

REVOKE ALL ON FUNCTION analytics.refresh_rollups(date, date) FROM PUBLIC;

COMMENT ON FUNCTION analytics.refresh_rollups(date, date) IS
    'Rebuild summary tables for IST days in [p_from, p_to) (NULL = unbounded). Owner only.';

COMMIT;
