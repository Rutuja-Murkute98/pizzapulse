"""Feedback API, the chat response's turn id, and the admin page for learned examples."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime

import pytest
from test_web import ENV, PASSWORD, FakeBackend
from test_web_accounts import ADMIN_PASSWORD, AccountsRepo

from pizzapulse.config import load_settings
from pizzapulse.learning.store import LearnedExample
from pizzapulse.web import create_app

WHEN = datetime(2026, 11, 20, tzinfo=UTC)


class FakeLearning:
    def __init__(self) -> None:
        self.feedback: dict[int, tuple[int, int, str | None]] = {}
        self.proposed: list[int] = []
        self.owners = {1: 1, 2: 1, 3: 2}  # turn id -> manager id
        self.items = {
            5: LearnedExample(5, "Sales last week?", "SELECT 1", "", "pending", WHEN, "Priya", 2),
            6: LearnedExample(6, "Bad one", "DELETE FROM orders", "", "pending", WHEN),
            7: LearnedExample(7, "Top pizzas?", "SELECT 2", "", "approved", WHEN),
        }
        self.decisions: list[tuple[int, str, int]] = []

    def record_feedback(
        self, manager_id: int, turn_id: int, rating: int, comment: str | None
    ) -> bool:
        if self.owners.get(turn_id) != manager_id:
            return False
        self.feedback[turn_id] = (manager_id, rating, comment)
        return True

    def propose_example(self, manager_id: int, turn_id: int) -> bool:
        self.proposed.append(turn_id)
        return True

    def examples(self, status: str) -> list[LearnedExample]:
        return [e for e in self.items.values() if e.status == status]

    def get_example(self, example_id: int) -> LearnedExample | None:
        return self.items.get(example_id)

    def set_example_status(
        self, example_id: int, status: str, decided_by: int, *, from_statuses: Iterable[str]
    ) -> bool:
        ex = self.items[example_id]
        if ex.status not in from_statuses:
            return False
        self.items[example_id] = LearnedExample(
            ex.example_id, ex.question, ex.sql, ex.context, status, ex.created_at
        )
        self.decisions.append((example_id, status, decided_by))
        return True


@pytest.fixture
def learning() -> FakeLearning:
    return FakeLearning()


@pytest.fixture
def client(learning: FakeLearning):  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    app = create_app(settings, repository=AccountsRepo(), backend=FakeBackend(), learning=learning)
    return app.test_client()


def _token(client, path: str) -> str:  # type: ignore[no-untyped-def]
    html = client.get(path).get_data(as_text=True)
    m = re.search(r'name="csrf" value="([^"]+)"', html) or re.search(
        r'name="csrf-token" content="([^"]+)"', html
    )
    assert m, html[:300]
    return m.group(1)


def _login(client, username: str = "priya", password: str = PASSWORD) -> None:  # type: ignore[no-untyped-def]
    token = _token(client, "/login")
    client.post("/login", data={"username": username, "password": password, "csrf": token})


def _feedback(client, body: object, token: str | None = None):  # type: ignore[no-untyped-def]
    token = token if token is not None else _token(client, "/chat")
    return client.post("/api/feedback", json=body, headers={"X-CSRF-Token": token})


# --------------------------------------------------------------------------- chat + API
def test_chat_response_carries_turn_id(client) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    token = _token(client, "/chat")
    body = client.post(
        "/api/chat", json={"question": "How many?"}, headers={"X-CSRF-Token": token}
    ).get_json()
    assert body["turn_id"] == 1


def test_thumbs_up_records_and_proposes(client, learning) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    response = _feedback(client, {"turn_id": 2, "rating": 1})
    assert response.status_code == 200 and response.get_json()["proposed_example"] is True
    assert learning.feedback[2] == (1, 1, None) and learning.proposed == [2]


def test_thumbs_down_keeps_the_note_and_proposes_nothing(client, learning) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    assert (
        _feedback(client, {"turn_id": 1, "rating": -1, "comment": "wrong week"}).status_code == 200
    )
    assert learning.feedback[1] == (1, -1, "wrong week") and learning.proposed == []


def test_cannot_rate_someone_elses_answer(client, learning) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    assert _feedback(client, {"turn_id": 3, "rating": 1}).status_code == 404
    assert learning.feedback == {}


@pytest.mark.parametrize(
    "body",
    [
        {"turn_id": 1, "rating": 2},
        {"turn_id": 1, "rating": True},
        {"turn_id": "1", "rating": 1},
        {"turn_id": 0, "rating": 1},
        {"turn_id": 1, "rating": -1, "comment": 5},
        {"turn_id": 1, "rating": -1, "comment": "x" * 501},
        ["not", "an", "object"],
    ],
)
def test_bad_feedback_rejected(client, learning, body) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    assert _feedback(client, body).status_code == 400
    assert learning.feedback == {}


def test_feedback_needs_login_and_csrf(client) -> None:  # type: ignore[no-untyped-def]
    assert client.post("/api/feedback", json={"turn_id": 1, "rating": 1}).status_code == 401
    _login(client)
    assert _feedback(client, {"turn_id": 1, "rating": 1}, token="wrong").status_code == 403


def test_feedback_unavailable_without_learning_store() -> None:
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    client = create_app(settings, repository=AccountsRepo(), backend=FakeBackend()).test_client()
    _login(client)
    assert _feedback(client, {"turn_id": 1, "rating": 1}).status_code == 503


# ------------------------------------------------------------------------------- admin
def _decide(client, example_id: int, action: str, tab: str = "pending"):  # type: ignore[no-untyped-def]
    token = _token(client, f"/admin/examples?status={tab}")
    return client.post(
        f"/admin/examples/{example_id}", data={"csrf": token, "action": action, "tab": tab}
    )


def test_examples_page_is_admin_only(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/admin/examples").status_code == 302
    _login(client)
    assert client.get("/admin/examples").status_code in (302, 403)


def test_admin_lists_pending_examples(client) -> None:  # type: ignore[no-untyped-def]
    _login(client, "admin", ADMIN_PASSWORD)
    page = client.get("/admin/examples").get_data(as_text=True)
    assert "Sales last week?" in page and "Bad one" in page and "Top pizzas?" not in page
    assert "from Priya" in page and "👍 2" in page
    approved = client.get("/admin/examples?status=approved").get_data(as_text=True)
    assert "Top pizzas?" in approved and "Retire" in approved


def test_admin_approves_and_retires(client, learning) -> None:  # type: ignore[no-untyped-def]
    _login(client, "admin", ADMIN_PASSWORD)
    _decide(client, 5, "approve")
    assert learning.items[5].status == "approved" and learning.decisions[-1] == (5, "approved", 9)
    _decide(client, 5, "retire", tab="approved")
    assert learning.items[5].status == "retired"
    _decide(client, 5, "reject")  # not pending any more
    assert learning.items[5].status == "retired"
    assert "already handled" in client.get("/admin/examples").get_data(as_text=True)


def test_unsafe_sql_cannot_be_approved(client, learning) -> None:  # type: ignore[no-untyped-def]
    _login(client, "admin", ADMIN_PASSWORD)
    _decide(client, 6, "approve")
    assert learning.items[6].status == "pending"
    assert "fails the safety check" in client.get("/admin/examples").get_data(as_text=True)


def test_unknown_action_and_bad_csrf(client, learning) -> None:  # type: ignore[no-untyped-def]
    _login(client, "admin", ADMIN_PASSWORD)
    _decide(client, 5, "delete")
    client.post("/admin/examples/5", data={"csrf": "nope", "action": "approve"})
    assert learning.items[5].status == "pending" and learning.decisions == []


def test_admin_topbar_links_both_pages(client) -> None:  # type: ignore[no-untyped-def]
    _login(client, "admin", ADMIN_PASSWORD)
    page = client.get("/admin/approvals").get_data(as_text=True)
    assert 'href="/admin/examples"' in page and 'href="/admin/approvals"' in page
