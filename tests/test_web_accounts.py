"""Sign-up with admin approval, sign in / out, and change password."""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime

import pytest
from test_web import ENV, FakeBackend, FakeRepository
from werkzeug.security import check_password_hash, generate_password_hash

from pizzapulse.config import load_settings
from pizzapulse.db import StoreScope
from pizzapulse.web import create_app
from pizzapulse.web.forms import parse_store_ids, validate_signup
from pizzapulse.web.repository import (
    Manager,
    PendingRequest,
    StoreEntry,
    UsernameTakenError,
)

GOOD_PASSWORD = "pizza-pulse-2026"
ADMIN_PASSWORD = "admin-password-123"


class AccountsRepo(FakeRepository):
    """FakeRepository plus sign-up, approval and password changes."""

    def __init__(self) -> None:
        super().__init__()
        self.managers[9] = (Manager(9, "admin", "Admin", "admin", True), [])
        self.hashes = {i: self.hash for i in self.managers}
        self.hashes[9] = generate_password_hash(ADMIN_PASSWORD)
        self.requests: dict[int, tuple[int, ...]] = {}
        self.created: dict[int, datetime] = {}

    def find_by_username(self, username: str):  # type: ignore[no-untyped-def]
        for i, (m, _) in self.managers.items():
            if m.username == username.lower():
                return m, self.hashes[i]
        return None

    def get_password_hash(self, manager_id: int) -> str | None:
        return self.hashes.get(manager_id)

    def update_password(self, manager_id: int, password_hash: str) -> str:
        self.hashes[manager_id] = password_hash
        manager, stores = self.managers[manager_id]
        revision = uuid.uuid4().hex
        self.managers[manager_id] = (replace(manager, password_revision=revision), stores)
        return revision

    def store_directory(self) -> list[StoreEntry]:
        return [
            StoreEntry(1, "HYD-BJH", "Banjara Hills"),
            StoreEntry(2, "HYD-JBH", "Jubilee Hills"),
            StoreEntry(3, "HYD-GCB", "Gachibowli"),
        ]

    def create_signup(
        self,
        username: str,
        display_name: str,
        password_hash: str,
        manager_role: str,
        store_ids: Sequence[int],
    ) -> int:
        if self.find_by_username(username):
            raise UsernameTakenError(username)
        new_id = max(self.managers) + 1
        self.managers[new_id] = (
            Manager(new_id, username, display_name, manager_role, True, "pending"),
            [],
        )
        self.hashes[new_id] = password_hash
        self.requests[new_id] = tuple(store_ids)
        self.created[new_id] = datetime(2026, 11, 17, 10, 0)
        return new_id

    def pending_requests(self) -> list[PendingRequest]:
        return [
            PendingRequest(m, self.requests.get(i, ()), self.created.get(i, datetime.now()))
            for i, (m, _) in self.managers.items()
            if m.approval_status == "pending"
        ]

    def decide(
        self, manager_id: int, *, approve: bool, store_ids: Sequence[int], decided_by: int
    ) -> bool:
        m, _ = self.managers[manager_id]
        if m.approval_status != "pending":
            return False
        status = "approved" if approve else "rejected"
        self.managers[manager_id] = (
            Manager(m.manager_id, m.username, m.display_name, m.manager_role, True, status),
            list(store_ids) if approve else [],
        )
        self.requests.pop(manager_id, None)
        return True


@pytest.fixture
def repo() -> AccountsRepo:
    return AccountsRepo()


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def client(repo: AccountsRepo, backend: FakeBackend):  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    return create_app(settings, repository=repo, backend=backend).test_client()


def _token(client, path: str = "/login") -> str:  # type: ignore[no-untyped-def]
    html = client.get(path).get_data(as_text=True)
    m = re.search(r'name="csrf" value="([^"]+)"', html) or re.search(
        r'name="csrf-token" content="([^"]+)"', html
    )
    assert m, f"no csrf token on {path}"
    return m.group(1)


def _signup(client, **overrides):  # type: ignore[no-untyped-def]
    data = {
        "display_name": "Rutuja Patil",
        "username": "Rutuja",
        "password": GOOD_PASSWORD,
        "confirm": GOOD_PASSWORD,
        "stores": ["1", "2"],
        "csrf": _token(client, "/signup"),
    }
    data.update(overrides)
    return client.post("/signup", data=data)


def _login(client, username: str, password: str):  # type: ignore[no-untyped-def]
    return client.post(
        "/login", data={"username": username, "password": password, "csrf": _token(client)}
    )


# ----------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    ("username", "name", "password", "confirm", "stores", "field"),
    [
        ("ab", "Rutuja", GOOD_PASSWORD, GOOD_PASSWORD, [1], "username"),
        ("rutuja patil", "Rutuja", GOOD_PASSWORD, GOOD_PASSWORD, [1], "username"),
        ("rutuja", "R", GOOD_PASSWORD, GOOD_PASSWORD, [1], "display_name"),
        ("rutuja", "Rutuja", "short", "short", [1], "password"),
        ("rutuja", "Rutuja", "my-rutuja-pass", "my-rutuja-pass", [1], "password"),
        ("rutuja", "Rutuja", "aaaaaaaaaaaa", "aaaaaaaaaaaa", [1], "password"),
        ("rutuja", "Rutuja", GOOD_PASSWORD, GOOD_PASSWORD + "x", [1], "confirm"),
        ("rutuja", "Rutuja", GOOD_PASSWORD, GOOD_PASSWORD, [], "stores"),
    ],
)
def test_signup_validation(username, name, password, confirm, stores, field) -> None:  # type: ignore[no-untyped-def]
    assert field in validate_signup(username, name, password, confirm, stores).errors


def test_store_ids_keep_only_real_stores() -> None:
    assert parse_store_ids(["2", "1", "2", "99", "abc", ""], [1, 2, 3]) == [1, 2]


# ------------------------------------------------------------------------- sign up
def test_login_page_links_to_signup_and_signup_lists_stores(client) -> None:  # type: ignore[no-untyped-def]
    assert 'href="/signup"' in client.get("/login").get_data(as_text=True)
    page = client.get("/signup").get_data(as_text=True)
    for name in ("Banjara Hills", "Jubilee Hills", "Gachibowli"):
        assert name in page


def test_signup_creates_a_pending_account(client, repo) -> None:  # type: ignore[no-untyped-def]
    response = _signup(client)
    assert response.status_code == 200
    assert "request has been sent" in response.get_data(as_text=True)
    found = repo.find_by_username("rutuja")  # stored lower-case
    assert found is not None
    manager, password_hash = found
    assert manager.approval_status == "pending" and manager.manager_role == "area_manager"
    assert password_hash != GOOD_PASSWORD and check_password_hash(password_hash, GOOD_PASSWORD)
    assert repo.requests[manager.manager_id] == (1, 2)


def test_signup_keeps_input_on_error(client) -> None:  # type: ignore[no-untyped-def]
    response = _signup(client, confirm="different-password")
    page = response.get_data(as_text=True)
    assert response.status_code == 400 and "don&#39;t match" in page
    assert 'value="Rutuja Patil"' in page and 'value="rutuja"' in page
    assert GOOD_PASSWORD not in page  # passwords are never echoed back


def test_signup_rejects_taken_username_and_fake_stores(client) -> None:  # type: ignore[no-untyped-def]
    assert "already taken" in _signup(client, username="priya").get_data(as_text=True)
    response = _signup(client, stores=["99"])
    assert response.status_code == 400 and "at least one store" in response.get_data(as_text=True)


def test_signup_needs_csrf(client) -> None:  # type: ignore[no-untyped-def]
    assert _signup(client, csrf="forged").status_code == 400


# ------------------------------------------------------------- pending and rejected
def test_pending_account_cannot_sign_in_or_see_data(client, repo) -> None:  # type: ignore[no-untyped-def]
    _signup(client)
    response = _login(client, "rutuja", GOOD_PASSWORD)
    assert response.status_code == 403
    assert "waiting for an admin" in response.get_data(as_text=True)
    assert client.get("/chat").status_code == 302  # not signed in
    # a wrong password never reveals that the account exists or is pending
    wrong = _login(client, "rutuja", "wrong-password-1")
    assert wrong.status_code == 401 and "waiting" not in wrong.get_data(as_text=True)


# --------------------------------------------------------------------------- admin
def test_admin_lands_on_approvals_and_cannot_chat(client, repo) -> None:  # type: ignore[no-untyped-def]
    _signup(client)
    response = _login(client, "admin", ADMIN_PASSWORD)
    assert response.headers["Location"].endswith("/admin/approvals")
    page = client.get("/admin/approvals").get_data(as_text=True)
    assert "Rutuja Patil" in page and "@rutuja" in page
    assert client.get("/chat").headers["Location"].endswith("/admin/approvals")


def test_non_admins_cannot_open_approvals(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/admin/approvals").headers["Location"].endswith("/login")
    _login(client, "priya", "correct-horse-battery")
    assert client.get("/admin/approvals").status_code == 403
    token = _token(client, "/chat")
    assert (
        client.post(
            "/admin/approvals/1", data={"action": "approve", "stores": ["1"], "csrf": token}
        ).status_code
        == 403
    )


def _decide(client, manager_id: int, action: str, stores: list[str]):  # type: ignore[no-untyped-def]
    token = _token(client, "/admin/approvals")
    return client.post(
        f"/admin/approvals/{manager_id}",
        data={"action": action, "stores": stores, "csrf": token},
        follow_redirects=True,
    )


def test_approval_grants_the_ticked_stores(client, repo, backend) -> None:  # type: ignore[no-untyped-def]
    _signup(client)  # asked for stores 1 and 2
    new_id = repo.find_by_username("rutuja")[0].manager_id
    _login(client, "admin", ADMIN_PASSWORD)
    page = _decide(client, new_id, "approve", ["2"]).get_data(as_text=True)  # admin trims to 2
    assert "Request approved." in page and "No requests waiting" in page
    assert repo.store_ids(new_id) == [2]

    client.post("/logout", data={"csrf": _token(client, "/admin/approvals")})
    assert _login(client, "rutuja", GOOD_PASSWORD).headers["Location"].endswith("/chat")
    token = _token(client, "/chat")
    client.post("/api/chat", json={"question": "sales?"}, headers={"X-CSRF-Token": token})
    assert backend.calls[-1][1] == StoreScope.of([2])  # only what the admin granted


def test_approval_needs_a_store_and_decisions_are_final(client, repo) -> None:  # type: ignore[no-untyped-def]
    _signup(client)
    new_id = repo.find_by_username("rutuja")[0].manager_id
    _login(client, "admin", ADMIN_PASSWORD)
    assert "Tick between 1 and" in _decide(client, new_id, "approve", []).get_data(as_text=True)
    assert repo.managers[new_id][0].approval_status == "pending"
    assert "Request rejected." in _decide(client, new_id, "reject", []).get_data(as_text=True)
    assert "already handled" in _decide(client, new_id, "approve", ["1"]).get_data(as_text=True)


def test_rejected_account_is_told_after_correct_password(client, repo) -> None:  # type: ignore[no-untyped-def]
    _signup(client)
    new_id = repo.find_by_username("rutuja")[0].manager_id
    repo.decide(new_id, approve=False, store_ids=[], decided_by=9)
    response = _login(client, "rutuja", GOOD_PASSWORD)
    assert response.status_code == 403 and "not approved" in response.get_data(as_text=True)


# ---------------------------------------------------------------- change password
def _change(client, current: str, new: str, confirm: str | None = None):  # type: ignore[no-untyped-def]
    token = _token(client, "/account/password")
    return client.post(
        "/account/password",
        data={
            "current": current,
            "password": new,
            "confirm": new if confirm is None else confirm,
            "csrf": token,
        },
    )


def test_change_password_requires_sign_in(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/account/password").headers["Location"].endswith("/login")


@pytest.mark.parametrize(
    ("current", "new", "confirm", "status", "text"),
    [
        ("wrong-current-pw", "brand-new-password", None, 401, "isn&#39;t your current password"),
        ("correct-horse-battery", "short", None, 400, "at least 10"),
        (
            "correct-horse-battery",
            "brand-new-password",
            "other-new-password",
            400,
            "don&#39;t match",
        ),
        ("correct-horse-battery", "correct-horse-battery", None, 400, "haven&#39;t been using"),
    ],
)
def test_change_password_errors(client, current, new, confirm, status, text) -> None:  # type: ignore[no-untyped-def]
    _login(client, "priya", "correct-horse-battery")
    response = _change(client, current, new, confirm)
    assert response.status_code == status and text in response.get_data(as_text=True)


def test_change_password_success(client, repo) -> None:  # type: ignore[no-untyped-def]
    _login(client, "priya", "correct-horse-battery")
    old_token = _token(client, "/chat")
    response = _change(client, "correct-horse-battery", "brand-new-password")
    assert response.status_code == 302 and response.headers["Location"].endswith("/chat")
    assert check_password_hash(repo.hashes[1], "brand-new-password")
    page = client.get("/chat").get_data(as_text=True)
    assert "Your password has been changed." in page
    assert old_token not in page  # session (and CSRF token) rotated after the change
    client.post("/logout", data={"csrf": _token(client, "/chat")})
    assert _login(client, "priya", "correct-horse-battery").status_code == 401
    assert _login(client, "priya", "brand-new-password").status_code == 302


def test_sign_out_message(client) -> None:  # type: ignore[no-untyped-def]
    _login(client, "priya", "correct-horse-battery")
    response = client.post("/logout", data={"csrf": _token(client, "/chat")}, follow_redirects=True)
    assert "You have signed out." in response.get_data(as_text=True)


def test_chat_page_has_account_links(client) -> None:  # type: ignore[no-untyped-def]
    _login(client, "priya", "correct-horse-battery")
    page = client.get("/chat").get_data(as_text=True)
    assert 'href="/account/password"' in page and "Sign out" in page
    assert "Approvals" not in page


# ------------------------------------------------- real database, as the app role
@pytest.fixture
def pg_repo() -> Iterator[object]:
    app_url, admin_url = os.getenv("TEST_APP_DATABASE_URL"), os.getenv("TEST_DATABASE_URL")
    if not (app_url and admin_url):
        pytest.skip("TEST_APP_DATABASE_URL and TEST_DATABASE_URL not set")
    import psycopg
    from psycopg_pool import ConnectionPool

    from pizzapulse.web.repository import PgRepository

    with ConnectionPool(app_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
        yield PgRepository(pool)
    with psycopg.connect(admin_url, autocommit=True) as conn:  # the app role can't delete
        conn.execute("DELETE FROM app.managers WHERE username LIKE 'it\\_%'")


@pytest.mark.integration
def test_pg_repository_signup_approval_and_password(pg_repo) -> None:  # type: ignore[no-untyped-def]
    username = f"it_{uuid.uuid4().hex[:8]}"
    stores = pg_repo.store_directory()
    assert len(stores) >= 2
    ids = [stores[0].store_id, stores[1].store_id]
    new_id = pg_repo.create_signup(
        username, "Integration Test", generate_password_hash("x" * 12), "area_manager", ids
    )
    with pytest.raises(UsernameTakenError):
        pg_repo.create_signup(username.upper(), "Dup", "h", "store_manager", ids)

    pending = [p for p in pg_repo.pending_requests() if p.manager.manager_id == new_id]
    assert pending and pending[0].requested_store_ids == tuple(sorted(ids))
    assert pg_repo.get_manager(new_id).approval_status == "pending"
    assert pg_repo.store_ids(new_id) == []

    assert pg_repo.decide(new_id, approve=True, store_ids=[ids[0]], decided_by=new_id)
    assert not pg_repo.decide(new_id, approve=True, store_ids=ids, decided_by=new_id)
    assert pg_repo.get_manager(new_id).can_sign_in and pg_repo.store_ids(new_id) == [ids[0]]

    previous = pg_repo.get_manager(new_id).password_revision
    revision = pg_repo.update_password(new_id, generate_password_hash("new-password-1"))
    assert revision != previous
    assert pg_repo.get_manager(new_id).password_revision == revision
    assert (
        pg_repo.find_by_username(pg_repo.get_manager(new_id).username)[0].password_revision
        == revision
    )
    assert check_password_hash(pg_repo.get_password_hash(new_id), "new-password-1")


def test_change_password_revokes_other_browsers(client):
    other = client.application.test_client()
    for browser in (client, other):
        _login(browser, "priya", "correct-horse-battery")
        assert browser.get("/chat").status_code == 200
    assert _change(client, "correct-horse-battery", "brand-new-password").status_code == 302
    assert client.get("/chat").status_code == 200
    assert other.get("/api/conversations").status_code == 401
    assert other.get("/chat").status_code == 302
    assert _login(other, "priya", "brand-new-password").status_code == 302
    assert other.get("/chat").status_code == 200
