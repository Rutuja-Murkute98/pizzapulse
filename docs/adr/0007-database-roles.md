# ADR-0007 — Three database roles

**Status:** Accepted (2026-11-15). Affects `.env.example` and Phase 2.

## Context
The app needs to read manager accounts (password hashes, store mappings) for login, but the
connection that runs LLM-written SQL must not see them.

## Decision
| Role | Used by | Privileges |
|---|---|---|
| `pizzapulse_admin` | schema migrations, seeding, `db/` scripts | owner of all schemas |
| `pizzapulse_app` | Flask auth & session lookups (hand-written, parameterised SQL) | `SELECT` on `app.managers`, `app.manager_stores` (+ `UPDATE last_login` if wanted) |
| `pizzapulse_readonly` | executing LLM-generated SQL only | `SELECT` on analytics tables; nothing on `app` / `pii`; RLS applies |

Flask keeps two separate connection pools. New env vars `DB_APP_USER` / `DB_APP_PASSWORD`
will be added to `.env.example` in Phase 2.

### Addendum (sign-up with admin approval)
The app role now also signs users up, approves or rejects them and changes passwords:
- column-level `INSERT` and `UPDATE` on `app.managers` (never `username` or `manager_role`), and
  `INSERT`/`DELETE` on `app.manager_stores` and `app.access_requests`; still no `DELETE` on accounts;
- row-level rules on `app.managers`: the app role can only insert accounts that are `pending`
  and not `admin`. Admin accounts are created only by the admin role (seeding / migrations);
- `SELECT (store_id, store_code, store_name)` on `analytics.stores` with its own policy, for
  the store list on the sign-up and approval pages. No other business data.
`db/tests/verify_security.sql` checks each of these.

## Consequences
- A validator bypass still can't read password hashes or PII.
- One extra credential to manage.

## Alternatives considered
- Manager accounts in a config file: fine for a demo, not "production-grade".
- A single app role for both: exposes the `app` schema to LLM SQL.
