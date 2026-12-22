# Native free deployment for a synthetic demo

**Recommendation** Use one Render Free web service and one Neon Free PostgreSQL 16 project in nearby regions. Run the scheduler from Windows Task Scheduler on an existing computer. This keeps the app and database separate, supports pgvector and avoids paid worker hours. Free hosting has no uptime guarantee. Use synthetic questions and data only. The hosted service is still unverified.

## Free plan comparison

Checked for this release. Read the linked limits again before creating resources. Select free plans, leave payment methods off and decline paid upgrades.

| Service | Relevant limits and idle behaviour |
|---|---|
| [Render](https://render.com/docs/free) | 750 free instance hours per workspace per month. Web sleeps after 15 idle minutes and startup can take about a minute. Local storage is ephemeral. Its own free Postgres expires after 30 days. |
| [Neon](https://neon.com/pricing) | 100 CU-hours and 1 GB per project on the pricing page. [Idle compute](https://neon.com/faqs) sleeps after five minutes and wakes on demand. No fixed project expiry for inactivity. Supports [pgvector](https://neon.com/docs/extensions/pgvector). Confirm the allowance in your dashboard. |
| [Railway](https://docs.railway.com/pricing/free-plan) | $5 trial ends on exhaustion or after 30 days. Switch to Free and redeploy for $5 monthly usage. Services sleep after 5–10 minutes without outbound traffic. One 0.5 GB volume. |
| [Fly.io](https://docs.fly.io/about/free-plan) | The cardless $1 allowance expires after seven days and machines stop after five minutes. The ongoing $5 monthly allowance requires a card. |
| [Supabase](https://supabase.com/pricing) | 500 MB per free database, two active free projects. An inactive project can pause after a week. |

## 1. Publish and check CI

From the repository root in PowerShell, confirm that the working tree has no unexpected tracked edits. Leave untracked personal scripts alone.

```powershell
git fetch origin
git log --oneline origin/main..main
git merge-base --is-ancestor origin/main main
if ($LASTEXITCODE) { throw "Remote main moved. Merge and retest before publishing." }
git merge-base --is-ancestor main feat/polish
if ($LASTEXITCODE) { throw "Check branch ancestry before publishing." }
git push -u origin feat/polish
```

On GitHub choose **Pull requests → New pull request**, base `main`, compare `feat/polish`. This includes the two local main merges and the native CI workflow. Avoid pushing the intermediate main revision separately because it still has the old container CI job. Do not force-push. In [Actions](https://github.com/Rutuja-Murkute98/pizzapulse/actions) select **CI**, open the exact commit, then inspect **lint**, **test (3.11)** and **test (3.13)**. Confirm SQL security checks, integration tests and coverage. Merge the release PR only after these pass. Choose **Create a merge commit** to preserve ancestry. Check CI on merged main too. Then run `git switch main` and `git pull --ff-only origin main`. If Actions are disabled, use **Settings → Actions → General** to allow the workflow. Stay within the private repository's included minutes and set a zero overage budget.

## 2. Prepare the database

1. Open [Neon](https://console.neon.tech/), sign in, choose **New project**, select **Free**, name it `pizzapulse-demo`, choose PostgreSQL 16 and the closest region to Render. Use a fresh empty database in a dedicated project.
2. Select **Connect**, choose the owner role and database, switch **Connection pooling** off. Record the direct hostname, database, role and password separately in your password manager. Use SQL-created app roles below. Console-created roles can have elevated privileges. Leave vector uninstalled so the schema can install it into `app`.
3. On your machine open PowerShell 7 in the checkout. Use a recent PostgreSQL 16 client with system CA support. Run this in a new terminal, keeping owner access local. For each secret prompt paste the raw value, not a URL-encoded string. Create two different long random passwords in your password manager.

```powershell
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true  # PowerShell 7.3+
$env:Path = "C:\Program Files\PostgreSQL\16\bin;$env:Path"
$env:PYTHONPATH = "src;."
# If needed, create the local environment first with python -m venv .venv
.\.venv\Scripts\Activate.ps1
$env:PGHOST = Read-Host "Direct Neon hostname"
$env:PGDATABASE = Read-Host "Empty demo database"
$env:PGUSER = Read-Host "Owner role"
$env:PGPASSWORD = Read-Host "Owner password" -MaskInput
$env:PGPORT = "5432"
$env:PGSSLMODE = "verify-full"
$env:PGSSLROOTCERT = "system"
$env:POSTGRES_HOST = $env:PGHOST
$env:POSTGRES_PORT = $env:PGPORT
$env:POSTGRES_DB = $env:PGDATABASE
$env:POSTGRES_USER = $env:PGUSER
$env:POSTGRES_PASSWORD = $env:PGPASSWORD
$env:DB_APP_USER = "pp_web"
$env:DB_READONLY_USER = "pp_reader"
$env:DB_APP_PASSWORD = Read-Host "New web password" -MaskInput
$env:DB_READONLY_PASSWORD = Read-Host "New reader password" -MaskInput
psql -X -v ON_ERROR_STOP=1 -c "SELECT current_database(), current_user, to_regnamespace('analytics');"
```

Check the target before continuing. If analytics exists, take a backup and skip `schema.sql`. For an empty project run the following. Reapply the migration loop and role script after schema changes. Stop on any error. Keep the role names fixed. The role script changes those role passwords.

```powershell
psql -X -v ON_ERROR_STOP=1 -f db/schema.sql
Get-ChildItem db/migrations/*.sql | Sort-Object Name | ForEach-Object {
  psql -X -v ON_ERROR_STOP=1 -f $_.FullName
}
psql -X -v ON_ERROR_STOP=1 -f db/managed_roles.sql
psql -X -v ON_ERROR_STOP=1 -c "SELECT extversion,extnamespace::regnamespace FROM pg_extension WHERE extname='vector';"
psql -X -v ON_ERROR_STOP=1 -v app_user=pp_web -v readonly_user=pp_reader -f db/tests/verify_security.sql
```

Expect vector in `app` and passing security notices. The last transactional check uses SET ROLE. If the managed owner cannot assume both new roles, use an authorized owner with SET rights on the two restricted roles. Do not grant elevated rights to either runtime role. Do not publish until the checks pass.

### Load synthetic data once

Use the installed project dependencies (`python -m pip install -r requirements.txt` in a new pip environment). Keep the output in the ignored instance directory. Avoid replacing a populated database.

```powershell
python -m data.generate --scale 0.1 --days 365 --out instance/demo-fixture
python -m data.load --dir instance/demo-fixture
python -m data.sanity --integrity-only
psql -X -c "SELECT count(*) FROM analytics.orders; SELECT pg_size_pretty(pg_database_size(current_database()));"
python -m data.create_admin --username demo.owner --database $env:POSTGRES_DB
```

Store the admin password privately. Avoid seeding shared demo passwords on a public site. Close the setup terminal when done. Check Neon **Usage** weekly. Keep at least 20% headroom on storage and compute. At 80%, pause scheduled work, back up and use a smaller fresh synthetic dataset. Avoid large vector indexes and unbounded chat history. The local synthetic source measured about 81 MB. Its size does not predict hosted usage exactly.

## 3. Deploy the web service

1. Visit [Render](https://dashboard.render.com/), choose **New → Web Service → Git Provider → GitHub**, authorize only this repository and choose `Rutuja-Murkute98/pizzapulse`. Select merged `main` and leave Root Directory empty. Use a unique name, **Python 3**, a region near Neon and **Free**. Keep automatic deploys off until CI passes. No disk or worker is required.
2. Set **Build Command** to `python -m pip install --require-hashes -r requirements.lock`. To enable Sentry append ` && python -m pip install -r requirements-monitoring.txt`. The runtime audit still flags four advisories in orjson 3.13.0. Review [the latest audit](phase4-results.md#audit) before any exposure to untrusted users.
3. Set **Start Command** to `gunicorn -c gunicorn.conf.py pizzapulse.wsgi:app`. Set **Health Check Path** to `/live`. Render supplies PORT. The liveness probe avoids waking the DB just to check the web process.
4. In **Environment → Add Environment Variable**, add these values. Replace every angle-bracket placeholder. Set PUBLIC_HOST to the actual service hostname shown by Render. If it differs from the proposed name, correct it under Environment and redeploy. Generate a unique 48-byte secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"` in a private terminal. Keep it stable across restarts.

```dotenv
PYTHON_VERSION=3.13.7
PYTHONPATH=src:.
PUBLIC_HOST=<service-name>.onrender.com
FLASK_SECRET_KEY=<fresh random secret>
FLASK_DEBUG=0
SESSION_COOKIE_SECURE=true
TRUST_PROXY_HOPS=1
WEB_CONCURRENCY=1
GUNICORN_THREADS=3
GUNICORN_TIMEOUT=240
LOG_LEVEL=INFO
LOG_FORMAT=json
POSTGRES_HOST=<direct Neon hostname>
POSTGRES_PORT=5432
POSTGRES_DB=<database>
PGSSLMODE=verify-full
PGSSLROOTCERT=system
DB_APP_USER=pp_web
DB_APP_PASSWORD=<web password>
DB_READONLY_USER=pp_reader
DB_READONLY_PASSWORD=<reader password>
DB_POOL_MIN_SIZE=0
DB_POOL_MAX_SIZE=3
DB_POOL_TIMEOUT_S=30
SQL_STATEMENT_TIMEOUT_MS=5000
CHAT_REQUESTS_PER_MINUTE=3
LLM_MODE=free
EMBEDDINGS_PROVIDER=none
LLM_POSTGRES_BUDGET=true
LLM_DAILY_REQUEST_CAP=40
LLM_MAX_RETRIES=2
LLM_COOLDOWN_SECONDS=60
LLM_REQUEST_TIMEOUT_SECONDS=45
LLM_PROVIDER_ORDER=groq,openrouter,gemini
GROQ_MODEL=qwen/qwen3.8-27b,openai/gpt-oss-20b,openai/gpt-oss-120b
OPENROUTER_MODELS=nvidia/nemotron-3.5-super-vl:free
GEMINI_MODEL=gemini-3.7-flash
GROQ_API_KEY=<free Groq key>
OPENROUTER_API_KEY=<free OpenRouter key>
GEMINI_API_KEY=<free AI Studio key>
```

5. Omit unused provider keys. Keep owner credentials, test URLs, backup files and billing-enabled keys off the host. Use free accounts with billing disabled. The 40-attempt rolling cap covers web and scheduler together on this database. A single question may need several calls. The local SQLite evaluation ledger is separate. Allow existing usage to expire before reusing the same keys. No app counter can see other services using them.
6. Click **Create Web Service**. Watch **Logs** for worker startup. Visit `https://<service-name>.onrender.com/live` then `/health`. Expect 200 with status ok and database ok on the second endpoint. Allow up to a minute for a cold web start plus DB wake time. Retry health once after waking. A persistent 503 requires checking role passwords, TLS, hostname and Neon usage. Avoid periodic keep-alive requests.
   For Neon, both application roles enforce `verify-full`. When `PGSSLROOTCERT` is unset or `system`, the app uses the pinned certifi CA bundle. An explicit CA file takes precedence. Standalone PostgreSQL tools still use their own libpq settings.

7. Check HTTP redirects to HTTPS. Sign in as `demo.owner` in a private window. In another browser use `/signup` to create a synthetic store manager. Approve from `/admin/approvals`. Ask one question as that manager, verify scope and inspect the session cookie for Secure, HttpOnly and SameSite=Lax. Use **Manual Deploy → Restart service** and repeat health checks. Confirm the budget records persist with `SELECT count(*) FROM app.llm_attempts;` in the Neon SQL editor.
8. **DNS is optional.** The supplied HTTPS hostname costs nothing. For a subdomain you already own, open **Settings → Custom Domains → Add Custom Domain**. Enter e.g. `pizza.example.org`. At your DNS provider add a CNAME named `pizza` targeting the Render hostname without a scheme. In Render click **Verify**, wait for TLS issuance, update PUBLIC_HOST to the custom name, redeploy and recheck the health probe. Keep the onrender.com name if the free account does not include a custom domain. See [Render DNS](https://render.com/docs/configure-other-dns).

## 4. Run scheduled work without a hosted worker

Use the existing Windows machine with network access. This setup depends on that machine being awake. A missed run is picked up on the next successful poll. Stop other workers against the same database.

1. In the checkout create ignored `.env.scheduler` accessible only to your account. Copy the runtime DB, TLS, LLM and embedding fields from section 3. Omit PUBLIC_HOST, PYTHONPATH, the Flask secret, owner credentials and all test settings. Retain `LLM_POSTGRES_BUDGET=true`. Run `git check-ignore .env.scheduler`.
2. From the repository root test `.\.venv\Scripts\python.exe -m dotenv -f .env.scheduler run -- .\.venv\Scripts\python.exe -m pizzapulse.scheduler --once` after setting `$env:PYTHONPATH="src;."`. For unattended use add `PYTHONPATH=src;.` to the scheduler file.
3. Open **Task Scheduler → Create Task → General**. Name it PizzaPulse hourly. Choose your restricted account and **Run whether user is logged on or not**. Leave highest privileges off. Under **Triggers → New**, choose **Daily**, repeat every **1 hour** for **1 day**, enabled. Under **Actions → New → Start a program**, use the absolute path to `.venv\Scripts\python.exe`. Set **Start in** to the checkout folder. Set arguments to `-m dotenv -f .env.scheduler run -- .\.venv\Scripts\python.exe -m pizzapulse.scheduler --once`.
4. Under **Settings** enable starting after a missed schedule, retry on failure after 10 minutes and **Do not start a new instance**. Save. Create a test report in the app, wait until due and run the task twice. Verify one notification and a future next run. Hourly polling limits DB wake-ups. Monitor the task's Last Run Result and Neon compute usage.

## 5. Monitoring, backups and rollback

**Sentry** is optional. Leave SENTRY_DSN absent to disable it. For [Sentry Developer](https://sentry.io/pricing/) select the free account, **Projects → Create Project → Flask → Create**, then **Settings → Projects → project → Client Keys (DSN)**. Add only SENTRY_DSN as a secret in Render and use the optional build command. Redeploy. Confirm an intentional synthetic exception in a private test environment appears without request fields, SQL, locals or message contents. Never expose a public crash route. The filtering retains the exception class. Avoid paid tracing and overages.

**Backup** using the owner-only terminal from section 2. Store dumps encrypted and off the web service. Use a matching or newer PostgreSQL client. Run before schema changes and at least weekly while the demo is active. Quiesce writes for exact count comparisons.

```powershell
$dump = Join-Path $HOME ("pizzapulse-" + (Get-Date -Format yyyyMMdd-HHmmss) + ".dump")
pg_dump -Fc --no-owner --file $dump --dbname $env:PGDATABASE
pg_restore --list $dump | Select-Object -First 15
$check = "SELECT count(*) FROM analytics.orders; SELECT count(*) FROM app.managers; SELECT count(*) FROM pg_policies; SELECT extversion FROM pg_extension WHERE extname='vector';"
psql -X -v ON_ERROR_STOP=1 -c $check
$scratch = "restore_" + (Get-Date -Format yyyyMMddHHmmss)
createdb $scratch
pg_restore --single-transaction --exit-on-error --no-owner --dbname $scratch $dump
psql -X -v ON_ERROR_STOP=1 -d $scratch -c $check
psql -X -v ON_ERROR_STOP=1 -d $scratch -v app_user=pp_web -v readonly_user=pp_reader -f db/tests/verify_security.sql
```

Compare all counts and verify the security checks. Roles are cluster-wide and absent from pg_dump. Restore in the same isolated project with those roles present and sufficient free space. Remove only the uniquely named scratch database after verification in Neon **Databases**. For rollback, pause the task, redeploy the last green commit, or point POSTGRES_DB on both services at a verified restored copy. Retain the original until health, permissions, sign-in, a scoped question and a scheduled delivery pass.

**Reproduce local checks** with an isolated synthetic integration fixture. Use `python -m evals.fallback` for ten SQL-only cases or `python -m evals.fallback --end-to-end --limit 1` for a complete question. For local load tests install Locust in a separate environment. Run a local demo service on loopback, create a temporary API token from a synthetic manager, and execute the following in that Locust environment.

```powershell
$env:PP_LOAD_TOKEN = Read-Host "Temporary local token" -MaskInput
locust -f scripts/locustfile.py --headless --only-summary -H http://127.0.0.1:5000 -u 5 -r 2 -t 20s --stop-timeout 60
Remove-Item Env:PP_LOAD_TOKEN
```

Revoke the temporary token. One simulated user sends one question per process. All five read public endpoints. For the audit use `python -m pip_audit --no-deps --disable-pip -r requirements.lock` and repeat for `requirements-monitoring.txt`. This checks pinned distributions. Recheck dependencies in the final host build.

## Release verification

Use the [live checklist](live-checklist.md) after deploying. For a pending multi-store signup, run the following in the setup terminal before approval. Replace the example username with the synthetic signup. This changes the pending role only. Review the assigned stores before approval.

```powershell
python -m data.set_pending_manager_role demo.area --database $env:POSTGRES_DB --role area_manager
```
