# 🍕 PizzaPulse

A Text-to-SQL chatbot for Domino's store managers. Ask questions in plain English —
*"How many pizzas were ordered in Banjara Hills last week?"* — and PizzaPulse writes
the SQL, runs it safely on a read-only PostgreSQL database, and explains the answer
in simple language.

## Stack
PostgreSQL · Flask (API + web UI) · LangGraph · Claude API · Docker

## How it works
1. Manager asks a question in the web UI.
2. A LangGraph agent turns it into SQL using a semantic layer (schema descriptions, metric definitions, examples).
3. The SQL is validated (SELECT-only, limits, store scope) and executed with a read-only role.
4. Claude explains the result in plain English — no customer PII is ever sent to the LLM.

## Project structure
```
pizzapulse/
├── src/      # application code
├── data/     # synthetic data generation
├── db/       # schema, roles, seeds
├── tests/    # pytest tests
├── evals/    # accuracy & safety evals
└── docs/     # architecture & decisions
```

## Setup

```bash
cp .env.example .env          # fill in your values
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

1. Create the schema and roles: [`db/README.md`](db/README.md)
2. Generate, load and check the data: [`data/README.md`](data/README.md)
3. Create the demo manager accounts (password = `DEMO_MANAGER_PASSWORD` in `.env`):

```bash
python -m data.seed_managers
```

4. Start the web app and open http://127.0.0.1:5000:

```bash
python run.py
```

| Demo account | Sees |
|---|---|
| `banjara.manager` | Banjara Hills |
| `gachibowli.manager` | Gachibowli |
| `area.west` | Banjara Hills, Jubilee Hills, Gachibowli, Hitech City, Madhapur, Kokapet |
| `area.east` | Kukatpally, Secunderabad, Ameerpet, Dilsukhnagar |
| `admin` | no store data; approves sign-ups at `/admin/approvals` |

**Accounts.** Anyone can request an account at `/signup` (name, username, password, the stores they manage). The account stays *pending* and sees no data until an admin approves it on the Approvals page, where they can also adjust which stores it gets. Signed-in users can change their password from the top bar. Passwords are stored only as salted hashes.

**AI vs demo mode.** With `LLM_MODE=claude` (and `ANTHROPIC_API_KEY` set) questions are answered by
Claude. SQL is written by `CLAUDE_MODEL`; the lighter understand/explain steps use
`CLAUDE_MODEL_FAST` when it is set. With `LLM_MODE=demo` no API calls are made: each question reuses the closest built-in
example query, run for real on your data. The chat header shows a "Demo mode" label, each such
answer carries a "Demo answer" badge, and the API response carries `demo_mode: true`.

5. Run the tests and checks (CI runs the same on every push: `.github/workflows/ci.yml`):

```bash
pytest --cov
```

```bash
ruff check . && black --check . && mypy
```

Install the git hooks once so these run on every commit:

```bash
pre-commit install
```

Integration tests run when the `TEST_*_DATABASE_URL` variables are set; otherwise they are skipped.

| Variable | Points at | Notes |
|---|---|---|
| `TEST_READONLY_DATABASE_URL` | the loaded database, as `pizzapulse_readonly` | read-only checks |
| `TEST_APP_DATABASE_URL` | the loaded database, as `pizzapulse_app` | account tests (clean up after themselves) |
| `TEST_DATABASE_URL` | the loaded database, as the owner | removes the account tests' `it_*` users |
| `TEST_SCRATCH_DATABASE_URL` | a **separate, empty** database with only `db/schema.sql` applied | data-load tests **wipe it** |

The data-load tests refuse to run if `TEST_SCRATCH_DATABASE_URL` is the app's database (from
`POSTGRES_*`), any other `TEST_*` database, or any database with user accounts in it, because
reloading data deletes every account's store access. Create the scratch database once:

```bash
createdb pizzapulse_scratch && psql -d pizzapulse_scratch -f db/schema.sql
```

## Run with Docker

The image installs dependencies from `requirements.lock` (every package pinned and hash-checked).
After changing `requirements.txt`, regenerate it with the command at the top of the `Dockerfile`.

```bash
cp .env.example .env          # set passwords, FLASK_SECRET_KEY, ANTHROPIC_API_KEY
docker compose up -d --build
docker compose --profile seed run --rm seed
```

The web app and scheduled report worker start together. The worker checks for due schedules every
`SCHEDULER_POLL_SECONDS` (default 60 seconds).

To run the app and scheduler directly on Windows without Docker, including restart-on-exit task
setup, see [Phase 2 operations](docs/phase2-operations.md#run-on-windows-without-docker).

The app is then at http://127.0.0.1:8000. For a public server with HTTPS, follow
[`docs/deployment.md`](docs/deployment.md).

Each answer can be downloaded as CSV, comes with 2-3 suggested follow-up questions and a
"Compare with the previous period" button, and can be saved for one-click reuse. The clock
button opens saved questions and past conversations (questions and short answers; result rows
are never stored), and any past conversation can be continued.

While an answer is being worked out, the chat shows the step in progress ("Writing the
SQL…", "Running it on your stores' data…"), streamed from `POST /api/chat/stream`.

Common totals (per store and day, hour, or menu item) are answered from pre-computed
summary tables with the same per-store access rules, and repeated questions are served from a
60-second result cache ([ADR-0011](docs/adr/0011-summary-tables-and-result-cache.md)).

Admins get a **Semantic layer** page (`/admin/semantic`): a live check that `tables.yaml`
matches the database, a read-only view of metrics, tables and rules, and store nicknames they
can add or remove ([ADR-0012](docs/adr/0012-semantic-admin-and-drift-check.md)). The same check
runs from the command line:

```bash
python -m pizzapulse.semantic.drift --draft new_tables.yaml
```

## API and AI assistants (MCP)

Create a personal token on **API tokens** (account menu). It works with the token-only API,
described at `/api/v1/openapi.json`:

```bash
curl -s -H "Authorization: Bearer $PIZZAPULSE_TOKEN" -H "Content-Type: application/json"   -d '{"question": "How many pizzas did we sell last week?"}' http://127.0.0.1:5000/api/v1/ask
```

To let Claude Desktop (or another MCP client) ask PizzaPulse, install the optional MCP server
(`pip install -r requirements-mcp.txt`) and add it to the client's MCP config:

```json
{
  "mcpServers": {
    "pizzapulse": {
      "command": "python",
      "args": ["-m", "pizzapulse.mcp_server"],
      "env": {
        "PYTHONPATH": "/path/to/pizzapulse/src",
        "PIZZAPULSE_URL": "https://pizzapulse.example.com",
        "PIZZAPULSE_TOKEN": "ppat_..."
      }
    }
  }
}
```

The assistant gets two read-only tools (`ask_pizzapulse`, `list_my_stores`) with exactly your
stores and limits; revoking the token cuts it off. See
[ADR-0013](docs/adr/0013-api-tokens-and-mcp-server.md).

## Learning from feedback

Managers can mark each answer 👍 or 👎. A 👍 proposes the question and its SQL as a new
few-shot example; an admin reviews it at `/admin/examples`, and approved examples are used for
similar questions from then on. With `EMBEDDINGS_PROVIDER=voyage` (and `VOYAGE_API_KEY`),
examples are matched by meaning (Voyage embeddings in pgvector) as well as by keywords.
👎 answers can be exported as candidate eval cases:

```bash
python -m evals.feedback_export --days 30
```

See [ADR-0010](docs/adr/0010-learned-examples-and-embeddings.md).

## Evaluation

```bash
python -m evals.run --llm claude --reps 2 --save-report
```

See [`evals/README.md`](evals/README.md) and the baseline in
[`evals/reports/BASELINE.md`](evals/reports/BASELINE.md).

## Status
See [`plan.md`](plan.md) for progress and [`CLAUDE.md`](CLAUDE.md) for project rules.
