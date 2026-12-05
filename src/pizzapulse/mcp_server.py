"""PizzaPulse as an MCP server, so AI assistants (Claude Desktop, IDE agents...) can ask it.

    PIZZAPULSE_URL=https://pizzapulse.example.com PIZZAPULSE_TOKEN=ppat_... \
        python -m pizzapulse.mcp_server

It runs on the user's machine over stdio and is only a thin client of the PizzaPulse HTTP API
(``/api/v1``) with the user's **personal API token**. Every safety rule stays on the server:
the token's own store scope, the SQL validator, the read-only role, row-level security, PII
masking and the rate limit. This process never sees a database, a password or another
manager's data.

Install with ``pip install -r requirements-mcp.txt`` (the web app doesn't need it).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

logger = logging.getLogger(__name__)

TABLE_ROWS = 20
TIMEOUT_S = 180.0  # an answer can take several LLM calls
INSTRUCTIONS = """\
PizzaPulse answers questions about the user's pizza stores (sales, orders, menu items,
customers counts, deliveries, promotions, staff codes) from their database. It only reads data,
only for the stores the user's account can see, and never returns customer personal details.
Ask in plain English, one question at a time, with a period when it matters ("last week",
"in October"). To ask a follow-up, pass back the conversation_id from the previous answer.
If PizzaPulse asks a clarifying question, ask the user, then call again with their reply."""


class PizzaPulseError(ToolError):
    """The PizzaPulse API refused or failed; the message is safe to show the user.

    A ``ToolError`` reaches the assistant with its message (other exceptions are hidden).
    """


Opener = Callable[..., Any]


class PizzaPulseClient:
    """Minimal ``/api/v1`` client (standard library only)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_s: float = TIMEOUT_S,
        opener: Opener | None = None,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("PIZZAPULSE_URL must start with https:// or http://")
        if not token.startswith("ppat_"):
            raise ValueError("PIZZAPULSE_TOKEN must be a PizzaPulse API token (ppat_...)")
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout_s = timeout_s
        self._open = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        return f"PizzaPulseClient(base_url={self._base!r}, token=***)"

    def me(self) -> dict[str, Any]:
        """The token owner and their stores."""
        return self._request("GET", "/api/v1/me")

    def ask(self, question: str, conversation_id: str | None = None) -> dict[str, Any]:
        """Ask one question."""
        body: dict[str, Any] = {"question": question}
        if conversation_id:
            body["conversation_id"] = conversation_id
        return self._request("POST", "/api/v1/ask", body)

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            self._base + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "pizzapulse-mcp/1",
            },
        )
        try:
            with self._open(request, timeout=self._timeout_s) as response:
                return dict(json.loads(response.read().decode()))
        except urllib.error.HTTPError as exc:
            message = _error_message(exc)
            if exc.code == 401:
                raise PizzaPulseError(
                    "PizzaPulse rejected the API token (missing, expired or revoked). "
                    "Create a new one on the PizzaPulse 'API tokens' page."
                ) from exc
            raise PizzaPulseError(message or f"PizzaPulse returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PizzaPulseError(f"Couldn't reach PizzaPulse at {self._base}.") from exc
        except ValueError as exc:
            raise PizzaPulseError("PizzaPulse sent a response that isn't JSON.") from exc


def _error_message(exc: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(exc.read().decode()).get("message", ""))
    except (ValueError, AttributeError, OSError):
        return ""


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def format_answer(data: dict[str, Any]) -> str:
    """An answer as compact Markdown for the assistant: text, table, assumptions, SQL."""
    status = data.get("status", "failed")
    parts = [str(data.get("answer", "")).strip()]
    if status == "clarify":
        parts.insert(0, "PizzaPulse needs more detail (ask the user, then call again):")
    elif status in ("refused", "failed"):
        parts.insert(0, f"PizzaPulse could not answer ({status}):")
    columns: Sequence[str] = data.get("columns") or []
    rows: Sequence[Sequence[Any]] = data.get("rows") or []
    if columns and rows:
        table = [
            "| " + " | ".join(_cell(c) for c in columns) + " |",
            "|" + "---|" * len(columns),
        ]
        table += ["| " + " | ".join(_cell(v) for v in r) + " |" for r in rows[:TABLE_ROWS]]
        if len(rows) > TABLE_ROWS or data.get("truncated"):
            table.append(f"(first {min(len(rows), TABLE_ROWS)} of {len(rows)}+ rows)")
        parts.append("\n".join(table))
    if data.get("assumptions"):
        parts.append("Assumptions:\n" + "\n".join(f"- {a}" for a in data["assumptions"]))
    if data.get("sql"):
        parts.append(f"SQL (validated, read-only):\n```sql\n{data['sql']}\n```")
    if data.get("follow_ups"):
        parts.append("Possible follow-ups: " + "; ".join(data["follow_ups"]))
    if data.get("conversation_id"):
        parts.append(f"conversation_id: {data['conversation_id']} (pass it back for a follow-up)")
    return "\n\n".join(p for p in parts if p)


def build_server(client: PizzaPulseClient) -> MCPServer:
    """The MCP server with PizzaPulse's tools, bound to one API client."""
    server = MCPServer("PizzaPulse", instructions=INSTRUCTIONS, version="1.0.0")
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)

    @server.tool(annotations=read_only)
    def ask_pizzapulse(question: str, conversation_id: str | None = None) -> str:
        """Ask PizzaPulse a plain-English question about the user's stores (sales, orders,
        items, deliveries, promotions...). Returns the answer, a data table, the assumptions
        and the read-only SQL it ran. Pass conversation_id from an earlier answer to ask a
        follow-up."""
        if not question.strip():
            raise PizzaPulseError("Ask a question, e.g. 'How many pizzas did we sell last week?'")
        return format_answer(client.ask(question.strip()[:1000], conversation_id))

    @server.tool(annotations=read_only)
    def list_my_stores() -> list[str]:
        """The stores the user's PizzaPulse account can see."""
        return [str(s) for s in client.me().get("stores", [])]

    return server


def main(argv: Sequence[str] | None = None) -> int:
    """Run over stdio. Logs go to stderr (stdout carries the protocol)."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        client = PizzaPulseClient(
            os.environ.get("PIZZAPULSE_URL", "http://127.0.0.1:5000"),
            os.environ.get("PIZZAPULSE_TOKEN", ""),
        )
    except ValueError as exc:
        print(f"pizzapulse-mcp: {exc}", file=sys.stderr)  # noqa: T201 - CLI start-up error
        return 2
    build_server(client).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
