-- =============================================================================
-- PizzaPulse — login roles, privileges and role-level safety settings (ADR-0004/0007)
--
-- Run as the admin/owner role AFTER db/schema.sql. Idempotent: safe to re-run.
-- Names and passwords come from psql variables (never hard-coded); see db/README.md:
--
--   psql -v ON_ERROR_STOP=1 -d pizzapulse \
--        -v app_user="$DB_APP_USER"           -v app_password="$DB_APP_PASSWORD" \
--        -v readonly_user="$DB_READONLY_USER" -v readonly_password="$DB_READONLY_PASSWORD" \
--        -v statement_timeout_ms="$SQL_STATEMENT_TIMEOUT_MS" \
--        -f db/roles.sql
-- =============================================================================

\set ON_ERROR_STOP on

-- Fail early with a clear message if a variable is missing.
\if :{?app_user}
\else
    \echo 'roles.sql: missing -v app_user=...'
    \quit 3
\endif
\if :{?app_password}
\else
    \echo 'roles.sql: missing -v app_password=...'
    \quit 3
\endif
\if :{?readonly_user}
\else
    \echo 'roles.sql: missing -v readonly_user=...'
    \quit 3
\endif
\if :{?readonly_password}
\else
    \echo 'roles.sql: missing -v readonly_password=...'
    \quit 3
\endif
\if :{?statement_timeout_ms}
\else
    \set statement_timeout_ms 5000
\endif

BEGIN;
SELECT (:'app_user' = :'readonly_user' OR current_user IN (:'app_user', :'readonly_user')
        OR length(:'app_password') = 0 OR length(:'readonly_password') = 0) AS invalid_roles \gset
\if :invalid_roles
    \echo 'Use two distinct non-owner roles with nonempty credentials'
    \quit 3
\endif

-- -----------------------------------------------------------------------------
-- 1. Create roles if missing (CREATE ROLE has no IF NOT EXISTS).
-- -----------------------------------------------------------------------------
SELECT format('CREATE ROLE %I', :'app_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user') \gexec

SELECT format('CREATE ROLE %I', :'readonly_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'readonly_user') \gexec

-- Least-privilege attributes. Neither role may bypass RLS or own objects.
-- Managed owners cannot specify superuser-only attributes. New SQL roles
-- default to no elevated privileges. Fail closed for any pre-existing elevated role.
\if :{?managed}
SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN (:'app_user', :'readonly_user')
   AND (rolsuper OR rolbypassrls OR rolreplication OR rolcreatedb OR rolcreaterole
        OR oid IN (SELECT member FROM pg_auth_members))) AS unsafe_role \gset
\if :unsafe_role
    \echo 'Refusing to reuse an elevated role'
    \quit 3
\endif
ALTER ROLE :"app_user" WITH LOGIN NOINHERIT CONNECTION LIMIT 20 PASSWORD :'app_password';
ALTER ROLE :"readonly_user" WITH LOGIN NOINHERIT CONNECTION LIMIT 20 PASSWORD :'readonly_password';
\else
ALTER ROLE :"app_user" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
    NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 20 PASSWORD :'app_password';

ALTER ROLE :"readonly_user" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
    NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 20 PASSWORD :'readonly_password';
\endif

-- Role-level defaults for the role that runs LLM-generated SQL. The executor also sets
-- these per transaction; these are the backstop if it ever forgets.
ALTER ROLE :"readonly_user" SET default_transaction_read_only = on;
ALTER ROLE :"readonly_user" SET statement_timeout = :'statement_timeout_ms';
ALTER ROLE :"readonly_user" SET lock_timeout = '1s';
ALTER ROLE :"readonly_user" SET idle_in_transaction_session_timeout = '10s';
ALTER ROLE :"readonly_user" SET search_path = analytics;

ALTER ROLE :"app_user" SET statement_timeout = '5s';
ALTER ROLE :"app_user" SET search_path = app;

-- -----------------------------------------------------------------------------
-- 2. Database & public schema: nothing by default.
--    Revoking TEMPORARY stops the read-only role from creating temp tables.
-- -----------------------------------------------------------------------------
REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO :"app_user", :"readonly_user";
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- -----------------------------------------------------------------------------
-- 3. Schema privileges.
-- -----------------------------------------------------------------------------
REVOKE ALL ON SCHEMA analytics, pii, app FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA analytics, pii, app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA analytics FROM PUBLIC;

-- Read-only role: SELECT on analytics only. Nothing at all on pii or app.
GRANT USAGE  ON SCHEMA analytics TO :"readonly_user";
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO :"readonly_user";
GRANT EXECUTE ON FUNCTION analytics.allowed_store_ids() TO :"readonly_user";

-- App role: accounts (login, sign-up, approval, change password) and chat history.
-- Column-level grants: it can never change a username or a role, and has no DELETE.
GRANT USAGE ON SCHEMA app TO :"app_user";
GRANT SELECT ON app.managers, app.manager_stores, app.access_requests TO :"app_user";
GRANT INSERT (username, display_name, password_hash, manager_role, approval_status)
    ON app.managers TO :"app_user";
GRANT UPDATE (last_login_at, password_hash, password_changed_at, approval_status, decided_by,
              decided_at)
    ON app.managers TO :"app_user";
GRANT INSERT, DELETE ON app.manager_stores, app.access_requests TO :"app_user";
GRANT SELECT, INSERT ON app.chat_turns TO :"app_user";
GRANT SELECT, INSERT, DELETE ON app.llm_attempts TO :"app_user";
GRANT UPDATE (tokens, status, retry_at) ON app.llm_attempts TO :"app_user";
GRANT SELECT, INSERT, DELETE ON app.rate_limit_events TO :"app_user";
GRANT SELECT, INSERT ON app.answer_feedback TO :"app_user";
GRANT UPDATE (rating, comment, updated_at) ON app.answer_feedback TO :"app_user";
GRANT SELECT, INSERT ON app.learned_examples TO :"app_user";
GRANT UPDATE (status, decided_by, decided_at) ON app.learned_examples TO :"app_user";
GRANT SELECT, INSERT ON app.example_embeddings TO :"app_user";
GRANT SELECT, INSERT, DELETE ON app.store_aliases TO :"app_user";
GRANT SELECT, INSERT, DELETE ON app.saved_questions TO :"app_user";
GRANT SELECT, INSERT ON app.api_tokens TO :"app_user";
GRANT UPDATE (last_used_at, revoked_at) ON app.api_tokens TO :"app_user";
GRANT SELECT, INSERT, DELETE ON app.schedules TO :"app_user";
GRANT UPDATE (paused, next_run_at, claimed_at, consecutive_failures, last_run_at, last_status)
    ON app.schedules TO :"app_user";
GRANT SELECT, INSERT, DELETE ON app.notifications TO :"app_user";
GRANT UPDATE (read_at) ON app.notifications TO :"app_user";

-- Row-level rules on app.managers for the app role (the owner bypasses them for seeding):
-- self sign-up can only create PENDING, NON-ADMIN accounts.
DROP POLICY IF EXISTS app_read ON app.managers;
DROP POLICY IF EXISTS app_signup ON app.managers;
DROP POLICY IF EXISTS app_update ON app.managers;
CREATE POLICY app_read ON app.managers FOR SELECT TO :"app_user" USING (true);
CREATE POLICY app_signup ON app.managers FOR INSERT TO :"app_user"
    WITH CHECK (approval_status = 'pending' AND manager_role IN ('store_manager', 'area_manager'));
CREATE POLICY app_update ON app.managers FOR UPDATE TO :"app_user" USING (true) WITH CHECK (true);

-- Store directory for the sign-up and approval pages: names only, every store, app role only.
-- (Store names are not sensitive; no business data or other columns are exposed.)
GRANT USAGE ON SCHEMA analytics TO :"app_user";
GRANT SELECT (store_id, store_code, store_name) ON analytics.stores TO :"app_user";
DROP POLICY IF EXISTS store_directory ON analytics.stores;
CREATE POLICY store_directory ON analytics.stores FOR SELECT TO :"app_user" USING (true);

-- Explicitly make sure no PII access exists, even if granted earlier by hand.
SELECT format('REVOKE ALL ON ALL TABLES IN SCHEMA pii FROM %I, %I', :'app_user', :'readonly_user') \gexec
SELECT format('REVOKE ALL ON SCHEMA pii FROM %I, %I',               :'app_user', :'readonly_user') \gexec

-- NOTE: no ALTER DEFAULT PRIVILEGES on purpose. New analytics tables must be granted
-- explicitly in their migration after a PII review.

COMMIT;

\echo 'roles.sql: roles and privileges applied.'
