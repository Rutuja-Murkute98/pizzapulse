# Architecture Decision Records

Short notes on decisions that shape PizzaPulse. Each has a status:
**Proposed** (awaiting approval) → **Accepted** → possibly **Superseded**.

| # | Decision | Status |
|---|---|---|
| [0001](0001-flask-monolith.md) | One Flask app serves both the API and the web UI | Accepted (given) |
| [0002](0002-langgraph-state-machine.md) | Agent is a fixed LangGraph state machine, not a tool-using agent | Accepted |
| [0003](0003-claude-integration.md) | How we call Claude: model from env, structured outputs, caching | Accepted |
| [0004](0004-sql-safety-defence-in-depth.md) | SQL safety via read-only role + READ ONLY txn + sqlglot allowlist + limits | Accepted |
| [0005](0005-store-scoping-with-rls.md) | Store scoping enforced by Postgres row-level security | Accepted |
| [0006](0006-pii-isolation.md) | Customer PII in a separate schema the app role can't read | Accepted |
| [0007](0007-database-roles.md) | Three database roles: admin, app, readonly | Accepted |
| [0008](0008-semantic-layer-yaml.md) | Semantic layer as versioned YAML; no vector DB at first | Accepted |
| [0009](0009-ist-date-resolution.md) | Date phrases resolved in Python, in IST | Accepted |
| [0010](0010-learned-examples-and-embeddings.md) | Feedback, admin-approved learned examples, Voyage + pgvector retrieval | Accepted |
| [0011](0011-summary-tables-and-result-cache.md) | Summary tables with RLS (not materialized views) and a short per-scope result cache | Accepted |
| [0012](0012-semantic-admin-and-drift-check.md) | Schema drift check, read-only semantic admin page, admin-managed store nicknames | Accepted |
| [0013](0013-api-tokens-and-mcp-server.md) | Personal API tokens, token-only `/api/v1`, MCP server on the official SDK | Accepted |
| [0014](0014-scheduled-reports-and-alerts.md) | Scheduled reports and alerts | Accepted |

Template for new ADRs: Context · Decision · Consequences · Alternatives considered.
