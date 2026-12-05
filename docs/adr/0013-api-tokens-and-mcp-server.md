# ADR-0013: Personal API tokens, a token-only `/api/v1`, and an MCP server

Status: **Accepted** (Tier 3, phase 2).

## Context
Managers want to ask PizzaPulse from other tools: scripts, spreadsheets and AI assistants such
as Claude Desktop. The chat API uses session cookies + CSRF tokens, which fit a browser, not a
program. Whatever we add must keep every safety rule (scope, read-only, PII) on the server.

## Decision
- **Personal API tokens** (`app.api_tokens`, migration 007): `ppat_` + 256 random bits, shown
  **once** on `/account/tokens` (rendered directly, never put in a cookie or flash), stored only
  as SHA-256. Expire after 30/90/365 days, revocable, at most 5 active per manager. A token works
  only while its owner can sign in (active, approved, not an admin), and the app role can't
  extend a token's expiry (column-level grants; checked in `verify_security.sql`).
- **`/api/v1`** (`GET /me`, `POST /ask`, public `GET /openapi.json`) accepts **only**
  `Authorization: Bearer`. Cookies are ignored there, so no CSRF exposure and no ambient
  authority from a browser. Each request reads the owner's store scope from the database and
  runs the same agent / validator / read-only executor / RLS / masking path, under the same
  per-manager rate limit as the chat page. Failed tokens count against the sign-in limiter.
- **MCP server** (`python -m pizzapulse.mcp_server`) runs on the user's machine over stdio and is
  a thin client of `/api/v1` with the user's token: two read-only tools (`ask_pizzapulse`,
  `list_my_stores`, annotated `readOnlyHint`). It never touches a database.
- It is built on the **official MCP Python SDK** (`mcp==2.3.0`, in `requirements-mcp.txt`), not a
  hand-written protocol: MCP's 2026-07-28 revision removed the `initialize` handshake while
  clients still speak 2025-11-25, and the SDK negotiates both. The web app and its Docker image
  don't install it.

## Consequences
- An AI assistant can query PizzaPulse with exactly the user's permissions and nothing more;
  revoking the token cuts it off immediately.
- Answers sent to an assistant include rows (masked, scoped) and SQL. They reach whatever model
  the user's assistant uses, chosen by the user (documented on the token page).
- One more credential type to protect; tokens are hashed, prefixed for recognition, expiring.

## Alternatives considered
- **OAuth 2.1 for MCP (remote HTTP transport)**: the right path for a hosted, multi-user MCP
  endpoint, but needs an authorization server. Deferred; stdio + personal token is enough for
  personal assistants.
- **Hand-written MCP over stdio**: no dependency, but two protocol revisions to track.
- **Reusing session cookies for the API**: would need CSRF for every client. Rejected.
