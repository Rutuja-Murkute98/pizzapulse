# `db/` — schema, roles and security checks

PostgreSQL **16** (15+ required) with the **pgvector** extension (Docker image `pgvector/pgvector:pg16`). Design notes: [`docs/data-model.md`](../docs/data-model.md),
[ADR-0004](../docs/adr/0004-sql-safety-defence-in-depth.md) to
[ADR-0007](../docs/adr/0007-database-roles.md).

| File | What it does | Run as |
|---|---|---|
| `schema.sql` | Creates the `analytics`, `pii`, `app` schemas, tables, constraints, indexes, comments and RLS policies | admin (owner) |
| `roles.sql` | Creates/updates the `app` and `readonly` login roles, grants, role-level timeouts. Idempotent | admin |
| `tests/verify_security.sql` | Loads tiny fixtures, checks RLS + privileges as each role, then **rolls back** | superuser |

Seed data comes in Phase 3 (`data/`). Docker init wiring comes in Phase 10.

## Apply (bash)

```bash
set -a; source .env; set +a
export PGHOST=$POSTGRES_HOST PGPORT=$POSTGRES_PORT PGUSER=$POSTGRES_USER PGPASSWORD=$POSTGRES_PASSWORD
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/schema.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -v app_user="$DB_APP_USER" -v app_password="$DB_APP_PASSWORD" -v readonly_user="$DB_READONLY_USER" -v readonly_password="$DB_READONLY_PASSWORD" -v statement_timeout_ms="$SQL_STATEMENT_TIMEOUT_MS" -f db/roles.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -v app_user="$DB_APP_USER" -v readonly_user="$DB_READONLY_USER" -f db/tests/verify_security.sql
```

The last command should end with `ALL CHECKS PASSED`.

## Migrations (databases created before a change)

Fresh installs get everything from `schema.sql`. An existing database needs the migrations in
order, then `roles.sql` again (it is idempotent) for any new grants and policies:

| Migration | Adds |
|---|---|
| `migrations/001_signup_approval.sql` | `approval_status`, `admin` role, `app.access_requests`, row-level rules for the app role |
| `migrations/002_rate_limits.sql` | `app.rate_limit_events` (rate limits shared by all gunicorn workers) |
| `migrations/003_feedback_learning.sql` | pgvector, `app.answer_feedback`, `app.learned_examples`, `app.example_embeddings`, chat-turn `standalone_question` / `assumptions` |
| `migrations/004_rollups.sql` | summary tables `daily_store_sales`, `hourly_store_orders`, `daily_item_sales` (RLS) and `analytics.refresh_rollups()`; then run `python -m data.refresh_rollups` |
| `migrations/005_store_aliases.sql` | `app.store_aliases` (store nicknames managed on `/admin/semantic`) |
| `migrations/006_saved_questions.sql` | `app.saved_questions` and a history index on `app.chat_turns` |
| `migrations/007_api_tokens.sql` | `app.api_tokens` (personal API tokens for `/api/v1` and the MCP server) |
| `migrations/008_schedules_notifications.sql` | Scheduled reports, alerts and the in-app notification inbox |
| `migrations/009_notification_run_dedup.sql` | Idempotent inbox delivery when a scheduler restarts after writing a result |

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/001_signup_approval.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/002_rate_limits.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/003_feedback_learning.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/004_rollups.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/005_store_aliases.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/006_saved_questions.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/007_api_tokens.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/008_schedules_notifications.sql
```

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/migrations/009_notification_run_dedup.sql
```

After applying migrations on an existing database, run `db/roles.sql` again so the app role gets
the schedule and inbox permissions. The script is idempotent. Migration 009 adds an idempotency
key based on the schedule's due slot and notification kind; applying it prevents a recovered run
from inserting the same inbox item twice.

## Reset a dev database (destroys all data)

```bash
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -c "DROP SCHEMA IF EXISTS analytics, pii, app CASCADE"
```

## Rules for future schema changes
- New tables in `analytics` are **not** auto-granted. Grant `SELECT` to the read-only role in the
  migration, after checking the table has no PII.
- Every store-owned table gets `store_id`, `ENABLE ROW LEVEL SECURITY` and a `store_scope` policy.
- Any view must be `CREATE VIEW … WITH (security_invoker = true)`, or it bypasses RLS.
- Personal data goes in `pii`, never in `analytics`.
- Add a check to `tests/verify_security.sql` for every new table.
