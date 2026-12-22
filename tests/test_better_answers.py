"""Tier 3 phase 1: follow-ups, pie charts, compare with the previous period, saved questions,
and conversation history."""

from __future__ import annotations

import os
import re
import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from agent_fakes import FakeExecutor, explanation, make_agent, rows_handler
from test_agent_graph import QUESTION, ask, happy_llm
from test_web import ENV, PASSWORD, FakeBackend, FakeRepository

from pizzapulse.agent import AgentResponse
from pizzapulse.agent.nodes import clean_follow_ups
from pizzapulse.config import load_settings
from pizzapulse.semantic.dates import DateRange, find_date_phrases, resolve_date_phrase
from pizzapulse.web import create_app
from pizzapulse.web.repository import MAX_SAVED_QUESTIONS
from pizzapulse.web.serialize import chat_response, compare_question

IST = ZoneInfo("Asia/Kolkata")


# ----------------------------------------------------------------------------- agent
def test_follow_ups_are_cleaned() -> None:
    out = clean_follow_ups(
        [
            "  Show this by store ",
            "show this BY store",
            QUESTION,
            "",
            "x" * 200,
            "Which day was busiest?",
            "What about last month?",
            "One too many?",
        ],
        QUESTION,
    )
    assert out == ["Show this by store", "Which day was busiest?", "What about last month?"]


def _with_follow_ups(chart: str = "none", y: tuple[str, ...] = ()) -> dict:  # type: ignore[type-arg]
    data = explanation("Banjara sold 42 pizzas.", chart=chart, x="channel" if y else "", y=y)
    data["follow_ups"] = ["Show this by day", "Compare with Jubilee Hills"]
    return data


def test_explain_follow_ups_reach_the_response() -> None:
    llm = happy_llm(explain=[_with_follow_ups()])
    r = ask(make_agent(llm, FakeExecutor(rows_handler(("pizzas_sold",), [(42,)]))))
    assert r.follow_ups == ["Show this by day", "Compare with Jubilee Hills"]
    assert len(r.periods) == 1 and r.periods[0].phrase == "last week"


@pytest.mark.parametrize(
    ("y", "expected"),
    [(("orders",), "pie"), (("orders", "revenue"), "bar")],
)
def test_pie_needs_exactly_one_series(y: tuple[str, ...], expected: str) -> None:
    llm = happy_llm(explain=[_with_follow_ups("pie", y)])
    handler = rows_handler(
        ("channel", "orders", "revenue"), [("app", 10, 1.0), ("walk_in", 5, 2.0)]
    )
    r = ask(make_agent(llm, FakeExecutor(handler)))
    assert r.chart is not None and r.chart.type == expected


def test_demo_llm_suggests_follow_ups() -> None:
    from pizzapulse.agent import DemoLLM
    from pizzapulse.agent.llm import LLMRequest

    user = (
        "<question>\nWhat were my sales yesterday?\n</question>\n"
        '<result>\n{"columns": ["revenue"], "rows": [[10]]}\n</result>'
    )
    out = DemoLLM().complete(LLMRequest("explain", "", user, {})).data
    assert out["follow_ups"] and "What were my sales yesterday?" not in out["follow_ups"]


# ------------------------------------------------------------------ compare question
def _response(periods: list[DateRange], status: str = "answered") -> AgentResponse:
    return AgentResponse(
        request_id="r",
        status=status,  # type: ignore[arg-type]
        answer="a",
        standalone_question="How many pizzas did Banjara Hills sell last week?",
        periods=periods,
    )


NOW = datetime(2026, 11, 16, 9, 0, tzinfo=IST)


def test_compare_question_uses_explicit_dates_the_resolver_reads() -> None:
    last_week = resolve_date_phrase("last week", NOW)
    text = compare_question(_response([last_week]))
    assert text == (
        "How many pizzas did Banjara Hills sell last week? Compare from 2026-11-09 to "
        "2026-11-15, and from 2026-11-02 to 2026-11-08."
    )
    ranges = [resolve_date_phrase(p, NOW) for p in find_date_phrases(text)]
    assert [(r.start, r.end) for r in ranges if "from" in r.phrase] == [
        (date(2026, 11, 9), date(2026, 11, 16)),
        (date(2026, 11, 2), date(2026, 11, 9)),
    ]


@pytest.mark.parametrize(
    ("phrases", "status"),
    [
        (["today"], "answered"),  # partial day
        (["all time"], "answered"),  # too long
        (["last week", "yesterday"], "answered"),  # two ranges already
        ([], "answered"),
        (["last week"], "clarify"),
    ],
)
def test_no_compare_question_when_it_would_not_make_sense(phrases, status) -> None:  # type: ignore[no-untyped-def]
    periods = [resolve_date_phrase(p, NOW) for p in phrases]
    assert compare_question(_response(periods, status)) is None


def test_chat_body_has_follow_ups_compare_and_question() -> None:
    response = _response([resolve_date_phrase("last week", NOW)])
    response.follow_ups = ["Show by day"]
    body = chat_response(response, demo_mode=False, turn_id=3)
    assert body["follow_ups"] == ["Show by day"]
    assert body["compare_question"].startswith("How many pizzas")
    assert body["question"] == response.standalone_question


# ------------------------------------------------------------------- saved & history
@pytest.fixture
def repo() -> FakeRepository:
    return FakeRepository()


@pytest.fixture
def client(repo: FakeRepository):  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    app = create_app(settings, repository=repo, backend=FakeBackend())
    c = app.test_client()
    html = c.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    c.post("/login", data={"username": "priya", "password": PASSWORD, "csrf": token})
    return c


def _token(client) -> str:  # type: ignore[no-untyped-def]
    page = client.get("/chat").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)  # type: ignore[union-attr]


def test_save_list_and_delete_questions(client, repo) -> None:  # type: ignore[no-untyped-def]
    h = {"X-CSRF-Token": _token(client)}
    first = client.post("/api/saved", json={"question": "Sales  yesterday?"}, headers=h)
    again = client.post("/api/saved", json={"question": "sales yesterday?"}, headers=h)
    assert first.status_code == 201 and again.get_json()["id"] == first.get_json()["id"]
    items = client.get("/api/saved").get_json()["items"]
    assert items == [{"id": 1, "question": "Sales yesterday?"}]
    assert client.delete("/api/saved/1", headers=h).status_code == 200
    assert client.get("/api/saved").get_json()["items"] == []
    assert client.delete("/api/saved/1", headers=h).status_code == 404


def test_saved_questions_are_private_and_limited(client, repo) -> None:  # type: ignore[no-untyped-def]
    from datetime import UTC

    from test_web import SavedQuestion  # same class the fake uses

    other = SavedQuestion(99, "Another manager's question", datetime(2026, 1, 1, tzinfo=UTC))
    repo.saved.append((2, other))
    h = {"X-CSRF-Token": _token(client)}
    assert client.get("/api/saved").get_json()["items"] == []
    assert client.delete("/api/saved/99", headers=h).status_code == 404
    for i in range(MAX_SAVED_QUESTIONS):
        assert client.post("/api/saved", json={"question": f"Q {i}"}, headers=h).status_code == 201
    full = client.post("/api/saved", json={"question": "one more"}, headers=h)
    assert full.status_code == 409 and "up to 20" in full.get_json()["message"]


@pytest.mark.parametrize("body", [{}, {"question": "  "}, {"question": "x" * 1001}, ["q"]])
def test_bad_saved_requests(client, body) -> None:  # type: ignore[no-untyped-def]
    r = client.post("/api/saved", json=body, headers={"X-CSRF-Token": _token(client)})
    assert r.status_code == 400


def test_saved_needs_csrf_and_login(client) -> None:  # type: ignore[no-untyped-def]
    assert (
        client.post("/api/saved", json={"question": "q"}, headers={"X-CSRF-Token": "x"}).status_code
        == 403
    )
    anon = create_app(
        load_settings(ENV), repository=FakeRepository(), backend=FakeBackend()
    ).test_client()
    assert anon.get("/api/saved").status_code == 401
    assert anon.get("/api/conversations").status_code == 401


def test_history_lists_opens_and_continues_conversations(client, repo) -> None:  # type: ignore[no-untyped-def]
    h = {"X-CSRF-Token": _token(client)}
    client.post("/api/chat", json={"question": "First question"}, headers=h)
    client.post("/api/chat", json={"question": "Second question"}, headers=h)
    listing = client.get("/api/conversations").get_json()
    assert len(listing["items"]) == 1
    old = listing["items"][0]
    assert (
        old["title"] == "First question" and old["turns"] == 2 and old["id"] == listing["current"]
    )

    client.post("/api/conversation/reset", headers=h)
    client.post("/api/chat", json={"question": "New topic"}, headers=h)
    turns = client.get(f"/api/conversations/{old['id']}").get_json()["turns"]
    assert [t["question"] for t in turns] == ["First question", "Second question"]
    assert turns[0]["answer"] and turns[0]["status"] == "answered"

    assert (
        client.post(
            "/api/conversation/switch", json={"conversation_id": old["id"]}, headers=h
        ).status_code
        == 200
    )
    client.post("/api/chat", json={"question": "and a follow-up"}, headers=h)
    assert repo.turns[-1][1] == old["id"]  # the follow-up joined the old conversation


def test_other_managers_conversations_are_invisible(client, repo) -> None:  # type: ignore[no-untyped-def]
    theirs = str(uuid.uuid4())
    repo.turns.append((2, theirs, "Their question", "answered", "SELECT 1", "x"))
    h = {"X-CSRF-Token": _token(client)}
    assert client.get(f"/api/conversations/{theirs}").status_code == 404
    assert client.get("/api/conversations/not-a-uuid").status_code == 404
    switch = client.post("/api/conversation/switch", json={"conversation_id": theirs}, headers=h)
    assert switch.status_code == 404
    assert client.get("/api/conversations").get_json()["items"] == []


def test_chat_page_has_history_panel(client) -> None:  # type: ignore[no-untyped-def]
    page = client.get("/chat").get_data(as_text=True)
    assert 'id="history"' in page and 'id="history-btn"' in page


# ------------------------------------------------------------------------ PostgreSQL
@pytest.mark.integration
def test_pg_saved_questions_and_history() -> None:
    app_url, admin_url = os.getenv("TEST_APP_DATABASE_URL"), os.getenv("TEST_DATABASE_URL")
    if not (app_url and admin_url):
        pytest.skip("TEST_APP_DATABASE_URL and TEST_DATABASE_URL not set")
    import psycopg
    from psycopg_pool import ConnectionPool

    from pizzapulse.web.repository import PgRepository

    tag = uuid.uuid4().hex[:8]
    with ConnectionPool(app_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
        repo = PgRepository(pool)
        me = repo.create_signup(f"it_hist_{tag}", "IT History", "x", "store_manager", [])
        other = repo.create_signup(f"it_hist2_{tag}", "IT Other", "x", "store_manager", [])
        try:
            saved = repo.save_question(me, "Sales  yesterday?")
            assert saved is not None and saved.question == "Sales yesterday?"
            assert repo.save_question(me, "sales yesterday?").saved_id == saved.saved_id  # type: ignore[union-attr]
            assert [s.question for s in repo.saved_questions(me)] == ["Sales yesterday?"]
            assert repo.saved_questions(other) == []
            assert not repo.delete_saved_question(other, saved.saved_id)
            for i in range(MAX_SAVED_QUESTIONS - 1):
                assert repo.save_question(me, f"q {i}") is not None
            assert repo.save_question(me, "one too many") is None
            assert repo.delete_saved_question(me, saved.saved_id)

            cid = str(uuid.uuid4())
            repo.save_turn(me, cid, "First", "answered", "SELECT 1", "one")
            repo.save_turn(me, cid, "Second", "answered", "SELECT 2", "two")
            convs = repo.conversations(me, 10)
            assert [(c.conversation_id, c.title, c.turns) for c in convs] == [(cid, "First", 2)]
            assert [t.question for t in repo.conversation_turns(me, cid, 10)] == ["First", "Second"]
            assert repo.conversation_turns(other, cid, 10) == []
        finally:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute("DELETE FROM app.managers WHERE manager_id = ANY(%s)", ([me, other],))


def test_free_usage_distinguishes_retries_from_cooldown_skips() -> None:
    from pizzapulse.agent import LLMUsage

    response = _response([])
    response.usage = [
        LLMUsage(
            "generate_sql",
            "model",
            100,
            50,
            0,
            0,
            120,
            fallback_used=True,
            provider="groq",
            fallbacks=3,
            attempts=2,
        )
    ]
    usage = chat_response(response, demo_mode=False)["usage"]
    assert usage["llm_calls"] == 2
    assert usage["steps"] == [
        dict(
            step="generate_sql",
            model="model",
            provider="groq",
            input_tokens=100,
            output_tokens=50,
            latency_ms=120,
            fallbacks=3,
            attempts=2,
        )
    ]
