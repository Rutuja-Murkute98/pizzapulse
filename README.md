# PizzaPulse

PizzaPulse is a local analytics chatbot that answers store managers’ questions about pizza sales using PostgreSQL.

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
    G --> C[Semantic catalog and demo or Claude model]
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
| Testing and checks | pytest, Ruff, Black, mypy, GitHub Actions |
| Container build | Docker |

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
pytest --cov
```

Integration tests require separate `TEST_*_DATABASE_URL` settings. The scratch database must be disposable because data-load tests can clear it. The [CI workflow](.github/workflows/ci.yml) shows the isolated setup and runs tests on Python 3.11 and 3.13, plus a Docker build.

## Limitations

The screenshots use synthetic data in demo mode. Demo mode selects built-in example queries and can choose an imperfect match. The project is not deployed. Live Claude responses, staging, full Docker runtime, reboot recovery and automatic retention remain unverified.

## Results

<table>
  <tr>
    <td align="center"><a href="docs/assets/orders-demo.png"><img src="docs/assets/orders-thumb.png" width="260" alt="Synthetic pizza count question and result"></a><br>Pizza count</td>
    <td align="center"><a href="docs/assets/pizzas-demo.png"><img src="docs/assets/pizzas-thumb.png" width="260" alt="Synthetic top-five pizza chart"></a><br>Top pizzas</td>
    <td align="center"><a href="docs/assets/sql-demo.png"><img src="docs/assets/sql-thumb.png" width="260" alt="SQL for the synthetic pizza count"></a><br>SQL inspection</td>
  </tr>
</table>

*Demo mode with synthetic data. Click a screenshot for the full image.*
