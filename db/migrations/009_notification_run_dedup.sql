-- Migration 009: make scheduler inbox delivery idempotent across a restart after notification.
-- Run as the database owner. Re-run db/roles.sql after applying migrations.
BEGIN;

ALTER TABLE app.notifications ADD COLUMN IF NOT EXISTS run_at timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS notifications_schedule_run_kind_uidx
    ON app.notifications (schedule_id, run_at, kind)
    WHERE run_at IS NOT NULL;

COMMIT;
