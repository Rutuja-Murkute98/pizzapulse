"""The PizzaPulse MCP server (pizzapulse.mcp_server), tested with the SDK's in-memory client."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp import Client  # noqa: E402

from pizzapulse.mcp_server import (  # noqa: E402
    PizzaPulseClient,
    PizzaPulseError,
    build_server,
    format_answer,
)

TOKEN = "ppat_" + "a" * 43
ANSWER = {
    "status": "answered",
    "answer": "You sold 1,306 pizzas last week.",
    "columns": ["store", "pizzas_sold"],
    "rows": [["Banjara | Hills", 1306]],
    "assumptions": ["'last week' = Mon 9 Nov to Sun 15 Nov 2026"],
    "sql": "SELECT 1 LIMIT 500",
    "follow_ups": ["Show this by day"],
    "conversation_id": "7f1c0c55-0000-4000-8000-000000000000",
}


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FakeOpener:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: float) -> Any:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return FakeResponse(json.dumps(outcome).encode())


def _http(code: int, message: str = "") -> urllib.error.HTTPError:
    body = io.BytesIO(json.dumps({"message": message}).encode())
    return urllib.error.HTTPError("http://x", code, "err", {}, body)  # type: ignore[arg-type]


def _client(*outcomes: Any) -> tuple[PizzaPulseClient, FakeOpener]:
    opener = FakeOpener(*outcomes)
    return PizzaPulseClient("https://pp.example.com/", TOKEN, opener=opener), opener


# ------------------------------------------------------------------------------- client
def test_client_sends_the_token_and_question() -> None:
    client, opener = _client(ANSWER)
    client.ask("How many pizzas?", "7f1c0c55-0000-4000-8000-000000000000")
    req = opener.requests[0]
    assert req.full_url == "https://pp.example.com/api/v1/ask" and req.get_method() == "POST"
    assert req.get_header("Authorization") == f"Bearer {TOKEN}"
    assert json.loads(req.data) == {
        "question": "How many pizzas?",
        "conversation_id": "7f1c0c55-0000-4000-8000-000000000000",
    }
    assert TOKEN not in repr(client)


@pytest.mark.parametrize(
    ("url", "token"), [("ftp://x", TOKEN), ("https://x", ""), ("https://x", "sk-not-ours")]
)
def test_client_config_is_checked(url: str, token: str) -> None:
    with pytest.raises(ValueError):
        PizzaPulseClient(url, token)


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (_http(401), "rejected the API token"),
        (_http(429, "Too many questions. Try again in 12s."), "Try again in 12s"),
        (_http(500), "HTTP 500"),
        (urllib.error.URLError("down"), "Couldn't reach PizzaPulse"),
    ],
)
def test_client_errors_are_readable(error: Exception, text: str) -> None:
    client, _ = _client(error)
    with pytest.raises(PizzaPulseError, match=text):
        client.ask("q")


def test_format_answer_has_table_assumptions_sql_and_conversation() -> None:
    text = format_answer(ANSWER)
    assert text.startswith("You sold 1,306 pizzas")
    assert "| store | pizzas_sold |" in text and "Banjara \\| Hills" in text
    assert "```sql\nSELECT 1 LIMIT 500\n```" in text
    assert "conversation_id: 7f1c0c55" in text and "Show this by day" in text
    clarify = format_answer({"status": "clarify", "answer": "Which store?"})
    assert clarify.startswith("PizzaPulse needs more detail")


# ------------------------------------------------------------------------ MCP protocol
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_tools_are_listed_as_read_only() -> None:
    client, _ = _client()
    async with Client(build_server(client)) as mcp:
        tools = {t.name: t for t in (await mcp.list_tools()).tools}
    assert set(tools) == {"ask_pizzapulse", "list_my_stores"}
    ask = tools["ask_pizzapulse"]
    assert ask.annotations is not None and ask.annotations.read_only_hint is True
    assert ask.input_schema["required"] == ["question"]


@pytest.mark.anyio
async def test_ask_tool_returns_the_formatted_answer() -> None:
    client, opener = _client(ANSWER)
    async with Client(build_server(client)) as mcp:
        result = await mcp.call_tool("ask_pizzapulse", {"question": "How many pizzas?"})
    assert not result.is_error
    assert "You sold 1,306 pizzas" in result.content[0].text  # type: ignore[union-attr]
    assert json.loads(opener.requests[0].data) == {"question": "How many pizzas?"}


@pytest.mark.anyio
async def test_stores_tool() -> None:
    client, _ = _client({"stores": ["Banjara Hills", "Jubilee Hills"]})
    async with Client(build_server(client)) as mcp:
        result = await mcp.call_tool("list_my_stores", {})
    assert not result.is_error
    assert "Banjara Hills" in json.dumps(result.model_dump(mode="json"))


@pytest.mark.anyio
async def test_api_errors_become_tool_errors() -> None:
    client, _ = _client(_http(401))
    async with Client(build_server(client)) as mcp:
        result = await mcp.call_tool("ask_pizzapulse", {"question": "How many pizzas?"})
    assert result.is_error
    assert "rejected the API token" in result.content[0].text  # type: ignore[union-attr]
