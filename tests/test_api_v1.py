"""Personal API tokens, the token-only /api/v1, its OpenAPI spec and the account page."""

from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from test_web import ENV, PASSWORD, FakeBackend
from test_web_accounts import ADMIN_PASSWORD, AccountsRepo

from pizzapulse.config import load_settings
from pizzapulse.web import create_app
from pizzapulse.web.tokens import (
    MAX_ACTIVE,
    TOKEN_PREFIX,
    ApiToken,
    display_prefix,
    hash_token,
    new_token,
)

NOW = datetime(2026, 12, 5, tzinfo=UTC)


class FakeTokenStore:
    def __init__(self) -> None:
        self.rows: dict[int, tuple[int, ApiToken, str]] = {}  # id -> (manager, token, hash)

    def create(self, manager_id: int, name: str, days: int):  # type: ignore[no-untyped-def]
        active = [t for m, t, _ in self.rows.values() if m == manager_id and t.revoked_at is None]
        if len(active) >= MAX_ACTIVE:
            return None
        secret = new_token()
        token = ApiToken(
            len(self.rows) + 1,
            name,
            display_prefix(secret),
            NOW,
            datetime.now(UTC) + timedelta(days=days),
            None,
            None,
        )
        self.rows[token.token_id] = (manager_id, token, hash_token(secret))
        return token, secret

    def list_tokens(self, manager_id: int) -> list[ApiToken]:
        return [t for m, t, _ in self.rows.values() if m == manager_id]

    def revoke(self, manager_id: int, token_id: int) -> bool:
        row = self.rows.get(token_id)
        if row is None or row[0] != manager_id or row[1].revoked_at is not None:
            return False
        t = row[1]
        self.rows[token_id] = (
            row[0],
            ApiToken(
                t.token_id, t.name, t.token_prefix, t.created_at, t.expires_at, t.last_used_at, NOW
            ),
            row[2],
        )
        return True

    def manager_for(self, token: str) -> int | None:
        for m, t, h in self.rows.values():
            if h == hash_token(token) and t.revoked_at is None:
                return m
        return None


# ------------------------------------------------------------------------------ units
def test_token_format_and_hash() -> None:
    t = new_token()
    assert t.startswith(TOKEN_PREFIX) and len(t) >= 45 and t != new_token()
    assert hash_token(t) == hash_token(t) and t not in hash_token(t) and len(hash_token(t)) == 64
    assert display_prefix(t) == t[:11]


# ------------------------------------------------------------------------- fixtures
@pytest.fixture
def tokens() -> FakeTokenStore:
    return FakeTokenStore()


@pytest.fixture
def repo() -> AccountsRepo:
    return AccountsRepo()


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


def _app(repo, backend, tokens, per_minute: str = "100"):  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": per_minute})
    return create_app(settings, repository=repo, backend=backend, tokens=tokens)


@pytest.fixture
def client(repo, backend, tokens):  # type: ignore[no-untyped-def]
    return _app(repo, backend, tokens).test_client()


def _bearer(tokens: FakeTokenStore, manager_id: int = 1) -> dict[str, str]:
    _, secret = tokens.create(manager_id, "test", 90)
    return {"Authorization": f"Bearer {secret}"}


# ---------------------------------------------------------------------------- /api/v1
def test_missing_or_bad_token_is_401(client) -> None:  # type: ignore[no-untyped-def]
    r = client.get("/api/v1/me")
    assert r.status_code == 401 and r.headers["WWW-Authenticate"].startswith("Bearer")
    assert (
        client.get("/api/v1/me", headers={"Authorization": "Bearer ppat_nope"}).status_code == 401
    )
    assert client.get("/api/v1/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_me_lists_the_owners_stores(client, tokens) -> None:  # type: ignore[no-untyped-def]
    body = client.get("/api/v1/me", headers=_bearer(tokens)).get_json()
    assert body["username"] == "priya" and body["stores"] == ["Banjara Hills"]


def test_ask_answers_with_the_owners_scope(client, tokens, backend, repo) -> None:  # type: ignore[no-untyped-def]
    h = _bearer(tokens)
    r = client.post("/api/v1/ask", json={"question": "How many pizzas?"}, headers=h)
    body = r.get_json()
    assert r.status_code == 200 and body["status"] == "answered" and body["rows"]
    uuid.UUID(body["conversation_id"])
    assert backend.calls[-1][1].store_ids == (1,)
    follow = client.post(
        "/api/v1/ask",
        json={"question": "and the week before?", "conversation_id": body["conversation_id"]},
        headers=h,
    )
    assert follow.get_json()["conversation_id"] == body["conversation_id"]
    assert [t.question for t in backend.calls[-1][2]] == ["How many pizzas?"]  # history used


@pytest.mark.parametrize(
    "payload",
    [{}, {"question": " "}, {"question": "x" * 1001}, {"question": "q", "conversation_id": "nope"}],
)
def test_bad_ask_requests(client, tokens, payload) -> None:  # type: ignore[no-untyped-def]
    assert client.post("/api/v1/ask", json=payload, headers=_bearer(tokens)).status_code == 400


def test_session_cookies_are_ignored(client) -> None:  # type: ignore[no-untyped-def]
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    client.post("/login", data={"username": "priya", "password": PASSWORD, "csrf": token})
    assert client.get("/chat").status_code == 200  # logged in...
    assert client.post("/api/v1/ask", json={"question": "q"}).status_code == 401  # ...but no token


def test_revoked_token_and_admin_tokens_are_refused(client, tokens) -> None:  # type: ignore[no-untyped-def]
    h = _bearer(tokens)
    tokens.revoke(1, 1)
    assert client.get("/api/v1/me", headers=h).status_code == 401
    assert client.get("/api/v1/me", headers=_bearer(tokens, manager_id=9)).status_code == 401


def test_v1_shares_the_chat_rate_limit(repo, backend, tokens) -> None:  # type: ignore[no-untyped-def]
    c = _app(repo, backend, tokens, per_minute="1").test_client()
    h = _bearer(tokens)
    assert c.post("/api/v1/ask", json={"question": "q"}, headers=h).status_code == 200
    limited = c.post("/api/v1/ask", json={"question": "q"}, headers=h)
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1


def test_failed_tokens_are_rate_limited(client) -> None:  # type: ignore[no-untyped-def]
    codes = [
        client.get("/api/v1/me", headers={"Authorization": f"Bearer ppat_guess{i}"}).status_code
        for i in range(12)
    ]
    assert codes[:10] == [401] * 10 and 429 in codes[10:]


def test_openapi_spec_is_public_and_complete(client) -> None:  # type: ignore[no-untyped-def]
    spec = client.get("/api/v1/openapi.json").get_json()
    assert spec["openapi"].startswith("3.1")
    assert set(spec["paths"]) == {"/api/v1/me", "/api/v1/ask"}
    assert spec["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"
    assert spec["servers"][0]["url"].startswith("http://localhost")


def test_v1_unavailable_without_token_store(repo, backend) -> None:  # type: ignore[no-untyped-def]
    c = create_app(load_settings(ENV), repository=repo, backend=backend).test_client()
    assert c.get("/api/v1/me", headers={"Authorization": "Bearer ppat_x"}).status_code == 503


# ---------------------------------------------------------------------- account page
def _login(client, username: str = "priya", password: str = PASSWORD) -> None:  # type: ignore[no-untyped-def]
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    client.post("/login", data={"username": username, "password": password, "csrf": token})


def _csrf(client) -> str:  # type: ignore[no-untyped-def]
    html = client.get("/account/tokens").get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]


def test_create_show_once_and_revoke(client, tokens) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    page = client.post(
        "/account/tokens", data={"csrf": _csrf(client), "name": "Claude Desktop", "days": "90"}
    )
    html = page.get_data(as_text=True)
    secret = re.search(r"(ppat_[A-Za-z0-9_-]{40,})", html).group(1)  # type: ignore[union-attr]
    assert page.status_code == 200 and "won't be shown again" in html
    assert page.headers["Cache-Control"] == "no-store"
    listing = client.get("/account/tokens").get_data(as_text=True)
    assert (
        secret not in listing and display_prefix(secret) in listing and "Claude Desktop" in listing
    )
    assert (
        client.get("/api/v1/me", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
    )
    client.post("/account/tokens/1/revoke", data={"csrf": _csrf(client)})
    assert (
        client.get("/api/v1/me", headers={"Authorization": f"Bearer {secret}"}).status_code == 401
    )


@pytest.mark.parametrize(
    ("form", "message"),
    [({"name": "", "days": "90"}, "name of 1 to 60"), ({"name": "x", "days": "7"}, "how long")],
)
def test_bad_token_forms(client, form, message) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    r = client.post("/account/tokens", data={"csrf": _csrf(client), **form})
    assert r.status_code == 400 and message in r.get_data(as_text=True)


def test_token_limit_and_csrf(client, tokens) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    for _ in range(MAX_ACTIVE):
        tokens.create(1, "t", 30)
    r = client.post(
        "/account/tokens", data={"csrf": _csrf(client), "name": "one more", "days": "30"}
    )
    assert r.status_code == 400 and "already have 5" in r.get_data(as_text=True)
    bad = client.post("/account/tokens", data={"csrf": "nope", "name": "x", "days": "30"})
    assert bad.status_code == 400 and len(tokens.rows) == MAX_ACTIVE


def test_admins_get_no_tokens_page(client) -> None:  # type: ignore[no-untyped-def]
    _login(client, "admin", ADMIN_PASSWORD)
    assert client.get("/account/tokens").status_code == 302


def test_chat_menu_links_tokens(client) -> None:  # type: ignore[no-untyped-def]
    _login(client)
    assert 'href="/account/tokens"' in client.get("/chat").get_data(as_text=True)


# ------------------------------------------------------------------------- PostgreSQL
@pytest.mark.integration
def test_pg_token_store_round_trip() -> None:
    app_url, admin_url = os.getenv("TEST_APP_DATABASE_URL"), os.getenv("TEST_DATABASE_URL")
    if not (app_url and admin_url):
        pytest.skip("TEST_APP_DATABASE_URL and TEST_DATABASE_URL not set")
    import psycopg
    from psycopg_pool import ConnectionPool

    from pizzapulse.web.repository import PgRepository
    from pizzapulse.web.tokens import PgTokenStore

    tag = uuid.uuid4().hex[:8]
    with ConnectionPool(app_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
        repo, store = PgRepository(pool), PgTokenStore(pool)
        me = repo.create_signup(f"it_tok_{tag}", "IT Tokens", "x", "store_manager", [])
        try:
            created = store.create(me, "laptop", 30)
            assert created is not None
            token, secret = created
            assert store.manager_for(secret) is None  # sign-up is still pending
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(
                    "UPDATE app.managers SET approval_status = 'approved' WHERE manager_id = %s",
                    (me,),
                )
            assert store.manager_for(secret) == me
            assert store.list_tokens(me)[0].last_used_at is not None
            assert store.manager_for(secret + "x") is None and store.manager_for("nope") is None
            for _ in range(MAX_ACTIVE - 1):
                assert store.create(me, "more", 30) is not None
            assert store.create(me, "too many", 30) is None
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(
                    "UPDATE app.api_tokens SET expires_at = now() - interval '1 second' "
                    "WHERE token_id = %s",
                    (token.token_id,),
                )
            assert store.manager_for(secret) is None  # expired
            assert store.revoke(me, token.token_id) and not store.revoke(me, token.token_id)
        finally:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute("DELETE FROM app.managers WHERE manager_id = %s", (me,))
