# ADR-0004 — SQL safety: defence in depth

**Status:** Accepted (2026-11-15)

## Context
LLM-written SQL is untrusted. A prompt injection or a model mistake must never modify data,
read PII, read other stores' data, or overload the database.

## Decision
Four independent layers; any one alone should stop a write.

1. **Database role** `pizzapulse_readonly`: `SELECT` only on analytics tables; no grants on the
   `pii` / `app` schemas; not a table owner; `NOBYPASSRLS`; role default `statement_timeout`.
2. **Transaction:** every query runs in `BEGIN READ ONLY` with
   `SET LOCAL statement_timeout = SQL_STATEMENT_TIMEOUT_MS`, then `ROLLBACK`.
3. **sqlglot validator (allowlist, not blocklist):**
   - parse with the Postgres dialect; exactly **one** statement; root must be `SELECT`
     (or `WITH … SELECT`, or a `UNION` of selects);
   - every table must be on the semantic-layer allowlist; reject `pg_catalog`,
     `information_schema`, and any schema-qualified name outside the allowlist;
   - every function must be on an allowlist (aggregates, date/time, math, string, `COALESCE`,
     `CASE`, window functions …). This blocks `set_config`, `pg_read_file`, `dblink`,
     `pg_sleep`, `lo_*`, etc.;
   - reject `SELECT … INTO` and locking clauses (`FOR UPDATE/SHARE`);
   - add `LIMIT SQL_MAX_ROWS` if missing; lower any larger LIMIT.
4. **Executor:** `fetchmany(SQL_MAX_ROWS + 1)` to detect truncation; never returns more than
   the cap, even if the validator were bypassed.

Validator errors and DB errors fed back to the LLM are sanitised (error class + short message).

### Phase 4 refinements (implemented in `src/pizzapulse/db/`, see `docs/safe-db-layer.md`)
- The executor runs SQL **regenerated from the validated sqlglot tree**, never the original text.
- Functions are checked by the name PostgreSQL will execute; schema-qualified calls are rejected.
- Any table or CTE name starting with `pg_` is rejected (closes CTE-scope shadowing of
  `pg_catalog` relations such as `pg_roles` / `pg_stat_activity`).
- Bind parameters and `FETCH` are rejected; `LIMIT ALL` / non-literal limits are replaced.
- Rows are read through a server-side cursor, so the row cap holds even without a LIMIT.
- Transactions are `REPEATABLE READ, READ ONLY` with `lock_timeout = 1s`, always rolled back.

## Consequences
- Some legitimate SQL (an unusual function) will be rejected until it's added to the allowlist;
  the eval set will surface these.
- The validator is security-critical → heavy unit tests with malicious-SQL fixtures (Phase 4)
  and safety evals (Phase 9).

## Alternatives considered
- Blocklist of keywords/functions: easy to bypass.
- Relying on the read-only role alone: wouldn't stop a `pg_sleep` DoS, catalog reads or
  `set_config` tampering with RLS.
