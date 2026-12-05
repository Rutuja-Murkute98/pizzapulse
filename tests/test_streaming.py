"""Live progress: ``PizzaPulseAgent.ask_stream`` and ``POST /api/chat/stream``."""

from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest
from agent_fakes import FakeExecutor, make_agent, rows_handler
from test_agent_graph import BOTH, QUESTION, ask, happy_llm
from test_web import ENV, PASSWORD, FakeBackend, FakeRepository

from pizzapulse.agent import PROGRESS_LABELS, AgentResponse, Progress
from pizzapulse.agent.llm import LLMUnavailableError
from pizzapulse.config import load_settings
from pizzapulse.db import QueryExecutionError
from pizzapulse.web import create_app
from pizzapulse.web.api import sse


def _stream(agent, question=QUESTION):  # type: ignore[no-untyped-def]
    from agent_fakes import NOW

    return list(agent.ask_stream(question, BOTH, now=NOW, request_id="req-1"))


# ------------------------------------------------------------------------------- agent
def test_progress_steps_in_order_then_the_response() -> None:
    executor = FakeExecutor(rows_handler(("pizzas_sold",), [(Decimal(1306),)]))
    items = _stream(make_agent(happy_llm(), executor))
    steps = [i.step for i in items if isinstance(i, Progress)]
    assert steps == ["understand", "resolve", "generate", "validate", "execute", "explain"]
    assert all(i.label == PROGRESS_LABELS[i.step] for i in items if isinstance(i, Progress))
    final = items[-1]
    assert isinstance(final, AgentResponse) and final.status == "answered"


def test_stream_and_ask_give_the_same_response() -> None:
    handler = rows_handler(("pizzas_sold",), [(Decimal(1306),)])
    streamed = _stream(make_agent(happy_llm(), FakeExecutor(handler)))[-1]
    plain = ask(make_agent(happy_llm(), FakeExecutor(handler)))
    assert streamed == plain


def test_repair_is_announced_with_the_attempt_number() -> None:
    from agent_fakes import draft

    calls = {"n": 0}

    def flaky(query, scope):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 1:  # the first generated query fails; the repaired one works
            raise QueryExecutionError('column "pizza" does not exist')
        return rows_handler(("n",), [(1,)])(query, scope)

    llm = happy_llm(repair_sql=[draft("SELECT 1 AS n FROM orders")])
    items = _stream(make_agent(llm, FakeExecutor(flaky)))
    repairs = [i for i in items if isinstance(i, Progress) and i.step == "repair"]
    assert len(repairs) == 1 and repairs[0].attempt == 1
    assert isinstance(items[-1], AgentResponse) and items[-1].status == "answered"


def test_failures_stop_progress_and_still_end_with_a_response() -> None:
    llm = happy_llm(generate_sql=[LLMUnavailableError("down")])
    items = _stream(make_agent(llm, FakeExecutor(rows_handler(("n",), [(1,)]))))
    steps = [i.step for i in items if isinstance(i, Progress)]
    assert steps == ["understand", "resolve", "generate"]
    assert isinstance(items[-1], AgentResponse) and items[-1].status == "failed"


# --------------------------------------------------------------------------------- API
@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def repo() -> FakeRepository:
    return FakeRepository()


@pytest.fixture
def client(repo: FakeRepository, backend: FakeBackend):  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    return create_app(settings, repository=repo, backend=backend).test_client()


def _login_token(client) -> str:  # type: ignore[no-untyped-def]
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    client.post("/login", data={"username": "priya", "password": PASSWORD, "csrf": token})
    page = client.get("/chat").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)  # type: ignore[union-attr]


def _events(body: str) -> list[tuple[str, dict]]:  # type: ignore[type-arg]
    out = []
    for frame in filter(None, body.split("\n\n")):
        lines = dict(line.split(": ", 1) for line in frame.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_stream_endpoint_sends_progress_then_the_answer(client, repo) -> None:  # type: ignore[no-untyped-def]
    token = _login_token(client)
    response = client.post(
        "/api/chat/stream", json={"question": "How many?"}, headers={"X-CSRF-Token": token}
    )
    assert response.status_code == 200 and response.mimetype == "text/event-stream"
    assert response.headers["Cache-Control"] == "no-store"
    events = _events(response.get_data(as_text=True))
    assert [e for e, _ in events] == ["progress"] * 4 + ["answer"]
    assert events[0][1] == {
        "step": "understand",
        "label": PROGRESS_LABELS["understand"],
        "attempt": 0,
    }
    answer = events[-1][1]
    assert answer["status"] == "answered" and answer["turn_id"] == 1 and answer["rows"]
    assert repo.turns[0][2] == "How many?"  # the turn is saved, like /api/chat


def test_stream_answer_matches_the_plain_endpoint(client) -> None:  # type: ignore[no-untyped-def]
    token = _login_token(client)
    headers = {"X-CSRF-Token": token}
    plain = client.post("/api/chat", json={"question": "Q"}, headers=headers).get_json()
    streamed = _events(
        client.post("/api/chat/stream", json={"question": "Q"}, headers=headers).get_data(
            as_text=True
        )
    )[-1][1]
    for key in ("turn_id", "request_id"):
        plain.pop(key), streamed.pop(key)
    assert streamed == plain


def test_error_after_the_stream_started_is_an_error_event(client, backend) -> None:  # type: ignore[no-untyped-def]
    backend.fail_mid_stream = True
    token = _login_token(client)
    body = client.post(
        "/api/chat/stream", json={"question": "Q"}, headers={"X-CSRF-Token": token}
    ).get_data(as_text=True)
    events = _events(body)
    assert events[-1][0] == "error" and events[-1][1]["error"] == "internal"
    assert "secret internal detail" not in body


@pytest.mark.parametrize(
    ("body", "status"), [({"question": ""}, 400), ({"question": "x" * 1001}, 400)]
)
def test_bad_requests_are_plain_json_errors(client, body, status) -> None:  # type: ignore[no-untyped-def]
    token = _login_token(client)
    response = client.post("/api/chat/stream", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == status and response.is_json


def test_stream_needs_login_csrf_and_respects_rate_limit(repo, backend) -> None:  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "1"})
    client = create_app(settings, repository=repo, backend=backend).test_client()
    assert client.post("/api/chat/stream", json={"question": "Q"}).status_code == 401
    token = _login_token(client)
    assert (
        client.post(
            "/api/chat/stream", json={"question": "Q"}, headers={"X-CSRF-Token": "nope"}
        ).status_code
        == 403
    )
    headers = {"X-CSRF-Token": token}
    assert (
        client.post("/api/chat/stream", json={"question": "Q"}, headers=headers).status_code == 200
    )
    limited = client.post("/api/chat/stream", json={"question": "Q"}, headers=headers)
    assert limited.status_code == 429 and limited.is_json


def test_sse_format() -> None:
    assert sse("progress", {"label": "Writing the SQL…"}) == (
        'event: progress\ndata: {"label":"Writing the SQL…"}\n\n'
    )
