# ADR-0011: Summary tables with row-level security, and a short result cache

Status: **Accepted** (Tier 2, phase 3).

## Context
Most questions are about totals per day, hour or item over weeks or months. Answering them
from `orders` / `order_items` scans hundreds of thousands of rows; on a cold cache a month-long
item query took over 5 s (`SQL_STATEMENT_TIMEOUT_MS=5000`). Managers also repeat questions
(and the agent repeats its context queries on every request).

## Decision
- **Three summary tables** in the `analytics` schema, keyed by store and IST day:
  `daily_store_sales`, `hourly_store_orders`, `daily_item_sales`. Plain tables, **not
  materialized views**: Postgres can't put row-level security on a materialized view, so a
  view would let any manager's SQL read every store's totals. Each table has `store_id` and
  the same `store_scope` policy as the fact tables, and is on the validator allowlist.
- **One refresh function**, `analytics.refresh_rollups(from, to)`, owner-only (`REVOKE ... FROM
  PUBLIC`). `data.load` calls it in the load transaction; `python -m data.refresh_rollups
  [--days N]` rebuilds complete IST days (before today) for a nightly job.
- **The agent is told what is covered.** `load_context` reads `max(order_date_ist)` from
  `daily_store_sales` through the read-only executor (so under RLS) and the SQL writer gets a
  line like "Summary tables cover dates before 2026-11-15". A glossary rule says to prefer
  them for covered whole-day ranges and to use `orders` for everything else. If the tables
  are missing, the line says so and nothing breaks.
- **Result cache**: `CachingExecutor` wraps `SafeExecutor` per process. Key = exact validated
  SQL + store scope; TTL `RESULT_CACHE_TTL_S` (60 s, 0 = off), at most
  `RESULT_CACHE_ENTRIES` (256), LRU; errors are never cached. Evals bypass it.

## Consequences
- Same numbers, much less work: CI checks that every summary total equals the raw tables.
- The read-only role gains SELECT on three more tables, all store-scoped and PII-free;
  `verify_security.sql` checks scope, and that the role can't refresh or change them.
- Summary data is only as fresh as the last refresh; "today" always comes from `orders`.
- A cached answer can be up to 60 s old. Results are never shared across different scopes.

## Alternatives considered
- **Materialized views**: no RLS (see above). Rejected.
- **Partitioning `orders`**: little gain at ~600k rows, more migration and load complexity.
  Deferred until orders reach tens of millions.
- **Redis result cache**: shared across workers, but another service; per-process is enough
  with a 60 s TTL.
