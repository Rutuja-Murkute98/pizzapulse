# Safe DB layer (Phase 4)

Code: [`src/pizzapulse/db/`](../src/pizzapulse/db/) · Decisions: [ADR-0004](adr/0004-sql-safety-defence-in-depth.md),
[ADR-0005](adr/0005-store-scoping-with-rls.md), [ADR-0006](adr/0006-pii-isolation.md).

```
LLM SQL ──► validate_sql() ──► ValidatedQuery ──► SafeExecutor.run(query, StoreScope) ──► QueryResult ──► mask_result()
            sqlglot AST checks   (sealed: only       READ ONLY txn · timeouts · RLS scope ·                 drop PII-looking
            + LIMIT              validate_sql can    server-side cursor capped at max_rows ·               columns, redact
                                 create one)         always rolled back · sanitised errors                 phones/e-mails
```

## `validate_sql(sql, max_rows=…)`

| Check | Rejects (error `code`) |
|---|---|
| Exactly one statement | `SELECT 1; DROP …` (`multiple_statements`) |
| Root is SELECT / WITH … SELECT / UNION | INSERT, UPDATE, DELETE, DDL, COPY, SET, EXPLAIN, CALL, VALUES (`not_a_query`) |
| No forbidden node anywhere | DML inside a CTE, `SELECT … INTO`, `FOR UPDATE/SHARE` (`forbidden_statement`) |
| Table allowlist (`allowlist.py`) | `pii.*`, `app.*`, `pg_*`, `information_schema.*`, other databases, quoted look-alikes (`forbidden_table`) |
| Function allowlist, by the name Postgres will execute | `set_config`, `current_setting`, `pg_sleep`, `pg_read_file`, `lo_*`, `dblink`, `query_to_xml`, `nextval`, schema-qualified calls (`forbidden_function`) |
| No parameters, no FETCH | `$1`, `%s` (`parameters`), `FETCH FIRST` (`fetch`) |
| Size | > `SQL_MAX_LENGTH` characters (`too_long`), > 5000 AST nodes (`too_complex`) |
| LIMIT | adds `LIMIT max_rows` to the outer query, lowers a bigger one, replaces `LIMIT ALL` / expressions |

`ValidatedQuery.sql` is **regenerated from the checked syntax tree**, so comments and anything
sqlglot didn't see can't reach Postgres. Integration tests run the whole allowed corpus through
`validate → execute` to prove the regenerated SQL is valid PostgreSQL.

Every rejection carries a short `reason` that is safe to send back to the LLM in the repair loop.

### Why `pg_*` names are banned outright
A CTE name only shadows a table inside its scope. In `WITH pg_roles AS (SELECT * FROM pg_roles) …`
the inner `pg_roles` is the real system view, because a CTE can't see itself. Every relation that
an unqualified name can reach outside `analytics` lives in `pg_catalog` and is named `pg_*`, so
rejecting those names (as tables and as CTE names) closes the gap. A mutation test confirmed the
two shadowing attacks get through without this rule.

## `SafeExecutor.run(query, scope)`

Per query, on a pooled connection of the read-only role:

1. `BEGIN` → `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY`
2. `set_config()` with **bound parameters**, transaction-local: `statement_timeout`,
   `lock_timeout = 1s`, `search_path = analytics`, `app.store_ids = <scope>`
3. the SQL runs through a server-side cursor; `fetchmany(max_rows + 1)` detects truncation
4. always `ROLLBACK`

| Error | Raised as | Meaning |
|---|---|---|
| statement or lock timeout | `QueryTimeoutError` | don't retry; ask to narrow the question |
| insufficient privilege / read-only violation | `QueryRejectedError` | a security layer fired; logged as a warning |
| other SQL error | `QueryExecutionError` (`safe_message`, `sqlstate`) | feed `safe_message` to the repair loop |
| pool exhausted / connection lost | `DatabaseUnavailableError` | infrastructure problem |

`StoreScope` holds 1–50 positive integer ids, built by the web layer from the session (Phase 7).

## `mask_result(columns, rows)`

A backstop only: the read-only role cannot read any table with PII. It drops columns whose names
look personal (`phone`, `email`, `full_name`, `address`…, but not `store_name` or `product_name`)
and redacts e-mail addresses and Indian mobile numbers inside text values. Integration tests
assert that no column in an allowed table trips the name check, so this never hides real data.

## Configuration

`pizzapulse.config.load_settings()` reads `.env.example` keys and fails fast with every problem
listed. New in this phase: `DB_POOL_MIN_SIZE`, `DB_POOL_MAX_SIZE`, `DB_POOL_TIMEOUT_S`, `SQL_MAX_LENGTH`.

## Tests

```bash
pytest
```

```bash
TEST_READONLY_DATABASE_URL=postgresql://pizzapulse_readonly:PASSWORD@localhost:5432/pizzapulse TEST_SCRATCH_DATABASE_URL=postgresql://pizzapulse_admin@localhost:5432/pizzapulse_scratch pytest
```

The second form also runs the integration tests: store scoping, no scope leak between pooled
queries, row cap without a LIMIT, timeout, database-level rejection with the validator bypassed,
allowlist == actual grants, and the full query corpus on real PostgreSQL.
