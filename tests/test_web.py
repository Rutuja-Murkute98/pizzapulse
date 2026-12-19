"""Flask app tests with a fake repository and backend (no database, no LLM)."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from werkzeug.security import generate_password_hash

from pizzapulse.agent import PROGRESS_LABELS, AgentResponse, LLMUsage, Progress, Turn
from pizzapulse.agent.schemas import Chart
from pizzapulse.config import ConfigError, load_settings
from pizzapulse.db import StoreScope
from pizzapulse.web import create_app
from pizzapulse.web.repository import (
    MAX_SAVED_QUESTIONS,
    ConversationSummary,
    Manager,
    PastTurn,
    SavedQuestion,
    question_key,
)

PASSWORD = "correct-horse-battery"
ENV = {
    "POSTGRES_DB": "pp",
    "DB_READONLY_USER": "ro",
    "DB_APP_USER": "app",
    "FLASK_SECRET_KEY": "x" * 48,
    "CHAT_REQUESTS_PER_MINUTE": "3",
}


class FakeRepository:
    def __init__(self) -> None:
        self.managers = {
            1: (Manager(1, "priya", "Priya Reddy", "store_manager", True), [1]),
            2: (Manager(2, "area", "Ananya Sharma", "area_manager", True), [1, 2, 3]),
            3: (Manager(3, "old", "Old Account", "store_manager", False), [1]),
            4: (Manager(4, "nostore", "No Store", "store_manager", True), []),
        }
        self.hash = generate_password_hash(PASSWORD)
        self.turns: list[tuple[int, str, str, str, str | None, str]] = []
        self.turn_details: list[tuple[str, tuple[str, ...]]] = []
        self.logins: list[int] = []
        self.saved: list[tuple[int, SavedQuestion]] = []
        self.healthy = True

    def find_by_username(self, username: str):  # type: ignore[no-untyped-def]
        for m, _ in self.managers.values():
            if m.username == username.lower():
                return m, self.hash
        return None

    def get_manager(self, manager_id: int) -> Manager | None:
        found = self.managers.get(manager_id)
        return found[0] if found else None

    def store_ids(self, manager_id: int) -> list[int]:
        return list(self.managers[manager_id][1])

    def record_login(self, manager_id: int) -> None:
        self.logins.append(manager_id)

    def recent_turns(self, manager_id: int, conversation_id: str, limit: int) -> list[Turn]:
        rows = [t for t in self.turns if t[0] == manager_id and t[1] == conversation_id]
        return [Turn(q, sql, a) for _, _, q, _, sql, a in rows[-limit:]]

    def save_turn(  # type: ignore[no-untyped-def]
        self,
        manager_id,
        conversation_id,
        question,
        status,
        sql,
        answer_summary,
        *,
        standalone_question="",
        assumptions=(),
    ):
        self.turns.append((manager_id, conversation_id, question, status, sql, answer_summary))
        self.turn_details.append((standalone_question, tuple(assumptions)))
        return len(self.turns)

    # saved questions and history (in memory)
    def saved_questions(self, manager_id: int) -> list[SavedQuestion]:
        return [s for m, s in reversed(self.saved) if m == manager_id]

    def save_question(self, manager_id: int, question: str) -> SavedQuestion | None:
        text = " ".join(question.split())
        for m, s in self.saved:
            if m == manager_id and question_key(s.question) == question_key(text):
                return s
        if sum(m == manager_id for m, _ in self.saved) >= MAX_SAVED_QUESTIONS:
            return None
        item = SavedQuestion(len(self.saved) + 1, text, datetime(2026, 11, 20, tzinfo=UTC))
        self.saved.append((manager_id, item))
        return item

    def delete_saved_question(self, manager_id: int, saved_id: int) -> bool:
        before = len(self.saved)
        self.saved = [
            (m, s) for m, s in self.saved if not (m == manager_id and s.saved_id == saved_id)
        ]
        return len(self.saved) < before

    def conversations(self, manager_id: int, limit: int) -> list[ConversationSummary]:
        out: dict[str, list[str]] = {}
        for m, cid, q, *_ in self.turns:
            if m == manager_id:
                out.setdefault(cid, []).append(q)
        when = datetime(2026, 11, 20, tzinfo=UTC)
        items = [ConversationSummary(cid, qs[0], when, len(qs)) for cid, qs in out.items()]
        return list(reversed(items))[:limit]

    def conversation_turns(
        self, manager_id: int, conversation_id: str, limit: int
    ) -> list[PastTurn]:
        when = datetime(2026, 11, 20, tzinfo=UTC)
        return [
            PastTurn(q, st, a, when)
            for m, cid, q, st, _sql, a in self.turns
            if m == manager_id and cid == conversation_id
        ][:limit]

    def ping(self) -> bool:
        return self.healthy


class FakeBackend:
    demo_mode = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, StoreScope, list[Turn], str]] = []
        self.raise_error = False
        self.fail_mid_stream = False
        self.step_delay_s = 0.0

    def ask(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> AgentResponse:
        if self.raise_error:
            raise RuntimeError("secret internal detail")
        self.calls.append((question, scope, list(history), request_id))
        return AgentResponse(
            request_id=request_id,
            status="answered",
            answer="You sold 42 pizzas.",
            sql="SELECT 42 LIMIT 500",
            assumptions=["'last week' = Mon 2 Nov to Sun 8 Nov 2026"],
            columns=["day", "revenue"],
            rows=[(date(2026, 11, 2), Decimal("1234.50"))],
            chart=Chart(type="bar", x="day", y=("revenue",)),
            usage=[LLMUsage("understand", "m", 10, 2, 8, 0, 1.0)],
        )

    def ask_stream(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> Iterator[Progress | AgentResponse]:
        for step in ("understand", "generate", "execute", "explain"):
            if self.step_delay_s:
                time.sleep(self.step_delay_s)
            yield Progress(step, PROGRESS_LABELS[step])
            if self.fail_mid_stream and step == "execute":
                raise RuntimeError("secret internal detail")
        yield self.ask(question, scope, history, request_id)

    def store_names(self, scope: StoreScope) -> list[str]:
        names = {1: "Banjara Hills", 2: "Jubilee Hills", 3: "Gachibowli"}
        return [names[i] for i in scope.store_ids]

    def healthy(self) -> bool:
        return True

    def db_columns(self):  # type: ignore[no-untyped-def]
        """The documented columns, i.e. a database with no drift."""
        from pizzapulse.semantic import load_catalog
        from pizzapulse.semantic.drift import PG_TYPES, DbColumn

        return [
            DbColumn(t.name, c.name, PG_TYPES[c.type])
            for t in load_catalog().tables
            for c in t.columns
        ]


@pytest.fixture
def repo() -> FakeRepository:
    return FakeRepository()


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def client(repo: FakeRepository, backend: FakeBackend):  # type: ignore[no-untyped-def]
    app = create_app(load_settings(ENV), repository=repo, backend=backend)
    return app.test_client()


def _csrf(client) -> str:  # type: ignore[no-untyped-def]
    html = client.get("/login").get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]


def _login(client, username: str = "priya", password: str = PASSWORD):  # type: ignore[no-untyped-def]
    token = _csrf(client)
    return client.post("/login", data={"username": username, "password": password, "csrf": token})


def _api_csrf(client) -> str:  # type: ignore[no-untyped-def]
    html = client.get("/chat").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)  # type: ignore[union-attr]


def _ask(client, question: str = "How many pizzas?", token: str | None = None):  # type: ignore[no-untyped-def]
    token = token if token is not None else _api_csrf(client)
    return client.post("/api/chat", json={"question": question}, headers={"X-CSRF-Token": token})


# ----------------------------------------------------------------------------- startup
def test_weak_secret_key_refused(repo, backend) -> None:  # type: ignore[no-untyped-def]
    for secret in ("short", "change-me-to-a-long-random-string-xxxxxxxxxxxxxxxx"):
        with pytest.raises(ConfigError, match="FLASK_SECRET_KEY"):
            create_app(
                load_settings({**ENV, "FLASK_SECRET_KEY": secret}), repository=repo, backend=backend
            )


def test_health(client, repo) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/health").get_json() == {"status": "ok", "database": "ok"}
    repo.healthy = False
    response = client.get("/health")
    assert response.status_code == 503 and response.get_json()["database"] == "down"


def test_security_headers_and_cookie_flags(client) -> None:  # type: ignore[no-untyped-def]
    response = client.get("/login")
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Request-ID"]
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie


# ------------------------------------------------------------------------------- login
def test_pages_require_login(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/").headers["Location"].endswith("/login")
    assert client.get("/chat").headers["Location"].endswith("/login")


def test_login_success_and_chat_page(client, repo) -> None:  # type: ignore[no-untyped-def]
    response = _login(client)
    assert response.status_code == 302 and response.headers["Location"].endswith("/chat")
    assert repo.logins == [1]
    page = client.get("/chat").get_data(as_text=True)
    assert "Priya Reddy" in page and "Banjara Hills" in page and "Jubilee Hills" not in page
    assert "Enter to send" not in page
    assert page.count('class="chip"') == 4
    assert "photo-bg" in page and 'class="floaters"' not in page  # still photo, no floating pizzas


def test_login_page_uses_real_photos_and_no_error_animation(client) -> None:  # type: ignore[no-untyped-def]
    page = client.get("/login").get_data(as_text=True)
    assert "img/photos/hero.jpg" in page and "img/photos/float-1.jpg" in page
    failed = _login(client, "priya", "wrong").get_data(as_text=True)
    assert "auth-card still" in failed  # just the message: no entrance animation re-played
    assert "<script>" not in page  # no inline scripts (CSP)


@pytest.mark.parametrize(
    ("username", "password"), [("priya", "wrong"), ("nobody", PASSWORD), ("old", PASSWORD)]
)
def test_failed_logins_look_the_same(client, username, password) -> None:  # type: ignore[no-untyped-def]
    response = _login(client, username, password)
    assert response.status_code == 401
    assert "username and password don&#39;t match" in response.get_data(as_text=True)


def test_login_needs_csrf(client) -> None:  # type: ignore[no-untyped-def]
    client.get("/login")
    response = client.post("/login", data={"username": "priya", "password": PASSWORD})
    assert response.status_code == 400


def test_login_is_rate_limited(client) -> None:  # type: ignore[no-untyped-def]
    statuses = [_login(client, "priya", "wrong").status_code for _ in range(11)]
    assert statuses[:10] == [401] * 10 and statuses[10] == 429


def test_logout(client) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    token = _api_csrf(client)
    client.post("/logout", data={"csrf": token})
    assert client.get("/chat").status_code == 302


def test_deactivated_manager_is_logged_out(client, repo) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    old = repo.managers[1][0]
    repo.managers[1] = (Manager(1, old.username, old.display_name, old.manager_role, False), [1])
    assert client.get("/chat").status_code == 302
    assert client.post("/api/chat", json={"question": "x"}).status_code == 401


# --------------------------------------------------------------------------------- api
def test_api_requires_login(client) -> None:  # type: ignore[no-untyped-def]
    response = client.post("/api/chat", json={"question": "hi"})
    assert response.status_code == 401 and response.get_json()["error"] == "not_logged_in"


def test_api_requires_csrf_header(client) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    assert _ask(client, token="").status_code == 403
    assert _ask(client, token="forged").status_code == 403


@pytest.mark.parametrize(
    "body", [{}, {"question": ""}, {"question": 42}, ["x"], {"question": "x" * 1001}]
)
def test_api_rejects_bad_bodies(client, body) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    token = _api_csrf(client)
    response = client.post("/api/chat", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == 400


def test_api_answer(client, backend, repo) -> None:  # type: ignore[no-untyped-def]
    _login(client, "area")
    response = _ask(client, "  How many pizzas?  ")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "answered" and body["answer"] == "You sold 42 pizzas."
    assert body["rows"] == [["2026-11-02", 1234.5]] and body["columns"] == ["day", "revenue"]
    assert body["chart"] == {"type": "bar", "x": "day", "y": ["revenue"]}
    assert body["demo_mode"] is True and body["usage"]["llm_calls"] == 1
    question, scope, history, request_id = backend.calls[0]
    assert question == "How many pizzas?"
    assert scope == StoreScope.of([1, 2, 3])  # from the repository, never from the request
    assert history == [] and request_id == body["request_id"]
    assert repo.turns[0][2:5] == ("How many pizzas?", "answered", "SELECT 42 LIMIT 500")


def test_scope_cannot_be_set_by_the_client(client, backend) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    token = _api_csrf(client)
    client.post(
        "/api/chat",
        json={"question": "sales", "store_ids": [1, 2, 3, 4]},
        headers={"X-CSRF-Token": token},
    )
    assert backend.calls[0][1] == StoreScope.of([1])


def test_follow_ups_get_history_and_new_chat_resets_it(client, backend) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    token = _api_csrf(client)
    _ask(client, "first", token)
    _ask(client, "second", token)
    assert [t.question for t in backend.calls[1][2]] == ["first"]
    client.post("/api/conversation/reset", headers={"X-CSRF-Token": token})
    _ask(client, "third", token)
    assert backend.calls[2][2] == []


def test_chat_is_rate_limited(client) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    token = _api_csrf(client)
    statuses = [_ask(client, "q", token).status_code for _ in range(4)]
    assert statuses == [200, 200, 200, 429]
    response = _ask(client, "q", token)
    assert int(response.headers["Retry-After"]) > 0


def test_manager_without_stores(client) -> None:  # type: ignore[no-untyped-def]
    _login(client, "nostore")
    assert _ask(client).status_code == 403


def test_unexpected_errors_hide_details(client, backend) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    backend.raise_error = True
    response = _ask(client)
    assert response.status_code == 500
    assert "secret internal detail" not in response.get_data(as_text=True)
    assert response.get_json()["error"] == "internal"


def test_unknown_api_route_is_json(client) -> None:  # type: ignore[no-untyped-def]
    response = client.get("/api/nope")
    assert response.status_code == 404 and response.get_json()["error"] == "not_found"


def test_chat_page_labels_demo_mode(client, backend) -> None:  # type: ignore[no-untyped-def]
    """Demo answers come from canned example queries, so the page must say so."""
    _login(client)
    assert 'class="demo-pill"' in client.get("/chat").get_data(as_text=True)
    backend.demo_mode = False
    assert 'class="demo-pill"' not in client.get("/chat").get_data(as_text=True)


def test_history_redacts_contact_details(client, repo):
    _login(client, "area")
    assert _ask(client, "Sales for me@example.org or +91 98765 43210?").status_code == 200
    assert repo.turns[-1][2] == "Sales for [redacted] or [redacted]?"
