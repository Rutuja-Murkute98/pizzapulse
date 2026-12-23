# PizzaPulse

PizzaPulse lets store managers ask questions about pizza sales in plain language and inspect the PostgreSQL queries behind the answers.

**[Open the live demo](https://pizzapulse-demo.onrender.com/)** · [Request an account](https://pizzapulse-demo.onrender.com/signup)

The demo uses synthetic data. An admin must approve your account before you can ask questions. After a period of inactivity, allow about a minute for the first page to load.

[![CI](https://github.com/Rutuja-Murkute98/pizzapulse/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Rutuja-Murkute98/pizzapulse/actions/workflows/ci.yml)

## About

Store managers often need sales and order insights without writing SQL. PizzaPulse gives them a chat interface for exploring the stores they manage. It shows the query and results so managers can inspect the answer.

## Features

- Ask questions about orders, sales, pizzas and deliveries.
- View result tables, charts and SQL, and download results as CSV.
- Save questions, review chat history and give answer feedback.
- Schedule reports and threshold alerts delivered to an in-app inbox.
- Manage account approvals and store access. A token-based API and optional MCP server are also available.

## Architecture

```mermaid
flowchart LR
    U[Store manager] --> W[Flask web app]
    W --> A[Authentication and store scope]
    A --> G[LangGraph agent]
    G --> C[Semantic catalog and demo or live models]
    G --> V[SQL validation]
    V --> D[Read-only PostgreSQL with row-level security]
    D --> G
    G --> W
```

The app checks the manager’s store access, then the agent resolves the question and prepares SQL using the semantic catalog. The validator checks the SQL before a read-only connection executes it. The agent masks and summarizes the results for the chat interface. Demo mode uses built-in examples in place of model calls.

## Tech stack

| Component | Technology |
|---|---|
| Application | Python, Flask |
| Agent and SQL | LangGraph, SQLGlot |
| Database | PostgreSQL, pgvector |
| Testing and checks | Playwright, pytest, Ruff, Black, mypy, GitHub Actions |

## Safety

- SQLGlot validates queries and limits the permitted SQL operations.
- The executor uses a read-only transaction, a restricted database role, timeouts and row limits.
- Store scope comes from the signed-in account and PostgreSQL row-level security enforces it.
- Personal data is separated into a restricted schema. The app redacts common personal details from questions and masks results before model use.

## Project structure

```text
src/pizzapulse/  Application, agent, SQL safety and reporting
data/           Synthetic data generation and loading
db/             Schema, roles, migrations and security checks
tests/          Automated tests
evals/          Answer quality and safety evaluations
docs/           Architecture and operations guides
scripts/        Local operations scripts
```

## Run locally

These Bash commands require Python 3.11 or newer, PostgreSQL 15 or newer with pgvector, and PostgreSQL command-line tools. Use a new, empty local database and dedicated roles.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
```

Edit the local `.env` with your database and role settings. Set `LLM_MODE=demo`, `EMBEDDINGS_PROVIDER=none`, a random `FLASK_SECRET_KEY` of at least 32 characters and a local `DEMO_MANAGER_PASSWORD` of at least 12 characters. Keep the file private. No API key is needed for demo mode.

For live SQL using the free providers, set `LLM_MODE=free` and keep `EMBEDDINGS_PROVIDER=none`.
Configure at least one of the three keys in the ignored local `.env`. Use synthetic data only.
See [free-provider setup and evaluation](evals/README.md#free-provider-evaluation) for
model selection, caps, and resuming a run. See the [native free deployment guide](docs/free-deployment.md) and [Phase 3 verification](docs/phase3-results.md).

For a fresh database, load your local settings and run the following as the database owner. The role script updates the roles you name, so use dedicated local demo roles.

```bash
set -a
source .env
set +a
export PGHOST="$POSTGRES_HOST" PGPORT="$POSTGRES_PORT" PGUSER="$POSTGRES_USER" PGPASSWORD="$POSTGRES_PASSWORD"
createdb "$POSTGRES_DB"
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -f db/schema.sql
psql -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" \
  -v app_user="$DB_APP_USER" -v app_password="$DB_APP_PASSWORD" \
  -v readonly_user="$DB_READONLY_USER" -v readonly_password="$DB_READONLY_PASSWORD" \
  -v statement_timeout_ms="$SQL_STATEMENT_TIMEOUT_MS" -f db/roles.sql
unset PGPASSWORD PGUSER
```

For an existing database, follow the migration instructions in the [database setup guide](db/README.md) first.

```bash
python -m data.generate --scale 0.1
python -m data.load
python -m data.sanity --integrity-only
python -m data.seed_managers
python run.py
```

Open <http://127.0.0.1:5000> and sign in as `banjara.manager` with your configured demo password. Try “How many pizzas were ordered in Banjara Hills last week?”

For scheduled reports, start the worker in a second terminal with the same virtual environment and app settings loaded. See the [local operations guide](docs/phase2-operations.md#run-on-windows-without-docker) for Windows setup.

```bash
set -a
source .env
set +a
PYTHONPATH=src python -m pizzapulse.scheduler
```

## Testing and results

```bash
ruff check .
black --check .
mypy
python -m playwright install chromium
pytest --cov
```

Integration tests require separate `TEST_*_DATABASE_URL` settings. The scratch database must be disposable because data-load tests can clear it. The [CI workflow](.github/workflows/ci.yml) shows the isolated setup and runs tests on Python 3.11 and 3.13.

## What the measurements show

- The [Phase 2 live run](evals/reports/FREE-LLM.md) scored **54/60** on accuracy and **26/26** on safety with synthetic data. Median times including pacing were 18.63 s and 5.71 s respectively. Groq handled the successful run.
- With Groq disabled, the [Phase 3 SQL fallback test](docs/phase3-results.md) answered eight questions and got **7/10** correct. Accuracy was lower on this small sample. A separate end-to-end recovery attempt hit rate limits and timeouts.
- [Phase 4 results by model](docs/phase4-results.md) separate the original 60 from 20 new held-out questions. The batched SQL scores measure one part of the app. Of the six original misses, four passed on the first end-to-end check. The remaining two passed on targeted retries.
- History masks common contact details, contextual names, addresses and identifiers. It can miss personal data. Use synthetic inputs only.

## Live verification

We tested [commit `4c1af19`](https://github.com/Rutuja-Murkute98/pizzapulse/commit/4c1af19) on Render with Neon PostgreSQL. The [app](https://pizzapulse-demo.onrender.com/live) and [database health check](https://pizzapulse-demo.onrender.com/health) each returned HTTP 200 on three consecutive checks.

In one Playwright session, an approved manager asked **“Show me daily revenue for October 2026.”** The response took **8.23 seconds** and used **3 provider attempts**.

| Check | Observed result |
| --- | --- |
| Account access | The signup form listed 10 stores and rejected an empty submission. The manager stayed signed in after reload. After logout, opening chat redirected to login. |
| Answer and chart | The SQL was visible. The table covered all 31 days. The chart rendered at desktop and mobile widths without horizontal page scrolling. |
| CSV and history | The downloaded CSV matched all 31 rows and both columns of the response. The question and answer reopened from history after reload. |
| Threshold alert | The test alert survived a reload and was then deleted. |

This single run checked the user journey. It did not independently verify revenue totals, measure typical latency or test scheduled alert delivery.

## Free-tier limits

- **Hosting.** [Render Free](https://render.com/docs/free) sleeps after 15 idle minutes. [Neon Free](https://neon.com/pricing) also scales down when idle and limits monthly compute and database storage. Check the project dashboard before loading more data.
- **AI budget.** The web app and scheduler share a limit of 40 provider attempts per rolling 24 hours. One question can use several attempts. Provider quotas may stop requests sooner.
- **Fallback accuracy.** With Groq disabled, the small SQL fallback test scored 7/10, lower than the 54/60 primary run. The question sets differed, so these scores are not a head-to-head comparison.
- **Scheduled delivery.** Reports and alerts depend on a separate Windows scheduler. If the laptop is asleep or offline, delivery can be delayed.
- **Dependency risk.** The [Phase 4 audit](docs/phase4-results.md#audit) flagged four advisories in the pinned `orjson` 3.13.0. Use synthetic data only and recheck the dependency before expanding access.

See the [deployment guide](docs/free-deployment.md) and [live verification checklist](docs/live-checklist.md) to reproduce the setup.

## Demo screenshots

These use synthetic data and built-in examples. See the [manager demo script](docs/manager-demo.md).

<table>
  <tr>
    <td align="center"><a href="docs/assets/orders-demo.png"><img src="docs/assets/orders-thumb.png" width="260" alt="Synthetic pizza count question and result"></a><br>Pizza count</td>
    <td align="center"><a href="docs/assets/pizzas-demo.png"><img src="docs/assets/pizzas-thumb.png" width="260" alt="Synthetic top-five pizza chart"></a><br>Top pizzas</td>
    <td align="center"><a href="docs/assets/sql-demo.png"><img src="docs/assets/sql-thumb.png" width="260" alt="SQL for the synthetic pizza count"></a><br>SQL inspection</td>
  </tr>
</table>

*Demo mode with synthetic data. Click a screenshot for the full image.*
