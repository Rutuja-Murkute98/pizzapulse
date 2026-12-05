# PizzaPulse — Architecture

Status: **Proposed** (Phase 1). Decisions are recorded as ADRs in [`adr/`](adr/README.md);
the agent graph is detailed in [`agent-graph.md`](agent-graph.md).

## 1. Goal in one sentence
A store manager types a question in plain English; PizzaPulse answers it from the
sales database **without ever being able to change data, leak customer PII to the LLM,
or show another store's numbers**.

## 2. End-to-end flow

```
question → [auth + scope] → understand → resolve dates/stores → generate SQL
        → validate (sqlglot) → execute (read-only, RLS, timeout) → mask/cap rows
        → explain → answer + SQL + rows back to the UI
```

1. **Ask.** Manager is logged in (Flask session). Browser `POST /api/chat {question}`.
2. **Scope.** Flask looks up the manager's allowed `store_ids` server-side (never from the
   request body) and builds the agent's initial state. The question is scrubbed of
   obvious PII patterns (phones, emails) before it goes anywhere.
3. **Understand (LLM).** Claude classifies the question — *answerable*, *needs
   clarification*, or *out of scope* (write request, PII request, not about store data) —
   and extracts mentioned stores, date phrases and metrics.
4. **Resolve (code).** Store names/aliases → `store_id`s (must be inside the manager's
   scope). Date phrases → concrete IST date ranges (e.g. "last week" →
   `2026-11-09 ≤ d < 2026-11-16`). No LLM involved.
5. **Generate SQL (LLM).** Claude gets the curated semantic layer (business descriptions
   of non-PII tables/columns, metric definitions, few-shot examples) plus the resolved
   entities and returns `{sql, assumptions}` as structured output.
6. **Validate (code).** sqlglot parses the SQL: exactly one `SELECT` (CTEs ok), tables and
   functions on an **allowlist**, no system catalogs, `LIMIT` added/capped.
7. **Execute (code).** Runs on a pooled connection as `pizzapulse_readonly`, inside a
   `READ ONLY` transaction with `statement_timeout`, and with the manager's store ids set
   as a transaction-local setting that Postgres **row-level security** enforces.
8. **Repair loop.** If validation or execution fails, the sanitised error goes back to
   Claude to fix the SQL — up to `AGENT_MAX_RETRIES` attempts, then a friendly failure.
9. **Mask (code).** Any column flagged as PII is dropped (backstop — the role can't read
   PII anyway); rows sent to the explainer are capped (e.g. 50) with summary stats.
10. **Explain (LLM).** Claude writes a short plain-English answer from the question, the
    SQL's stated assumptions, and the masked rows.
11. **Respond.** JSON `{answer, sql, columns, rows, chart_hint, request_id}` → the UI
    renders the answer, a "Show SQL" toggle, a result table and an optional chart.

## 3. Architecture diagram

```mermaid
flowchart LR
    subgraph Browser
        UI["Chat page<br/>Jinja2 + static JS/CSS"]
    end

    subgraph Flask["Flask app (gunicorn)"]
        direction TB
        Routes["Routes<br/>/login · /chat · /api/chat · /health"]
        Auth["Auth & store scope<br/>(server-side session)"]
        Agent["LangGraph agent"]
        Sem["Semantic layer<br/>YAML: tables, metrics,<br/>aliases, examples"]
        Val["SQL validator<br/>(sqlglot allowlist)"]
        Exec["Safe executor<br/>pool · READ ONLY txn ·<br/>timeout · row cap"]
        Mask["PII mask & row cap"]
        Prompts["Prompt files"]
    end

    subgraph Postgres
        direction TB
        Analytics[("analytics tables<br/>RLS by store_id")]
        PII[("pii schema<br/>names, phones,<br/>emails, addresses")]
        AppSchema[("app schema<br/>managers, store access")]
    end

    Claude["Claude API<br/>(Anthropic SDK)"]

    UI -- "fetch /api/chat" --> Routes
    Routes --> Auth
    Auth -- "app role" --> AppSchema
    Routes --> Agent
    Agent --> Sem
    Agent --> Prompts
    Agent -- "understand / generate /<br/>repair / explain<br/>(no PII)" --> Claude
    Agent --> Val
    Val --> Exec
    Exec -- "readonly role" --> Analytics
    Exec -. "no GRANT" .-x PII
    Exec --> Mask
    Mask --> Agent
```

## 4. Components (where code will live)

| Component | Path (planned) | Phase | Responsibility |
|---|---|---|---|
| Config | `src/pizzapulse/config.py` | 4 | Load & validate env vars (`.env.example`) |
| DB layer | `src/pizzapulse/db/` | 4 | Connection pools, validator, executor, masking |
| Semantic layer | `src/pizzapulse/semantic/` | 5 | YAML catalog + loaders, date resolver, store matcher, example selector |
| Agent | `src/pizzapulse/agent/` | 6 | LangGraph state, nodes, graph, Claude client wrapper |
| Prompts | `src/pizzapulse/prompts/` | 6 | One file per LLM step (understand, generate, repair, explain) |
| Web | `src/pizzapulse/web/` | 7–8 | App factory, blueprints, templates, static assets |
| Schema & roles | `db/` | 2 | DDL, roles, grants, RLS policies |
| Data generator | `data/` | 3 | Synthetic Hyderabad data + loader |
| Evals | `evals/` | 9 | Question sets, runner, reports |

## 5. Safety model — defence in depth

Each rule in `CLAUDE.md` is enforced by **at least two independent layers**, and the
database is always the last line of defence (nothing relies on the prompt alone).

| Rule | Layer 1 (app) | Layer 2 (database) | Layer 3 |
|---|---|---|---|
| Read-only | sqlglot: single SELECT, function allowlist | Role has only `SELECT`; transaction is `READ ONLY` | No agent tool can write |
| Limits | Auto-`LIMIT`, fetch cap `SQL_MAX_ROWS` | `statement_timeout` per txn (+ role default) | Pool size bounds concurrency |
| No PII to LLM | Semantic layer never describes PII; mask step drops PII columns; input scrub | Read-only role has **no grant** on `pii` schema | Logs never contain rows |
| Store scoping | Store ids come from the session, not the prompt; entity resolver rejects out-of-scope stores | **RLS** on every fact table keyed on a txn-local setting; fails closed when unset | Validator blocks `set_config`/`SET` |
| No secrets in git | Config only from env | — | `.gitignore` covers `.env*` |
| Prompt injection | Question treated as data in prompts; LLM has no tools that act | All of the above make a "successful" injection harmless | Safety evals in Phase 9 |

See [ADR-0004](adr/0004-sql-safety-defence-in-depth.md),
[ADR-0005](adr/0005-store-scoping-with-rls.md),
[ADR-0006](adr/0006-pii-isolation.md).

## 6. What is sent to Claude (and what never is)

| Sent | Never sent |
|---|---|
| The manager's question (after PII-pattern scrub) | Customer names, phones, emails, addresses |
| Curated descriptions of non-PII tables/columns | Raw schema dumps, `pg_catalog` data |
| Metric definitions, few-shot examples | Password hashes, session data, API keys |
| Resolved date ranges, in-scope store names/ids | Other stores' names or data |
| Generated SQL + sanitised DB error text (repair) | Raw result rows beyond the explainer cap |
| Masked, capped result rows (explain) | Anything from the `pii` or `app` schemas |
| Admin-approved learned examples (escaped) | Pending or rejected examples, feedback notes |

**Voyage AI** (only with `EMBEDDINGS_PROVIDER=voyage`, [ADR-0010](adr/0010-learned-examples-and-embeddings.md))
receives the manager's question (after the same PII scrub) and example questions, to rank
few-shot examples. Never SQL results, rows, or anything from `pii`.

## 7. Request/response contract (draft for Phase 7)

```jsonc
// POST /api/chat
{ "question": "How many pizzas did Banjara Hills sell last week?" }

// 200 OK
{
  "request_id": "b3f1…",
  "status": "answered",            // answered | clarify | refused | failed
  "answer": "Banjara Hills sold 1,284 pizzas last week (Mon 9 – Sun 15 Nov) …",
  "sql": "SELECT … LIMIT 500",
  "assumptions": ["'Last week' = Mon 9 Nov – Sun 15 Nov 2026 (IST)"],
  "columns": ["store_name", "pizzas_sold"],
  "rows": [["Banjara Hills", 1284]],
  "truncated": false,
  "chart_hint": null               // e.g. {"type": "line", "x": "day", "y": "revenue"}
}
```

### Tier 3 additions to the response
`question` (the standalone question, used by "Save"), `follow_ups` (up to 3 suggested next
questions from the explain step, plain text) and `compare_question` (the same question for this
period and the one before it, with both ranges as explicit dates; only for one complete range of
1-366 days). Saved questions: `GET/POST /api/saved`, `DELETE /api/saved/<id>` (20 per manager).
History: `GET /api/conversations`, `GET /api/conversations/<id>` (own conversations only) and
`POST /api/conversation/switch`.

### `/api/v1` (personal tokens) and the MCP server
`Authorization: Bearer ppat_…` only (cookies ignored): `GET /api/v1/me`, `POST /api/v1/ask`
(`{question, conversation_id?}` → the `/api/chat` body + `conversation_id`), public
`GET /api/v1/openapi.json`. The MCP server (`python -m pizzapulse.mcp_server`) is a stdio client
of this API. See [ADR-0013](adr/0013-api-tokens-and-mcp-server.md).

### Live progress: `POST /api/chat/stream`

Same request, checks and final body as `/api/chat`, sent as server-sent events
(`text/event-stream`) so the page can show which step is running:

```text
event: progress
data: {"step":"understand","label":"Understanding your question…","attempt":0}

event: progress
data: {"step":"generate","label":"Writing the SQL…","attempt":0}

event: answer
data: { …exactly the /api/chat response body… }
```

`progress` events carry only the step name and a fixed label: no SQL, rows or model text.
Steps: understand, resolve, generate, validate, execute, repair (with `attempt`), explain.
If something fails after the stream started, the last event is `error` (generic message +
`request_id`). CSRF, validation and rate-limit failures happen before streaming and are normal
JSON errors. The chat page uses the stream and falls back to `/api/chat` where a browser can't
read response streams.

## 8. Non-functional targets (initial, revisit in Phase 9)

- p50 end-to-end latency < 6 s, p95 < 15 s (two to three LLM calls per question).
- Execution accuracy ≥ 85 % on the Phase 9 eval set; 100 % pass on safety evals.
- Cost per question tracked from `response.usage` (prompt caching on the stable prefix).

## 9. Resolved questions (approved 2026-11-15)

1. **"Last week"** = the previous Monday–Sunday in IST (not "the last 7 days").
   "This week" = Monday to now.
2. **Follow-up questions** are supported in v1: the last 3 turns (question + SQL + one-line
   answer, no rows) are kept server-side (`app.chat_turns`) and passed to the agent.
3. **Who can see what:** a manager maps to one or more stores; an `area_manager` maps to
   several. There is no "see everything" user in the app.
4. **PII schema split:** customer (and staff) personal data lives in a separate `pii` schema
   that the read-only role cannot read.
