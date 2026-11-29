# ADR-0005 — Store scoping enforced by Postgres row-level security

**Status:** Accepted (2026-11-15). Affects schema (Phase 2) and safety.

## Context
A manager must only see their own store(s). The prompt can be manipulated, and the LLM
might simply forget a `WHERE store_id = …`.

## Decision
- Every table that belongs to a store carries a `store_id` column (denormalised onto child
  tables such as `order_items` / `deliveries` to keep policies simple and fast).
- RLS is enabled on those tables, with a policy like:
  ```sql
  USING (store_id = ANY (analytics.allowed_store_ids()))
  -- allowed_store_ids() = string_to_array(current_setting('app.store_ids', true), ',')::int[]
  ```
  If the setting is missing or empty, the array is NULL/empty → **no rows** (fails closed).
- RLS is *not* `FORCE`d: the only owner is `pizzapulse_admin` (migrations/seeding), and the app
  roles are never owners and are `NOBYPASSRLS`, so the policy always applies to them.
  *(Phase 2 refinement: FORCE would also block the admin's seeding.)*
- `customers` has no `store_id` (a customer can order from several stores); a customer row is
  visible only if that customer has an order in one of the manager's stores (`EXISTS` on the
  already-RLS-filtered `orders`).
- `promotions` with `store_id IS NULL` are chain-wide and visible to every manager.
- Any view over these tables must be `WITH (security_invoker = true)` (PostgreSQL 15+);
  otherwise the view runs as its owner and bypasses RLS.
- For each query, the executor runs this inside the read-only transaction, *before* the LLM's SQL:
  `SELECT set_config('app.store_ids', %s, true)`, with the manager's ids as a **bound parameter**.
  It's transaction-local, so pooled connections can't leak scope.
- The ids come from the server-side session/DB lookup, never from the request body or the LLM.
- The validator's function allowlist excludes `set_config`, and `SET` isn't a SELECT, so
  generated SQL cannot change the scope.
- The `stores` table itself: managers may see the names of their own stores only (also RLS).

## Consequences
- The LLM doesn't need to add store filters for correctness or safety (it may still add them
  for clarity; RLS makes them redundant).
- Integration tests must prove that a manager of store A gets zero rows of store B, even with
  `WHERE store_id = B` in the SQL.
- A future "all stores" analyst role would need a separate policy. Out of scope for v1.

## Alternatives considered
- App-side forced filter injection (rewrite the AST to add `store_id IN (…)` to every table):
  workable, but subqueries/CTEs/joins make it error-prone, and it isn't in the DB layer.
- One Postgres role per store: role explosion, harder pooling.
- Per-store views: duplicates the schema per store.
