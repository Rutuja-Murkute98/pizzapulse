# Phase 2 operations

This guide covers production configuration, backups, operations, and non-Docker operation. It
does not deploy the service. Keep `.env` and backups private; never commit either.

## Production configuration and required secrets

Set these environment variables in the host's secret manager or protected environment file. The
names below are the configuration keys; this guide intentionally contains no secret values.

**App/scheduler secrets:** `DB_APP_PASSWORD`, `DB_READONLY_PASSWORD`, `FLASK_SECRET_KEY`, and
`ANTHROPIC_API_KEY` when `LLM_MODE=claude`. `VOYAGE_API_KEY` is required only when
`EMBEDDINGS_PROVIDER=voyage`. `POSTGRES_PASSWORD` is admin-only for schema/role maintenance and
backups; `DEMO_MANAGER_PASSWORD` is needed only for the demo seed command. Do not pass the
PostgreSQL owner credentials to the web or scheduler process.

**Required production settings:** `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`,
`DB_APP_USER`, `DB_READONLY_USER`, `LLM_MODE`, `SESSION_COOKIE_SECURE=true`,
`TRUST_PROXY_HOPS`, and `LOG_FORMAT=json`. Use distinct PostgreSQL app and read-only roles. Set
`TRUST_PROXY_HOPS` to the exact trusted proxy count. Configure `APP_TIMEZONE`, `LOG_LEVEL`,
`SQL_STATEMENT_TIMEOUT_MS`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, and `SCHEDULER_POLL_SECONDS`
for the service and database limits. Never expose the database port publicly.

## PostgreSQL backup and restore

Use PostgreSQL client tools matching or newer than the server major version. A custom-format dump
(`-Fc`) supports selective and parallel restore. Restrict access to the dump: it contains the
application data and schema. The following PowerShell commands use a **separate disposable test
database** named `pizzapulse_restore_test`; substitute the test connection details through
`PGHOST`, `PGPORT`, `PGUSER`, and `PGPASSWORD` in the process environment. Do not point the restore
commands at production.

```powershell
$env:PGHOST = 'localhost'
$env:PGPORT = '5432'
$env:PGUSER = '<test-admin-role>'
$env:PGPASSWORD = '<test-admin-secret>'
$env:PGDATABASE = '<source-test-database>'
$dump = Join-Path $PWD 'pizzapulse-test.dump'
pg_dump --format=custom --file=$dump $env:PGDATABASE
createdb pizzapulse_restore_test
pg_restore --exit-on-error --no-owner --dbname=pizzapulse_restore_test $dump
psql --set ON_ERROR_STOP=1 --dbname=pizzapulse_restore_test --command 'SELECT count(*) FROM app.managers;'
```

Check that restored table counts and expected schema objects match the source test database, and
run the app's read-only health check against the restored database before considering the backup
usable. Keep the dump until those checks pass. To test replacement restore behavior, drop and
recreate **only** `pizzapulse_restore_test`, then repeat. This avoids ambiguity around `--clean`
and avoids deleting production objects. `pg_restore --clean` drops objects named in the archive
and must never target a live production database without a separately reviewed recovery plan.

For a regular backup use a timestamped name, verify the exit code and nonzero file size, encrypt
the file at rest, and copy it off the database host. Retain and periodically restore backups to a
test instance. A dump on the same disk as the database is not a disaster recovery copy.

## Migration procedure review

For a fresh database, apply `db/schema.sql`, then `db/roles.sql` as described in [db/README.md](../db/README.md).
For an existing installation, take and verify a backup first, apply every unapplied migration in
numeric order, then re-run `db/roles.sql` so grants match the current schema. Current upgrade
migrations end at `008_schedules_notifications.sql` and `009_notification_run_dedup.sql`; migration
008 creates schedules and inbox tables, while 009 makes notification delivery idempotent per due
slot. Both are transactional/idempotent. Run `db/tests/verify_security.sql` and the integration
suite against a staging clone after grants are refreshed. Apply the same reviewed migration set
to production during a maintenance window and verify `/health` and a scheduled run afterward.
Do not use `db/schema.sql` as an upgrade script on an existing database.

See [the staging verification checklist](staging-checklist.md). It is currently marked
unverified because no staging deployment was identified.

## Logs, health, timeouts, and resource limits

- **Logs:** use `LOG_FORMAT=json` and `LOG_LEVEL=INFO` in production. The app logs structured
  request and error events to stdout/stderr; collect both service streams centrally and alert on
  repeated scheduler errors. Do not log environment values or database credentials.
- **Health:** `GET /health` checks the app's database paths and returns HTTP 200 with status and
  database `ok`, otherwise a failing status. The Compose web container has a 30-second interval,
  5-second timeout, 30-second start period and three retries. PostgreSQL's Compose check uses
  `pg_isready` every 5 seconds with a 5-second timeout and 30 retries. The scheduler has no HTTP
  endpoint; monitor its process and structured logs, and alert when a due schedule remains stale.
- **Timeouts:** database pool acquisition defaults to `DB_POOL_TIMEOUT_S=10`; generated SQL is
  bounded by `SQL_STATEMENT_TIMEOUT_MS=5000` and database role timeouts; LLM requests default to
  `LLM_TIMEOUT_S=60` with `LLM_MAX_RETRIES=2`. Gunicorn's request timeout defaults to 180 seconds,
  graceful shutdown to 30 seconds. Keep the web timeout above the expected LLM request/retry budget.
- **Resources:** each web worker creates its own DB pools. Keep
  `WEB_CONCURRENCY × DB_POOL_MAX_SIZE <= 20` per role. The scheduler uses two app connections and
  its own bounded read-only pool. Compose uses a 256 MB PostgreSQL shared-memory segment, read-only
  app/scheduler container filesystems, and `/tmp` tmpfs; it does not define CPU or memory caps.
  Set explicit CPU/memory limits in the chosen host based on measured traffic and database size.
  `SCHEDULER_POLL_SECONDS` accepts 10–3600 seconds (default 60); the abandoned-claim lease is 45
  minutes.

Report and alert result writes are keyed by schedule, due slot, and notification kind. If a
scheduler process stops after claiming or after writing an inbox result, the due slot is retried
after the lease, and the unique key prevents that result from appearing twice. An interrupted
report may be recomputed, including another LLM request, before its claim is finished.

## Run on Windows without Docker

Install Python 3.11+ and PostgreSQL 16 with the `vector` extension available, create the database,
and apply the schema, roles, and migrations as appropriate. Create and activate a virtual
environment in the project directory, then install the pinned dependencies:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --require-hashes --no-deps -r requirements.lock
python -m pip install -e .
```

Create `.env` from `.env.example`, set its required values privately, and keep the file out of
source control. For the local Flask development server run `python run.py` (defaults to
`http://127.0.0.1:5000`). Run the scheduler in another PowerShell window with the same environment
loaded: `$env:...` values must be set in that process before `python -m pizzapulse.scheduler`.
The scheduler loads settings from environment variables and does not load `.env` itself. For
production hosting, use a Linux native-Python service with Gunicorn; Windows `run.py` is for local
operation and is not a production WSGI server.

The project launcher reads `.env` without printing its values and restarts the selected process
after an exit. Start each service manually in its own PowerShell window:

```powershell
.\scripts\start-local.ps1 -Service app
```

```powershell
.\scripts\start-local.ps1 -Service scheduler
```

For startup after sign-in, create separate Task Scheduler tasks for `app` and `scheduler` under
your interactive Windows account. Set each task to restart up to three times at one-minute
intervals if its launcher exits; the launcher itself restarts a crashed service process after five
seconds. Do not store a Windows account password in either task. The `PizzaPulse App` and
`PizzaPulse Scheduler` tasks on the checked Windows machine use the ignored runtime-only file
`.env.phase2-runtime`, which contains app/read-only connection settings and no PostgreSQL admin
credential. Keep that file private and refresh its runtime values when rotating the app or
read-only passwords.

To verify after a Windows restart, sign in, confirm both tasks show `Running` in Task Scheduler,
then check `http://127.0.0.1:5199/health` for HTTP 200 and database `ok`. Confirm the scheduler
process is alive in Task Manager. The scheduler emits structured logs to stdout/stderr; Task
Scheduler does not persist those streams by itself. To verify process recovery, force-stop each
service child process while leaving its launcher running; the child should return within five
seconds. A full machine restart was not performed for this verification.

## Hosting without a Dockerfile

For a native Python build, Render supports Python web services from source and Railway accepts
repositories with or without a Dockerfile. A web process and an always-on worker process can run
the app and scheduler separately, backed by a PostgreSQL service that supports `pgvector`, custom
roles, and row-level security. Confirm those database features and persistent worker availability
for the selected plan before choosing a host. [Render Python and web-service docs](https://render.com/docs/language-support),
[Railway platform docs](https://docs.railway.com/platform). Fly.io can also build from source with
buildpacks, but its default launch flow may generate a Dockerfile; review generated configuration
before using it. [Fly.io source builds](https://fly.io/learn/deploy-without-dockerfile/).

These are options to evaluate, not a deployment selection. No hosting account, paid service, or
deployment was created as part of this guide.


## Native chat retention

Keep chat turns for 90 days. Run the maintenance job separately from the app and scheduler.
Only the maintenance process should receive CHAT_MAINTENANCE_DATABASE_URL, through its protected
environment. Use a dedicated login with database CONNECT, USAGE on schema app, SELECT on
app.chat_turns.created_at and DELETE on app.chat_turns. Do not grant DELETE to the web role.
Do not put the connection string in task arguments or the shared runtime file.

From the repository root, preview the eligible count with
`.venv\Scripts\python.exe -m scripts.prune_chat`. Verify the target and review the count and
backup policy before enabling deletion. For a daily Windows Task Scheduler job use the absolute
path to the same Python executable, working directory set to the repository root, and arguments
`-m scripts.prune_chat --apply`. Run under the maintenance account with its protected environment,
capture the exit status and investigate any nonzero result. Re-run the preview to verify cleanup.
The job is opt-in. Installing the code alone never schedules deletion.

Turns exactly 90 days old remain until the next run. Deleting older turns cascades to feedback
and clears learned-example source links. Learned example text, saved questions, schedules,
evaluation files and backups have separate lifetimes. Review these separately before deployment.
New chat records mask common emails and Indian mobile numbers. This does not anonymize all
personal data or rewrite historical records. Password changes invalidate other browser sessions.
Personal API tokens remain independently revocable on the tokens page.
