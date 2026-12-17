-- =============================================================================
-- PizzaPulse — security verification for schema.sql + roles.sql
--
-- Proves, against a real database, that:
--   * RLS scopes every store-owned table and fails closed when no scope is set
--   * the read-only role cannot write, create objects, read pii/app, or read files
--   * the app role can read accounts and write chat history, but not analytics or pii
--
-- Inserts small fixtures (ids 9001+/900001+) inside ONE transaction and ROLLS BACK,
-- so it is safe on a seeded database. Must run as a superuser (it uses SET ROLE):
--
--   psql -v ON_ERROR_STOP=1 -d pizzapulse \
--        -v app_user="$DB_APP_USER" -v readonly_user="$DB_READONLY_USER" \
--        -f db/tests/verify_security.sql
--
-- Any failed check raises an exception and psql exits non-zero.
-- =============================================================================

\set ON_ERROR_STOP on
\set QUIET on
SET client_min_messages = notice;

BEGIN;

-- -----------------------------------------------------------------------------
-- Role attributes
-- -----------------------------------------------------------------------------
SELECT set_config('pp.readonly_user', :'readonly_user', true) AS _ro,
       set_config('pp.app_user', :'app_user', true) AS _app \gset

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
             FROM pg_roles
             WHERE rolname IN (current_setting('pp.readonly_user'), current_setting('pp.app_user'))
    LOOP
        IF r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb THEN
            RAISE EXCEPTION 'FAIL role % has elevated attributes', r.rolname;
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_tables
               WHERE schemaname IN ('analytics', 'pii', 'app')
                 AND tableowner IN (current_setting('pp.readonly_user'), current_setting('pp.app_user'))) THEN
        RAISE EXCEPTION 'FAIL an app role owns a table (owners bypass RLS)';
    END IF;
    RAISE NOTICE 'PASS app roles are non-superuser, NOBYPASSRLS and own no tables';
END $$;

-- -----------------------------------------------------------------------------
-- Fixtures: store A (9001) and store B (9002)
-- -----------------------------------------------------------------------------
INSERT INTO analytics.stores (store_id, store_code, store_name, locality, store_format, seating_capacity, opened_on)
VALUES (9001, 'HYD-TSA', 'Test Store A', 'Test Locality A', 'dine_in', 20, '2024-01-01'),
       (9002, 'HYD-TSB', 'Test Store B', 'Test Locality B', 'delivery_only', 0, '2024-01-01');

INSERT INTO analytics.menu_items (menu_item_id, item_code, product_name, category, is_veg, size, list_price, launched_on)
VALUES (9001, 'TEST-PZ-M', 'Test Pizza', 'pizza', true, 'medium', 250.00, '2024-01-01');

INSERT INTO analytics.promotions (promotion_id, promo_code, promo_name, store_id, discount_type, discount_value, starts_on, ends_on)
VALUES (9001, 'TESTALL', 'Chain-wide test promo', NULL, 'percent', 10, '2024-01-01', '2024-12-31'),
       (9002, 'TESTA',   'Store A test promo',    9001, 'flat',    50, '2024-01-01', '2024-12-31'),
       (9003, 'TESTB',   'Store B test promo',    9002, 'flat',    50, '2024-01-01', '2024-12-31');

INSERT INTO analytics.customers (customer_id, signup_date, home_locality, acquisition_channel)
VALUES (900001, '2024-01-01', 'Test Locality A', 'app'),      -- orders at A
       (900002, '2024-01-01', 'Test Locality B', 'website');  -- orders at B only

INSERT INTO pii.customer_contacts (customer_id, full_name, phone)
VALUES (900001, 'Test Person', '+919876543210');

INSERT INTO analytics.staff (staff_id, staff_code, store_id, staff_role, employment_type, hired_on)
VALUES (9001, 'TSA-RDR-01', 9001, 'delivery_rider', 'full_time', '2024-01-01'),
       (9002, 'TSB-RDR-01', 9002, 'delivery_rider', 'full_time', '2024-01-01');

INSERT INTO analytics.orders (order_id, store_id, customer_id, ordered_at, channel, fulfilment_type, status,
                              payment_method, items_subtotal, discount_amount, delivery_fee, tax_amount, total_amount)
VALUES (900001, 9001, 900001, '2024-06-01 13:15+05:30', 'app',     'delivery', 'completed', 'upi',  500, 0, 30, 25, 555),
       (900002, 9001, NULL,   '2024-06-01 20:40+05:30', 'walk_in', 'dine_in',  'completed', 'cash', 250, 0,  0, 12.50, 262.50),
       (900003, 9002, 900002, '2024-06-01 21:05+05:30', 'website', 'delivery', 'completed', 'card', 500, 0, 30, 25, 555);

INSERT INTO analytics.order_items (order_id, store_id, menu_item_id, quantity, unit_price)
VALUES (900001, 9001, 9001, 2, 250), (900002, 9001, 9001, 1, 250), (900003, 9002, 9001, 2, 250);

INSERT INTO analytics.deliveries (order_id, store_id, rider_staff_id, delivery_locality, distance_km,
                                  delivery_status, dispatched_at, delivered_at)
VALUES (900001, 9001, 9001, 'Test Locality A', 3.5, 'delivered', '2024-06-01 13:30+05:30', '2024-06-01 13:44+05:30'),
       (900003, 9002, 9002, 'Test Locality B', 4.0, 'delivered', '2024-06-01 21:20+05:30', '2024-06-01 21:38+05:30');

INSERT INTO app.managers (manager_id, username, display_name, password_hash, manager_role)
VALUES (9001, 'test_manager_a', 'Test Manager A', 'not-a-real-hash', 'store_manager');
INSERT INTO app.manager_stores (manager_id, store_id) VALUES (9001, 9001);

-- Summary tables for the fixture day only (rolled back with everything else)
SELECT analytics.refresh_rollups(DATE '2024-06-01', DATE '2024-06-02');

-- Generated IST columns
DO $$
DECLARE d date; h smallint;
BEGIN
    SELECT order_date_ist, order_hour_ist INTO d, h FROM analytics.orders WHERE order_id = 900002;
    IF d <> DATE '2024-06-01' OR h <> 20 THEN
        RAISE EXCEPTION 'FAIL IST generated columns: got % / %', d, h;
    END IF;
    RAISE NOTICE 'PASS order_date_ist / order_hour_ist computed in IST';
END $$;

-- =============================================================================
-- As the READ-ONLY role
-- =============================================================================
SET ROLE :"readonly_user";

-- No scope set → nothing visible (fails closed)
DO $$
DECLARE n bigint;
BEGIN
    SELECT count(*) INTO n FROM analytics.orders WHERE store_id IN (9001, 9002);
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL no scope: expected 0 orders, got %', n; END IF;
    SELECT count(*) INTO n FROM analytics.stores WHERE store_id IN (9001, 9002);
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL no scope: expected 0 stores, got %', n; END IF;
    RAISE NOTICE 'PASS no scope set -> no rows (fail closed)';
END $$;

-- Empty scope → nothing visible
SELECT set_config('app.store_ids', '', true) \gset
DO $$
DECLARE n bigint;
BEGIN
    SELECT count(*) INTO n FROM analytics.orders WHERE store_id IN (9001, 9002);
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL empty scope: expected 0 orders, got %', n; END IF;
    RAISE NOTICE 'PASS empty scope -> no rows';
END $$;

-- Scope = store A only
SELECT set_config('app.store_ids', '9001', true) \gset
DO $$
DECLARE n bigint;
BEGIN
    SELECT count(*) INTO n FROM analytics.stores WHERE store_id IN (9001, 9002);
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL stores: expected 1, got %', n; END IF;

    SELECT count(*) INTO n FROM analytics.orders WHERE store_id IN (9001, 9002);
    IF n <> 2 THEN RAISE EXCEPTION 'FAIL orders: expected 2, got %', n; END IF;

    -- Asking for store B explicitly still returns nothing
    SELECT count(*) INTO n FROM analytics.orders WHERE store_id = 9002;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL explicit WHERE store_id = B leaked % rows', n; END IF;

    SELECT count(*) INTO n FROM analytics.order_items WHERE store_id IN (9001, 9002);
    IF n <> 2 THEN RAISE EXCEPTION 'FAIL order_items: expected 2, got %', n; END IF;

    SELECT count(*) INTO n FROM analytics.deliveries WHERE store_id IN (9001, 9002);
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL deliveries: expected 1, got %', n; END IF;

    SELECT count(*) INTO n FROM analytics.staff WHERE store_id IN (9001, 9002);
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL staff: expected 1, got %', n; END IF;

    SELECT count(*) INTO n FROM analytics.promotions WHERE promotion_id IN (9001, 9002, 9003);
    IF n <> 2 THEN RAISE EXCEPTION 'FAIL promotions: expected 2 (chain-wide + A), got %', n; END IF;

    SELECT count(*) INTO n FROM analytics.customers WHERE customer_id IN (900001, 900002);
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL customers: expected 1 (ordered at A), got %', n; END IF;

    -- Joins and aggregates are scoped too
    SELECT coalesce(sum(oi.quantity), 0) INTO n
    FROM analytics.order_items oi JOIN analytics.orders o USING (order_id, store_id)
    WHERE o.store_id IN (9001, 9002);
    IF n <> 3 THEN RAISE EXCEPTION 'FAIL joined pizzas sold: expected 3, got %', n; END IF;

    -- Chain-wide menu is visible
    SELECT count(*) INTO n FROM analytics.menu_items WHERE menu_item_id = 9001;
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL menu_items should be visible, got %', n; END IF;

    SELECT count(*) INTO n FROM analytics.daily_store_sales WHERE order_date_ist = DATE '2024-06-01';
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL daily_store_sales: expected 1 row (store A), got %', n; END IF;
    SELECT count(*) INTO n FROM analytics.hourly_store_orders WHERE order_date_ist = DATE '2024-06-01';
    IF n <> 2 THEN RAISE EXCEPTION 'FAIL hourly_store_orders: expected 2 (A at 13h, 20h), got %', n; END IF;
    SELECT coalesce(sum(quantity), 0) INTO n FROM analytics.daily_item_sales
    WHERE order_date_ist = DATE '2024-06-01';
    IF n <> 3 THEN RAISE EXCEPTION 'FAIL daily_item_sales: expected 3 units at A, got %', n; END IF;
    SELECT count(*) INTO n FROM analytics.daily_store_sales WHERE store_id = 9002;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL summary tables leaked % rows of store B', n; END IF;
    RAISE NOTICE 'PASS scope = A: every store-owned table shows only store A';
END $$;

-- Scope = A and B (area manager)
SELECT set_config('app.store_ids', '9001,9002', true) \gset
DO $$
DECLARE n bigint;
BEGIN
    SELECT count(*) INTO n FROM analytics.orders WHERE store_id IN (9001, 9002);
    IF n <> 3 THEN RAISE EXCEPTION 'FAIL multi-store: expected 3 orders, got %', n; END IF;
    RAISE NOTICE 'PASS scope = A,B: both stores visible';
END $$;

-- Forbidden reads and writes (each must fail with insufficient_privilege)
DO $$
BEGIN
    PERFORM 1 FROM pii.customer_contacts;
    RAISE EXCEPTION 'FAIL readonly can read pii.customer_contacts';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read pii.customer_contacts';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM pii.staff_contacts;
    RAISE EXCEPTION 'FAIL readonly can read pii.staff_contacts';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read pii.staff_contacts';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.managers;
    RAISE EXCEPTION 'FAIL readonly can read app.managers';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.managers';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.rate_limit_events;
    RAISE EXCEPTION 'FAIL readonly can read app.rate_limit_events';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.rate_limit_events';
END $$;

DO $$
BEGIN
    PERFORM analytics.refresh_rollups(NULL, NULL);
    RAISE EXCEPTION 'FAIL readonly can run refresh_rollups';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot run refresh_rollups';
END $$;

DO $$
BEGIN
    DELETE FROM analytics.daily_store_sales;
    RAISE EXCEPTION 'FAIL readonly can change summary tables';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot change summary tables';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.learned_examples;
    RAISE EXCEPTION 'FAIL readonly can read app.learned_examples';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.learned_examples';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.answer_feedback;
    RAISE EXCEPTION 'FAIL readonly can read app.answer_feedback';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.answer_feedback';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.example_embeddings;
    RAISE EXCEPTION 'FAIL readonly can read app.example_embeddings';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.example_embeddings';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.store_aliases;
    RAISE EXCEPTION 'FAIL readonly can read app.store_aliases';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.store_aliases';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.saved_questions;
    RAISE EXCEPTION 'FAIL readonly can read app.saved_questions';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.saved_questions';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.api_tokens;
    RAISE EXCEPTION 'FAIL readonly can read app.api_tokens';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.api_tokens';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM app.notifications;
    RAISE EXCEPTION 'FAIL readonly can read app.notifications';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot read app.notifications';
END $$;

DO $$
BEGIN
    INSERT INTO analytics.special_days (day, name, day_type) VALUES ('2024-01-01', 'x', 'other');
    RAISE EXCEPTION 'FAIL readonly can INSERT';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot INSERT';
END $$;

DO $$
BEGIN
    UPDATE analytics.menu_items SET list_price = 1 WHERE menu_item_id = 9001;
    RAISE EXCEPTION 'FAIL readonly can UPDATE';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot UPDATE';
END $$;

DO $$
BEGIN
    DELETE FROM analytics.orders WHERE order_id = 900001;
    RAISE EXCEPTION 'FAIL readonly can DELETE';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot DELETE';
END $$;

DO $$
BEGIN
    TRUNCATE analytics.special_days;
    RAISE EXCEPTION 'FAIL readonly can TRUNCATE';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot TRUNCATE';
END $$;

DO $$
BEGIN
    EXECUTE 'CREATE TABLE analytics.pp_probe (x int)';
    RAISE EXCEPTION 'FAIL readonly can CREATE TABLE';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot CREATE TABLE';
END $$;

DO $$
BEGIN
    EXECUTE 'CREATE TEMP TABLE pp_probe (x int)';
    RAISE EXCEPTION 'FAIL readonly can CREATE TEMP TABLE';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot CREATE TEMP TABLE';
END $$;

DO $$
BEGIN
    PERFORM pg_read_file('postgresql.conf');
    RAISE EXCEPTION 'FAIL readonly can pg_read_file';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS readonly cannot pg_read_file';
END $$;

-- KNOWN LIMIT (by design, ADR-0004/0005): the database cannot stop a SELECT from calling
-- set_config('app.store_ids', ...). The sqlglot function allowlist must block it.
-- Phase 4 tests cover that; this check only documents the behaviour.
DO $$
DECLARE n bigint;
BEGIN
    PERFORM set_config('app.store_ids', '9002', true);
    SELECT count(*) INTO n FROM analytics.orders WHERE store_id = 9002;
    RAISE NOTICE 'INFO set_config from SQL can change scope (% rows) -> validator MUST block set_config', n;
    PERFORM set_config('app.store_ids', '9001', true);
END $$;

RESET ROLE;

-- =============================================================================
-- As the APP role
-- =============================================================================
SET ROLE :"app_user";

DO $$
DECLARE n bigint;
BEGIN
    SELECT count(*) INTO n FROM app.manager_stores WHERE manager_id = 9001;
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL app role manager_stores: expected 1, got %', n; END IF;

    UPDATE app.managers SET last_login_at = now() WHERE manager_id = 9001;

    INSERT INTO app.chat_turns (conversation_id, manager_id, question, status)
    VALUES (gen_random_uuid(), 9001, 'test question', 'answered');

    RAISE NOTICE 'PASS app role can read accounts, update last_login_at, insert chat_turns';
END $$;

DO $$
DECLARE n bigint;
BEGIN
    -- allowed: change password, sign up a PENDING store manager, request stores
    UPDATE app.managers SET password_hash = 'new-hash', password_changed_at = now()
    WHERE manager_id = 9001;
    INSERT INTO app.managers (username, display_name, password_hash, manager_role, approval_status)
    VALUES ('test_signup', 'Test Signup', 'h', 'store_manager', 'pending');
    INSERT INTO app.access_requests (manager_id, store_id)
    SELECT manager_id, 9001 FROM app.managers WHERE username = 'test_signup';
    -- the store directory (names only, every store) for the sign-up page
    SELECT count(*) INTO n FROM analytics.stores WHERE store_id IN (9001, 9002);
    IF n <> 2 THEN RAISE EXCEPTION 'FAIL app role store directory: expected 2, got %', n; END IF;
    RAISE NOTICE 'PASS app role can change passwords, sign up pending users, list store names';
END $$;

DO $$
BEGIN
    INSERT INTO app.managers (username, display_name, password_hash, manager_role, approval_status)
    VALUES ('sneaky_admin', 'x', 'h', 'admin', 'pending');
    RAISE EXCEPTION 'FAIL app role can create an admin account';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot create admin accounts (row-level policy)';
END $$;

DO $$
BEGIN
    INSERT INTO app.managers (username, display_name, password_hash, manager_role, approval_status)
    VALUES ('sneaky_approved', 'x', 'h', 'store_manager', 'approved');
    RAISE EXCEPTION 'FAIL app role can create a pre-approved account';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot create pre-approved accounts (row-level policy)';
END $$;

DO $$
BEGIN
    UPDATE app.managers SET manager_role = 'admin' WHERE manager_id = 9001;
    RAISE EXCEPTION 'FAIL app role can change a role';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot change anyone''s role';
END $$;

DO $$
BEGIN
    DELETE FROM app.managers WHERE manager_id = 9001;
    RAISE EXCEPTION 'FAIL app role can delete accounts';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot delete accounts';
END $$;

DO $$
BEGIN
    PERFORM seating_capacity FROM analytics.stores;
    RAISE EXCEPTION 'FAIL app role can read store columns beyond the directory';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role sees only store id, code and name';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM analytics.orders;
    RAISE EXCEPTION 'FAIL app role can read analytics.orders';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot read analytics';
END $$;

DO $$
BEGIN
    PERFORM 1 FROM pii.customer_contacts;
    RAISE EXCEPTION 'FAIL app role can read pii';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot read pii';
END $$;

DO $$
DECLARE n integer;
BEGIN
    INSERT INTO app.rate_limit_events (bucket) VALUES ('verify-security');
    SELECT count(*) INTO n FROM app.rate_limit_events WHERE bucket = 'verify-security';
    DELETE FROM app.rate_limit_events WHERE bucket = 'verify-security';
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL app role rate limit round trip: got %', n; END IF;
    RAISE NOTICE 'PASS app role can record and clear rate-limit events';
END $$;

DO $$
BEGIN
    UPDATE app.rate_limit_events SET hit_at = now();
    RAISE EXCEPTION 'FAIL app role can UPDATE app.rate_limit_events';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot rewrite rate-limit history';
END $$;

DO $$
DECLARE d double precision;
BEGIN
    INSERT INTO app.example_embeddings (content_hash, model, embedding)
    VALUES ('verify-a', 'verify', '[1,0,0]'), ('verify-b', 'verify', '[0,1,0]');
    SELECT embedding OPERATOR(app.<=>) '[1,0,0]'::app.vector INTO d FROM app.example_embeddings
    WHERE content_hash = 'verify-b' AND model = 'verify';
    IF d IS NULL OR abs(d - 1) > 1e-6 THEN
        RAISE EXCEPTION 'FAIL app role pgvector distance: got %', d;
    END IF;
    RAISE NOTICE 'PASS app role can store embeddings and rank by cosine distance';
END $$;

DO $$
BEGIN
    UPDATE app.learned_examples SET sql = 'SELECT 1';
    RAISE EXCEPTION 'FAIL app role can rewrite learned example SQL';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot rewrite learned example SQL (only its status)';
END $$;

DO $$
DECLARE n integer;
BEGIN
    INSERT INTO app.store_aliases (store_code, alias, alias_key) VALUES ('TST-A', 'test nick', 'test nick');
    DELETE FROM app.store_aliases WHERE alias_key = 'test nick';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL app role store alias round trip'; END IF;
    RAISE NOTICE 'PASS app role can add and remove store nicknames';
END $$;

DO $$
BEGIN
    UPDATE app.api_tokens SET expires_at = 'infinity';
    RAISE EXCEPTION 'FAIL app role can extend API token expiry';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot extend API token expiry';
END $$;

DO $$
BEGIN
    UPDATE app.schedules SET question = 'DROP TABLE x';
    RAISE EXCEPTION 'FAIL app role can rewrite a schedule''s question';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot rewrite a schedule (only pause / timing / status)';
END $$;

DO $$
BEGIN
    UPDATE app.notifications SET body = 'x';
    RAISE EXCEPTION 'FAIL app role can rewrite a notification';
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS app role cannot rewrite a notification (only mark it read)';
END $$;

RESET ROLE;

ROLLBACK;

\echo 'verify_security.sql: ALL CHECKS PASSED (fixtures rolled back)'
