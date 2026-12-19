# Deployment

For Phase 3 use the [native free deployment guide](free-deployment.md) and [verification record](phase3-results.md). Hosted checks remain pending.

PizzaPulse runs as three containers plus two optional helpers, all in `docker-compose.yml`:

| Service | What it is | When it runs |
|---|---|---|
| `db` | PostgreSQL 16. On first start it runs `db/schema.sql` and `db/init/02-roles.sh` (roles, grants, RLS) | always; **no published port** |
| `web` | Flask app under gunicorn (`pizzapulse.wsgi:app`), non-root, read-only filesystem, all Linux capabilities dropped | always; published on `127.0.0.1:8000` only |
| `scheduler` | Runs due reports and alerts and writes results to the in-app inbox; non-root, read-only filesystem | always; no published port |
| `seed` | Generates the synthetic dataset, loads it, creates demo accounts, runs the integrity checks | on demand: `--profile seed` |
| `proxy` | Caddy reverse proxy with automatic Let's Encrypt HTTPS | `--profile proxy` |

The recommended target is **one Linux VM with Docker** (any provider: DigitalOcean, AWS Lightsail
or EC2, Azure, GCP, Hetzner…). It matches `docker-compose.yml` exactly and keeps the database and
its row-level security under your control. 2 vCPU / 4 GB RAM is enough for the demo dataset.

## 1. Prepare the server

```bash
curl -fsSL https://get.docker.com | sh
```

```bash
sudo usermod -aG docker $USER
```

Log out and back in, then copy the project to the server (`git clone` or `scp`) and `cd` into it.
Point your domain's DNS A record at the server, and open only ports 22, 80 and 443 in the firewall.

## 2. Configure `.env`

```bash
cp .env.example .env
```

Generate a fresh random value for every secret. Run this once per secret and paste each result:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

| Variable | Production value |
|---|---|
| `POSTGRES_PASSWORD`, `DB_APP_PASSWORD`, `DB_READONLY_PASSWORD` | three different random strings |
| `FLASK_SECRET_KEY` | random, at least 32 characters (the app refuses to start otherwise) |
| `ANTHROPIC_API_KEY` | your key; then `LLM_MODE=claude` |
| `SESSION_COOKIE_SECURE` | `true` |
| `TRUST_PROXY_HOPS` | `1` (behind Caddy) |
| `LOG_FORMAT` | `json` (the compose file already defaults the web service to this) |
| `DOMAIN` | your domain, e.g. `pizzapulse.yourcompany.in` |
| `DEMO_MANAGER_PASSWORD` | only if you create demo accounts; random, 12+ characters |

`POSTGRES_HOST`/`POSTGRES_PORT` are set by the compose file. Keep `.env` readable only by you:

```bash
chmod 600 .env
```

## 3. Start

```bash
docker compose up -d --build
```

```bash
docker compose --profile seed run --rm seed
```

```bash
docker compose --profile proxy up -d
```

The first command builds the image and starts the database, app and scheduler. On a new volume
the database runs the schema and role scripts automatically. The second command loads the demo data (about
4 minutes; it ends with "15 checks, 0 failed"). The third serves `https://$DOMAIN` with a
certificate Caddy obtains automatically.

The scheduler checks every `SCHEDULER_POLL_SECONDS` (default 60; allowed range 10–3600). It has a
separate, small database pool so it stays within the PostgreSQL role connection limits. If a
worker stops after claiming a run, the run remains due and becomes eligible for retry after its
45-minute claim lease. Inbox delivery is idempotent per schedule due slot and notification kind;
the retried report is not inserted into the inbox twice, though it may need to be recomputed.
After five consecutive unsuccessful runs, the scheduler pauses that schedule and places a notice
in the manager's inbox. Resuming it resets the failure count.

Check it:

```bash
docker compose ps
```

```bash
curl -s http://127.0.0.1:8000/health
```

The health check should return `{"database": "ok", "status": "ok"}`. Both containers also have
Docker health checks.

### Verify the database security on the server

```bash
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v app_user="$DB_APP_USER" -v readonly_user="$DB_READONLY_USER" -f -' < db/tests/verify_security.sql
```

It must end with `ALL CHECKS PASSED`.

## 4. Operate

| Task | Command |
|---|---|
| Logs (JSON, one line per event) | `docker compose logs -f web` |
| Update to a new version | `git pull && docker compose up -d --build` |
| Back up and restore | Follow [the test-database backup/restore procedure](phase2-operations.md#postgresql-backup-and-restore); never restore over production as a test. |
| Run the evals against production data | `docker compose run --rm web python -m evals.run --llm claude --limit 5` (the image doesn't contain `evals/`; mount it with `-v ./evals:/app/evals:ro`) |

Schedule the backup command with cron and copy dumps off the server.

### Rotating secrets
- **`FLASK_SECRET_KEY`:** change it and `docker compose up -d`. Everyone is logged out.
- **Database role passwords:** the init scripts only run on an empty volume. To change a role's
  password, re-run `db/roles.sql` with the new value (it's idempotent), update `.env`, then restart:

```bash
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v app_user="$DB_APP_USER" -v app_password="NEW" -v readonly_user="$DB_READONLY_USER" -v readonly_password="NEW2" -f -' < db/roles.sql
```

### Nightly summary refresh
`data.load` fills the summary tables. On a server with live orders, rebuild the last few
complete days every night (as the owner role), e.g. with cron on the host:

```bash
docker compose run --rm seed python -m data.refresh_rollups --days 3
```

Questions about today always use the `orders` table, so a missed night only makes older
questions a little slower, never wrong.

### Streaming through a proxy
The chat page streams progress from `POST /api/chat/stream` (server-sent events). The bundled
Caddyfile already skips compression for that path and flushes immediately. Behind another
proxy, turn off response buffering and compression for `/api/chat/stream` (nginx honours the
`X-Accel-Buffering: no` header the app sends). If progress still arrives all at once, the
answers are still correct; only the live step labels are lost.

### Scaling notes
- Each gunicorn worker has its own connection pools: keep `WEB_CONCURRENCY × DB_POOL_MAX_SIZE ≤ 20`,
  the per-role `CONNECTION LIMIT` in `db/roles.sql`. Raise both together if needed.
- The chat and login rate limiters keep their counts in Postgres (`app.rate_limit_events`,
  migration `002`), so `CHAT_REQUESTS_PER_MINUTE` holds across all workers and servers that share
  the database. If the database is unreachable they fall back to per-worker limits and log a warning.
- `SQL_STATEMENT_TIMEOUT_MS=5000` is tight right after a restart, while the database cache is
  cold (seen once in the evals). Consider 10000 on small servers.

## Managed PostgreSQL instead of the `db` container

This works if the service allows custom roles and row-level security (AWS RDS, Cloud SQL, Azure
Flexible Server and Supabase all do):
1. Run `db/schema.sql`, then `db/roles.sql`, as the admin user (see `db/README.md`).
2. Point `POSTGRES_HOST` at the managed instance, and remove the `db` service and `depends_on`.
3. `db/tests/verify_security.sql` uses `SET ROLE`. On services where the admin isn't a superuser,
   grant the admin membership in both app roles first.

## What was verified before shipping (Phase 10)

- **Database init**, without Docker: on a fresh database, `01-schema.sql` then `02-roles.sh`
  (sourced, as the Postgres image does) ran cleanly, and all 21 security checks passed.
- **The seed job's command chain** (generate, load, seed accounts, integrity checks) ran on that
  database: 15/15 checks.
- **The production entry point** (`pizzapulse.wsgi`, JSON logs, `/health`, proxy headers) was tested.
- **Not yet verified:** building the image and running the stack with Docker itself, because Docker
  isn't installed on the development machine. Run steps 3–4 on a machine with Docker before
  relying on it.
