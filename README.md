# PizzaPulse

**Store analytics in plain English.** PizzaPulse turns questions about pizza sales into
store-scoped, read-only SQL and presents the results in a Flask chat interface.

Runs locally in **demo mode with synthetic data**. There is no public deployment.
Demo mode uses built-in example queries and makes no model API calls. It can select an
imperfect example for unfamiliar questions, so inspect the SQL and results.

[![CI](https://github.com/Rutuja-Murkute98/pizzapulse/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Rutuja-Murkute98/pizzapulse/actions/workflows/ci.yml)

## See it in action

<img src="docs/assets/demo-mode.gif" width="600" alt="15-second local demo showing a question, its result, SQL and a pizza ranking">

*Demo mode · synthetic data · 15-second walkthrough.*

### Results

<table>
  <tr>
    <td align="center">
      <a href="docs/assets/orders-demo.png"><img src="docs/assets/orders-thumb.png" width="260" alt="Synthetic pizza count question and result"></a><br>
      Pizza count
    </td>
    <td align="center">
      <a href="docs/assets/pizzas-demo.png"><img src="docs/assets/pizzas-thumb.png" width="260" alt="Synthetic top-five pizza chart"></a><br>
      Top pizzas
    </td>
    <td align="center">
      <a href="docs/assets/sql-demo.png"><img src="docs/assets/sql-thumb.png" width="260" alt="SQL for the synthetic pizza count"></a><br>
      SQL inspection
    </td>
  </tr>
</table>

*Demo mode · synthetic data. Click a screenshot to view it at full size.*

## Features

- Store-scoped analytics with PostgreSQL row-level security and separate database roles
- SQL validation, query timeouts, row limits and a read-only execution path
- Result tables, charts, CSV downloads and visible SQL
- Scheduled reports, threshold alerts and an in-app inbox
- Account approval, saved questions, feedback and a token-based API with optional MCP tools
- Automated linting, type checks, security checks and unit/integration tests

## Stack

Python · Flask · LangGraph · PostgreSQL · SQLGlot · pytest · Docker

Claude integration is optional. Live Claude responses remain unverified. The Docker image
build and non-root import check pass in CI. Running the full app in Docker remains unverified.

## Architecture

```mermaid
flowchart LR
    U[Store manager] --> W[Flask web app]
    W --> A[Authentication and store scope]
    A --> G[LangGraph agent]
    G --> S[Semantic catalog and demo or Claude]
    G --> V[SQL validation]
    V --> R[Read-only PostgreSQL with RLS]
    R --> G
    G --> W
    T[Scheduler] --> G
    T --> I[App database and inbox]
    W --> I
```

See the [architecture guide](docs/architecture.md) and
[decision records](docs/adr/README.md) for details.

## Run locally

Requirements include Python 3.11 or newer and PostgreSQL 15 or newer with pgvector.
Use a **new local demo database**. The schema and role scripts require an administrator
for setup. Use separate app and read-only roles for normal operation.

On Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

On macOS or Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
```

Edit the local `.env` for your new database and roles. Set `LLM_MODE=demo` and
`EMBEDDINGS_PROVIDER=none`, and set a random `FLASK_SECRET_KEY` of at least 32 characters.
Set `DEMO_MANAGER_PASSWORD` to a local password of at least 12 characters. No API key is
needed. Keep `.env` private.

1. Create the database and apply the schema and role grants using the
   [database setup guide](db/README.md). Role setup changes the named roles, so use dedicated
   local demo role names.
2. Generate and load synthetic data into the new database, then create demo accounts.

```bash
python -m data.generate --scale 0.1
python -m data.load
python -m data.sanity --integrity-only
python -m data.seed_managers
```

3. Start the app with `python run.py` and open <http://127.0.0.1:5000>.
   Sign in as `banjara.manager` using your locally configured demo password.
4. To run scheduled reports, start `python -m pizzapulse.scheduler` in a second terminal
   with `src` on `PYTHONPATH`. See the [Windows operations guide](docs/phase2-operations.md#run-on-windows-without-docker)
   for the local launcher and restart setup.

Try **How many pizzas were ordered in Banjara Hills last week?** or
**What were the top 5 pizzas last month?** Results depend on the generated date range.

## Tests and further reading

```bash
ruff check .
black --check .
mypy
pytest --cov
```

Integration tests require separate `TEST_*` database URLs. See the
[CI workflow](.github/workflows/ci.yml) for isolated database setup.
The scratch database is disposable and data-load tests can clear it.

- [Synthetic data guide](data/README.md)
- [Agent flow](docs/agent-graph.md) and [SQL safety](docs/safe-db-layer.md)
- [API and MCP decision record](docs/adr/0013-api-tokens-and-mcp-server.md)
- [Evaluation guide](evals/README.md) and [production-readiness checks](docs/production-readiness-phase3.md)

Live Claude, staging, full Docker runtime, reboot recovery and automatic data retention
remain unverified.
