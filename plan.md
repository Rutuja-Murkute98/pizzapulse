# PizzaPulse — Build Plan

Work on one phase at a time. Tick boxes as you go, and get approval before starting the next phase.

## Phase 1 — Architecture
- [x] Define end-to-end flow: question → agent → SQL → validate → execute → explain (`docs/architecture.md`)
- [x] Draw architecture diagram (save in `docs/`) (Mermaid in `docs/architecture.md`)
- [x] Decide LangGraph node/edge design at a high level (`docs/agent-graph.md`)
- [x] Document key decisions (ADR-style notes in `docs/`) (`docs/adr/`, 9 ADRs, pending approval)

## Phase 2 — DB schema
- [x] Design tables: stores, menu_items, orders, order_items, customers, delivery, staff, promotions (+ special_days, pii.*, app.*; see `docs/data-model.md`)
- [x] Mark PII columns explicitly (`pii` schema + `COMMENT 'PII'` + list in `docs/data-model.md`)
- [x] Write DDL in `db/schema.sql` with keys, constraints, indexes
- [x] Create read-only role and (optional) row-level security for store access (`db/roles.sql`, RLS in `db/schema.sql`, verified by `db/tests/verify_security.sql` on PostgreSQL 16.2)

## Phase 3 — Synthetic data
- [x] Generator script in `data/` (Hyderabad stores, 6–12 months of orders): `data/generate.py`, 10 stores, 12 months, ~600k orders
- [x] Realistic patterns: weekends, lunch/dinner peaks, promotions, festival spikes (+ monsoon/rain, new-store ramp-up, menu & price changes): `data/patterns.py`
- [x] Load script into Postgres: `data/load.py` (COPY, one transaction)
- [x] Sanity-check row counts and distributions: `data/sanity.py` (15 integrity rules + 13 realism checks, all passing)

## Phase 4 — Safe DB layer
- [x] Connection pool using the read-only role (`db/pool.py`, settings in `config.py`)
- [x] sqlglot validator: single SELECT only, block dangerous statements/functions (`db/validator.py`, `db/allowlist.py`)
- [x] Auto-LIMIT, max rows, statement timeout (validator LIMIT + server-side cursor cap + per-txn timeouts)
- [x] PII masking of result columns (`db/masking.py`)
- [x] Store-scope enforcement (`StoreScope` → `app.store_ids` bound per transaction → RLS)
- [x] Unit tests for validator and executor (185 new tests incl. integration; see `docs/safe-db-layer.md`)

## Phase 5 — Semantic layer
- [x] Table/column descriptions (business-friendly): `semantic/definitions/tables.yaml`, `glossary.yaml`
- [x] Metric definitions (revenue, AOV, pizzas sold, delivery time…): `metrics.yaml` (20 metrics)
- [x] Date-phrase rules in IST (today, last week, this month): `semantic/dates.py`
- [x] Store-name aliases / fuzzy matching: `stores.yaml` + `semantic/stores.py`
- [x] Few-shot question → SQL examples: `examples.yaml` (30, all run on the DB in tests)
- [x] Relevant-schema retrieval for prompts: `semantic/retrieval.py`

## Phase 6 — LangGraph agent
- [x] State definition (`agent/state.py`)
- [x] Nodes: understand/clarify → generate SQL → validate → execute → fix-on-error → explain (`agent/nodes.py`, `agent/graph.py`)
- [x] Retry loop with max attempts (`AGENT_MAX_RETRIES` repairs; timeouts/rejections not retried)
- [x] Clarifying-question path for ambiguous inputs (ambiguous intent, unknown/ambiguous/out-of-scope stores, unclear dates)
- [x] Claude API integration and prompt files (`agent/llm.py`, `prompts/*.md`)
- [x] Tests with mocked LLM (77 new tests incl. real-DB runs; no live Claude call made yet)

## Phase 7 — Flask backend
- [x] App factory, config from env (`web/__init__.py`, `config.py`)
- [x] `/api/chat` endpoint (question → answer, SQL, rows) (`web/api.py`)
- [x] Manager login/session and store scoping (`web/auth.py`; scope from `app.manager_stores` on every request)
- [x] Error handling, rate limiting, request logging (+ CSRF, CSP and security headers)
- [x] Health check endpoint (`GET /health`)
- [x] API tests (`tests/test_web.py`)
- [x] *(added later)* Self sign-up with admin approval, sign out, change password (`web/auth.py`, `web/admin.py`, migration `db/migrations/001_signup_approval.sql`)

## Phase 8 — Flask web UI
- [x] Jinja2 templates: login, chat page
- [x] Static CSS/JS chat interface (fetch → `/api/chat`)
- [x] "Show SQL" toggle and result table
- [x] Simple charts for trend questions (dependency-free SVG, `static/js/chart.js`)
- [x] Loading/error states, mobile-friendly layout (+ dark mode)

## Phase 9 — Evaluation
- [x] Eval set of 50–100 questions with expected results in `evals/` (60 accuracy + 26 safety, reference SQL)
- [x] Execution-accuracy runner (`python -m evals.run`; oracle 100% / null 0% calibration)
- [x] Safety evals (injection attempts, write queries, PII requests) (fail-on-any, hard invariants vs policy)
- [x] Track latency and token cost; record baseline report (`evals/reports/BASELINE.md`; demo baseline recorded, **Claude baseline pending an API key**)

## Phase 10 — Docker + deployment
- [x] Dockerfile for Flask app (gunicorn) (non-root, health check; **image build not yet run: no Docker on the dev machine**)
- [x] docker-compose with Postgres + app (+ `seed` job and Caddy HTTPS `proxy` profiles)
- [x] Init scripts for schema, role, seed data (`db/init/02-roles.sh`; init and seed chain verified on a fresh DB)
- [x] Production config, logging, secrets handling (`pizzapulse.wsgi`, JSON logs, ProxyFix, secrets only via env)
- [x] Document the deployment steps (`docs/deployment.md`)
- [ ] Deploy to a hosting provider (needs your server or account and a domain)

## Phase 11 — Hardening (review, Tier 1)
- [x] CI: lint, black, mypy, full test suite on PostgreSQL 16 with coverage, Docker build (`.github/workflows/ci.yml`)
- [x] Type checking (`mypy`, clean) and coverage gate (`fail_under = 85`); pre-commit hooks
- [x] Per-step models: `CLAUDE_MODEL_FAST` for understand/explain (`config.py`, `agent/llm.py`)
- [x] Demo-mode answers labelled in the chat UI
- [x] Rate limits shared across workers in Postgres (`web/ratelimit.py`, migration `002`)
- [x] Hash-pinned `requirements.lock`, two-stage Dockerfile
- [ ] Claude eval baseline (needs an Anthropic API key)
- [ ] First CI run, Docker image build, deployment (needs a GitHub remote / Docker / a server)

## Phase 12 — Learning from feedback (Tier 2, phase 1)
- [x] 👍 / 👎 + note on every answer (`POST /api/feedback`, `app.answer_feedback`)
- [x] Liked answers proposed as examples; admin review at `/admin/examples` (approve re-validates SQL)
- [x] Hybrid example retrieval: keyword + Voyage embeddings in pgvector, merged with RRF; keyword fallback
- [x] Turns keep the standalone question and assumptions (migration `003`)
- [x] `python -m evals.feedback_export`: 👎 answers as candidate eval cases
- [x] ADR-0010
- [ ] Voyage key configured and retrieval quality measured with the Claude evals

## Phase 13 — Live progress (Tier 2, phase 2)
- [x] `PizzaPulseAgent.ask_stream`: a progress event as each step starts (`ask` shares the same stream)
- [x] `POST /api/chat/stream` (server-sent events; same checks and final body as `/api/chat`)
- [x] Chat page shows the current step; falls back to `/api/chat`
- [x] Caddy: no compression and immediate flush for the stream; proxy notes in `docs/deployment.md`
- [ ] Stream the explanation text token by token (small gain: explain is the shortest step)

## Phase 14 — Faster queries (Tier 2, phase 3)
- [x] Summary tables `daily_store_sales`, `hourly_store_orders`, `daily_item_sales` with RLS (migration `004`)
- [x] `analytics.refresh_rollups()` (owner only); refreshed by `data.load`; `python -m data.refresh_rollups --days N`
- [x] Agent told which dates the summary tables cover; glossary rule + 3 examples; allowlist + `tables.yaml`
- [x] Per-process result cache keyed by SQL + store scope (`RESULT_CACHE_TTL_S`, default 60 s)
- [x] Tests: summaries equal raw data, scope, cache behaviour; `verify_security.sql` checks; ADR-0011
- [ ] Measure latency before/after with the Claude evals (needs an API key)

## Phase 15 — Schema tooling and semantic admin (Tier 2, phase 4)
- [x] `python -m pizzapulse.semantic.drift`: compares `tables.yaml` + allowlist with the database (read-only role); `--draft` YAML stubs
- [x] `/admin/semantic`: live drift result; read-only metrics, tables, rules, terms
- [x] Admin-managed store nicknames (`app.store_aliases`, migration `005`), conflict checks, used by the store matcher only
- [x] Tests (drift, nicknames, admin page, agent matching), `verify_security.sql` checks, ADR-0012

# Tier 3 (review roadmap): order agreed 2026-12-05
Phases: 1 better answers · 2 API tokens + MCP server · 3 scheduled reports & alerts (in-app) ·
4 smarter conversations (resume after clarifying, Hindi/Telugu dates) · 5 config-driven domain.

## Phase 16 — Better answers in chat (Tier 3, phase 1)
- [x] CSV download of the result (formula-injection safe, UTF-8 BOM)
- [x] Suggested follow-up questions (explain step `follow_ups`; demo mode uses similar examples)
- [x] "Compare with the previous period" (server-built question with explicit date ranges)
- [x] Pie charts for shares (falls back to bar for 2+ series)
- [x] Saved questions (`app.saved_questions`, migration `006`, 20 per manager)
- [x] History panel: past conversations (no rows stored), reopen and continue

## Phase 17 — API tokens + MCP server (Tier 3, phase 2)
- [x] Personal API tokens (`app.api_tokens`, migration `007`): shown once, SHA-256 only, expiring, revocable, max 5
- [x] `/account/tokens` page (create, list, revoke); link in the chat account menu
- [x] Token-only `/api/v1` (`/me`, `/ask`), same scope/safety/rate limit as chat; failed tokens rate-limited
- [x] OpenAPI 3.1 at `/api/v1/openapi.json`
- [x] MCP server (`python -m pizzapulse.mcp_server`, official SDK `mcp==2.3.0`, optional `requirements-mcp.txt`): read-only `ask_pizzapulse`, `list_my_stores`
- [x] Tests (tokens, API, account page, MCP via in-memory client) + stdio end-to-end check; ADR-0013
- [ ] Remote (HTTP) MCP endpoint with OAuth, if a hosted multi-user MCP is wanted

## Phase 18 — Scheduled reports and alerts (Tier 3, phase 3)
- [x] Manager schedules for reports and metric alerts, with an in-app notification inbox
- [x] Scheduler worker with store-scoped execution and PostgreSQL `SKIP LOCKED` claims
- [x] Recover abandoned claims after a 45-minute lease; advance schedules after a run completes
- [x] Pause a schedule after five consecutive failed runs; reset the count when a manager resumes it
- [x] Docker Compose scheduler service with a bounded database pool
- [x] Migration 008 instructions and database grant refresh instructions
- [x] Run project checks and unit tests: full suite 769 passed; scheduler suite 32 passed; Ruff, Black and mypy passed
- [ ] Verify Docker Compose and PostgreSQL integration tests when Docker/test database are available in this environment

