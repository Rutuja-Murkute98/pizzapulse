-- =============================================================================
-- Migration 001: self sign-up with admin approval, and change password.
-- For databases created before this change (fresh installs get it from db/schema.sql).
-- Run as the admin/owner role, then re-run db/roles.sql (new grants and policies):
--
--   psql -v ON_ERROR_STOP=1 -d pizzapulse -f db/migrations/001_signup_approval.sql
-- Idempotent: safe to run twice.
-- =============================================================================

BEGIN;

ALTER TABLE app.managers DROP CONSTRAINT IF EXISTS managers_manager_role_check;
ALTER TABLE app.managers DROP CONSTRAINT IF EXISTS managers_role_ck;
ALTER TABLE app.managers ADD CONSTRAINT managers_role_ck
    CHECK (manager_role IN ('store_manager', 'area_manager', 'admin'));

ALTER TABLE app.managers ADD COLUMN IF NOT EXISTS approval_status text NOT NULL DEFAULT 'approved';
ALTER TABLE app.managers ADD COLUMN IF NOT EXISTS decided_by integer;
ALTER TABLE app.managers DROP CONSTRAINT IF EXISTS managers_decided_by_fkey;
ALTER TABLE app.managers ADD CONSTRAINT managers_decided_by_fkey
    FOREIGN KEY (decided_by) REFERENCES app.managers (manager_id) ON DELETE SET NULL;
ALTER TABLE app.managers ADD COLUMN IF NOT EXISTS decided_at timestamptz;
ALTER TABLE app.managers ADD COLUMN IF NOT EXISTS password_changed_at timestamptz;
ALTER TABLE app.managers DROP CONSTRAINT IF EXISTS managers_approval_ck;
ALTER TABLE app.managers ADD CONSTRAINT managers_approval_ck
    CHECK (approval_status IN ('pending', 'approved', 'rejected'));

CREATE TABLE IF NOT EXISTS app.access_requests (
    manager_id    integer NOT NULL REFERENCES app.managers (manager_id) ON DELETE CASCADE,
    store_id      integer NOT NULL REFERENCES analytics.stores (store_id),
    requested_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (manager_id, store_id)
);

ALTER TABLE app.managers ENABLE ROW LEVEL SECURITY;

COMMIT;
