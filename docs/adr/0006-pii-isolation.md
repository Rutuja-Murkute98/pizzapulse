# ADR-0006 — Customer PII isolation

**Status:** Accepted (2026-11-15). Affects schema (Phase 2).

## Context
Customer names, phones, emails and addresses must never reach Claude. Masking result rows
after the fact is fragile (aliases like `SELECT phone AS x`, concatenations, `md5(phone)`).

## Decision
- **Physical separation:** PII columns live in a `pii` schema (e.g. `pii.customer_contacts
  (customer_id, full_name, phone, email, address)`). Analytics tables keep only
  pseudonymous/aggregate-safe fields (`customer_id`, signup date, locality/area, segment).
- The read-only role has **no privileges** on `pii` → any query touching it fails at the DB.
- The semantic layer never mentions `pii` tables; the validator's table allowlist excludes them.
- **Backstop:** columns flagged `pii: true` in the semantic layer are dropped by `mask_results`
  if they ever appear.
- **Input scrub:** obvious phone numbers / emails typed into the question are replaced with
  placeholders before the question is sent to Claude.
- **Logs:** never include result rows; questions are logged locally only.
- Delivery addresses are reduced to locality/area level in analytics tables.

## Consequences
- Managers cannot look up an individual customer's contact details through the chatbot.
  That's intended for v1.
- `customer_id` is visible (needed for "repeat customers" metrics) but is a meaningless surrogate.

## Alternatives considered
- Column-level GRANTs on a single `customers` table: works, but `SELECT *` then errors and the
  boundary is less obvious; a separate schema is clearer.
- Masking only: too easy to bypass.
