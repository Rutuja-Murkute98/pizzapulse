-- =============================================================================
-- Migration 002: rate limits shared across gunicorn workers (app.rate_limit_events).
-- For databases created before this change (fresh installs get it from db/schema.sql).
-- Run as the admin/owner role, then re-run db/roles.sql (new grants):
--
--   psql -v ON_ERROR_STOP=1 -d pizzapulse -f db/migrations/002_rate_limits.sql
-- Idempotent: safe to run twice.
-- =============================================================================

BEGIN;

-- Rate limiting shared by every gunicorn worker (chat requests, sign-in attempts).
-- bucket is a SHA-256 of "<limiter>:<key>", so no raw IP addresses or usernames are stored.
CREATE TABLE IF NOT EXISTS app.rate_limit_events (
    bucket  text        NOT NULL,
    hit_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rate_limit_events_bucket_idx ON app.rate_limit_events (bucket, hit_at);
CREATE INDEX IF NOT EXISTS rate_limit_events_hit_at_idx ON app.rate_limit_events (hit_at);

COMMENT ON TABLE app.rate_limit_events IS
    'One row per rate-limited request, kept for at most an hour. bucket = sha256(limiter:key).';

COMMIT;
