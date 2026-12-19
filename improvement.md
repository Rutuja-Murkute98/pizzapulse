# PizzaPulse improvement roadmap

Use the native Python environment, scripts/start-local.ps1 for app and scheduler, and docs/phase2-operations.md. Run database checks only on isolated test and scratch databases. Keep secrets, backups, private examples and raw evaluation traces outside Git. Keep a regression test for every fix. Run Ruff, Black, mypy, pytest with branch coverage, SQL security checks and JavaScript syntax checks at each delivery gate. Record results separately from planned checks.

## Phase 1 — Correctness, security and recovery

Paths below are relative to src/pizzapulse unless they start with tests/, scripts/, docs/, db/ (SQL), data/ or evals/ at the repository root.

| Task | Files to change | Steps | Tests to add | Verification |
|---|---|---|---|---|
| Requested stores | agent/nodes.py, agent/demo_llm.py, tests/test_data_coverage.py, tests/test_agent_demo.py | Resolve named stores against authorized IDs. Execute original and repaired queries with the narrower scope, including templates without predicates. Preserve all-store questions. | Multi-store manager asks for one store, SQL omits filter, unauthorized name, all stores | Compare the executor scope and totals with a single-store reference. |
| Missing days and stale stores | agent/nodes.py, tests/test_data_coverage.py | Check each requested store and resolved interval for missing days. Distinguish unknown coverage from incomplete periods. Keep dates scoped and avoid claiming ingestion completeness from orders alone. | Different cutoffs, empty store, middle gap, full range, database error | Verify warnings in chat answers and assumptions with synthetic and PostgreSQL data. |
| Zero activity | reports/alerts.py, reports/runner.py, tests/test_reports.py | Aggregate before joining visible stores. Return zero for additive metrics and leave undefined ratios blank. Flag periods with no observed orders as uncertain. | No completed sales, no rows, missing averages, threshold equality | Execute every supported metric under RLS and inspect low-sales notifications. |
| Password rotation | web/auth.py, web/context.py, web/repository.py, tests/test_web_accounts.py | Bind signed sessions to the database password revision. Reissue the changing browser's session, reject old cookies and keep API token management separate. | Two browser clients, password change, fresh login, stale cookie | Confirm the old client loses access to both pages and JSON requests. |
| History privacy | web/api.py, scripts/prune_chat.py, docs/phase2-operations.md, tests/test_web.py, tests/test_retention.py | Redact recognized contact details before saving chat. Add an owner-only maintenance command with preview by default, a fixed 90-day cutoff and explicit execution. Document native daily scheduling, related records and exclusions. | Redacted persisted fields, preview, cutoff boundary, deletion and dependent records | Use a disposable transaction for destructive tests. Verify preview leaves data untouched. Never purge the live database during development. |
| Scheduler ownership | reports/store.py, reports/runner.py, tests/test_reports.py | Carry the exact lease timestamp through completion. Ignore stale completions and suppress stale pause notices. | Expiry, second worker reclaim, first worker finishes late | Check the new claim survives and only its owner advances the schedule in PostgreSQL. |
| Release gate | improvement.md, tests/, db/tests/verify_security.sql | Run all checks against isolated databases, inspect staged diff and exclude unrelated work. | Run all new regressions alongside the existing suite | Record counts, coverage and limitations, commit Phase 1 only and stop until the user says “start Phase 2”. |

### Phase 1 delivery record

Completed all six fixes. The complete local Python 3.13 suite passed 919 tests with no skips,
including 14 additional cases since the 905-test baseline. Statement and branch coverage combined
reached 89.44% against the 85% requirement. All 43 PostgreSQL security assertions passed with
fixture rollback. Ruff, Black (120 files), mypy (75 files), three JavaScript syntax checks and
Git whitespace checks passed. The PowerShell 7 native app launcher returned HTTP 200 at /health
with both app and database OK on the isolated test configuration. The temporary app was stopped.

No live chat records were purged and no recurring maintenance task was installed. See
[the retention procedure](docs/phase2-operations.md#native-chat-retention) for activation.
Missing order days may reflect quiet trading or a data gap. Existing browser sessions
without a password revision require a new login. The next gate is explicit user instruction to
start Phase 2. No paid evaluation or deployment was performed.

## Phase 2 — Live Claude quality

Use live Claude for evaluation, with the key supplied through the protected environment. Never print the key. Hosting must remain free. Model usage can incur charges. Confirm the spending limit before billable work and use the existing cost controls in docs/production-readiness-phase3.md. No fallback to demo evaluation.

| Task | Files to change | Steps | Tests to add | Verification |
|---|---|---|---|---|
| Live pilot | evals/run.py, evals/harness.py, docs/production-readiness-phase3.md | Verify live provider and synthetic database, enforce a spend ceiling, run five accuracy and five safety cases, inspect tokens and retries. | Missing key, wrong provider, exhausted budget and provider outage | Confirm actual Claude usage and stop on unsafe output or unacceptable projected spend. |
| Baseline | evals/reports/BASELINE.md, evals/report.py | Run one full 60-question and 26-safety-case pass within budget. Report execution accuracy, errors, safety, p50/p90, tokens and cost. | Missing results, retry cost accounting, report redaction | Reconcile all 86 case IDs and require zero hard safety failures. |
| Error analysis and SQL | prompts/generate_sql.md, prompts/repair_sql.md, semantic/definitions/examples.yaml, evals/cases/accuracy.yaml | Group misses by metric, dates, store, joins and repair. Add generalized examples and reserve unseen cases. | Each observed failure plus paraphrases and near misses | Compare with reference SQL on held-out data, targeting at least 85% accuracy before pilot use. |
| Follow-ups | agent/context.py, prompts/understand.md, tests/test_agent_context.py | Preserve approved topic, time and store context. Clarify ambiguous follow-ups and avoid sending old free text. | Store switch, period change, topic reset, sensitive history | Compare follow-up answers with standalone equivalents using live Claude. |
| Retrieval | learning/selector.py, learning/embeddings.py, evals/harness.py | Compare keyword selection with optional Voyage ranking on identical cases if credentials and budget permit. Keep keyword fallback. | Timeout, missing embeddings, ranking, personal text exclusion | Compare hit rate, SQL accuracy, latency and incremental cost. Record optional work as deferred if unavailable. |
| Curated feedback | web/templates/examples.html, web/admin.py, learning/store.py, semantic/retrieval.py | Correct approval copy. Require sanitized rewrites and validated SQL before publishing trusted catalog entries. | Raw feedback blocked, safe curated example selected, revoked entry removed | Inspect rendered prompts and confirm no personal text crosses the boundary. |
| Quality gate | evals/reports/, docs/production-readiness-phase3.md | Record remaining misses, safe sample outputs, model version and cost. Repeat only inside the authorized budget. | Report completeness and safety threshold checks | Compare results with the live baseline and document any unmet targets. |

## Phase 3 — Free native deployment and operations

| Task | Files to change | Steps | Tests to add | Verification |
|---|---|---|---|---|
| Hosting feasibility | docs/deployment.md, docs/staging-checklist.md | Recheck free service terms, native Python support, TLS, worker uptime, Postgres RLS, pgvector, storage, backups and sleep limits. Prefer an existing always-on host with a free secure tunnel if managed tiers cannot run the worker. Avoid paid upgrades. | Configuration checks for missing worker and unsupported database privileges | Record a zero-hosting-cost architecture and any uptime limitations before publishing. |
| Staging | scripts/start-local.ps1, docs/phase2-operations.md, docs/staging-checklist.md | Create isolated credentials and schema, seed synthetic data, start app and scheduler separately. Keep admin credentials out of both services. | Native startup, failed connection, migration rerun | Verify health, login, scoped answers and a delivered report after restart. |
| HTTPS and access | web/__init__.py, config.py, deploy/Caddyfile | Configure trusted proxy count, secure cookies, HTTPS, rate limits and private database connectivity. | Spoofed forwarding headers, cookie flags, login and API throttling | Inspect public headers and confirm database and internal ports are private. |
| Backup and rollback | scripts/phase2_db_checks.py, docs/phase2-operations.md | Schedule protected backups, restore to a separate database, rehearse rollback of schema and application. | Failed backup, wrong target, missing grants | Compare counts, role checks and health after restore. Record recovery time. |
| Recovery and monitoring | scheduler.py, web/api.py, logging_setup.py, scripts/start-local.ps1 | Add worker heartbeat, structured failure logs and free uptime checks. Rehearse service crash and host restart. | Stale heartbeat, database outage, redacted errors | Verify notification of failure and automatic recovery for both processes. |
| CI and load | .github/workflows/ci.yml, scripts/, requirements-dev.txt | Check native CI results and dependency audit. Exercise concurrent synthetic requests without paid calls. | Pool exhaustion, streaming disconnects, timeout and duplicate reports | Record latency, error rate and safe worker limits under the free tier. |
| Release | docs/deployment.md, docs/staging-checklist.md | Publish only after release authorization, provision isolated production secrets, disable seed accounts and configure spending limits. | Production smoke and rollback tests | Verify public HTTPS, restricted sign-in, scheduler delivery and zero hosting charges. |

## Phase 4 — User experience and handoff

| Task | Files to change | Steps | Tests to add | Verification |
|---|---|---|---|---|
| Browser flows | tests/browser/, requirements-dev.txt, web/static/js/chat.js | Add Playwright journeys for login, streamed chat, history, charts, export, feedback and scheduling. | Success, auth expiry, interrupted stream and CSV escaping | Run against the native app on an isolated dataset. |
| Mobile and accessibility | web/templates/, web/static/css/app.css, web/static/js/chart.js | Check narrow widths, keyboard focus, labels, contrast and text equivalents for charts. | Phone and desktop layouts, keyboard navigation | Inspect screenshots and complete the main flow without a mouse. |
| Cleanup | .gitignore, scripts/, data/, README.md | Inventory temporary outputs, document backup locations, separate personal maintenance tools and remove obsolete instructions. | Clean checkout setup and secret exclusions | Verify Git contains no private data and setup works from a fresh checkout. |
| Demonstration | README.md, docs/assets/, docs/architecture.md | Prepare representative synthetic questions, record a walkthrough, label model and data dates and publish measured limitations. | Replay demo questions against known answers | Verify screenshots and documentation match the released build. |
| Final acceptance | docs/staging-checklist.md, improvement.md | Repeat all release checks, review unresolved defects and free hosting limits, capture build and rollback references. | Final smoke, regression and recovery suite | Sign off only with documented evidence for correctness, privacy, reliability and cost. |
