# ADR-0012: Schema drift check, read-only semantic admin page, admin-managed store nicknames

Status: **Accepted** (Tier 2, phase 4). Extends [ADR-0008](0008-semantic-layer-yaml.md).

## Context
The semantic layer is hand-written YAML. Two things went wrong silently before: a new column
could reach the database without being described (the model never learns it exists), and
managers use store nicknames nobody put in `stores.yaml`, so their questions hit "which store?"
clarifications. Admins also had no way to see what the model is told.

## Decision
- **Drift check** (`python -m pizzapulse.semantic.drift [--draft file.yaml]`): connects as the
  read-only role, reads `information_schema.columns` + column comments, and compares them with
  `tables.yaml` and the SQL allowlist (undocumented / stale tables and columns, type
  mismatches, readable-but-not-allowlisted tables). Exit code 1 on drift. `--draft` writes YAML
  stubs (column comments as draft descriptions) for a person to finish; it never edits
  `tables.yaml`. CI runs the same comparison as an integration test.
- **`/admin/semantic`** (admins only): the live drift result, and a **read-only** view of tables,
  metrics (with their SQL), rules and business terms.
- **Metrics, tables and rules stay in version-controlled YAML.** They are SQL and instructions
  the model follows, i.e. code: they change through review and the test suite (every metric and
  example runs against the database), not through a web form.
- **Store nicknames are data**, so admins manage them on the same page (`app.store_aliases`,
  migration 005, keyed by `store_code` like `stores.yaml`). A new nickname is refused if it
  equals or is too close to another store's name or alias, is only filler words, or means
  "all stores". Nicknames are merged with `stores.yaml` for the deterministic store matcher only;
  they are never sent to the model. The agent reads them through a 60 s per-process cache that
  keeps the last good copy if the database is unavailable; changes invalidate it immediately in
  the process that made them.

## Consequences
- Schema changes that skip the documentation now fail CI and show up on the admin page.
- Admins can fix "which store do you mean?" loops without a deploy.
- Other gunicorn workers pick up a nickname change within 60 s.

## Alternatives considered
- **Editable metrics in the UI**: faster changes, but unreviewed SQL in every prompt and no tests
  before it goes live. Rejected.
- **Auto-writing `tables.yaml` from column comments**: comments are terse and technical; the
  business wording is the valuable part. Kept as a draft only.
