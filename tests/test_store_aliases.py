"""Store nicknames: merging and checks, the cached source, the agent, and the admin page."""

from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime

import psycopg
import pytest
from agent_fakes import FakeExecutor, make_agent, rows_handler, understanding
from test_agent_graph import ask, happy_llm
from test_web import ENV, FakeBackend
from test_web_accounts import ADMIN_PASSWORD, AccountsRepo

from pizzapulse.config import load_settings
from pizzapulse.semantic import load_catalog
from pizzapulse.semantic.stores import check_new_alias, merge_aliases, resolve_stores
from pizzapulse.web import create_app
from pizzapulse.web.aliases import AdminAlias, AliasTakenError, CachedAliases

CAT = load_catalog()
WHEN = datetime(2026, 11, 20, tzinfo=UTC)


class FakeAliasStore:
    def __init__(self) -> None:
        self.items: dict[int, AdminAlias] = {
            1: AdminAlias(1, "HYD-BJH", "Banjara Hills", "road no 12", WHEN, "Admin")
        }
        self.loads = 0
        self.fail = False

    def list_aliases(self) -> list[AdminAlias]:
        self.loads += 1
        if self.fail:
            raise psycopg.OperationalError("down")
        return list(self.items.values())

    def add_alias(self, store_code: str, alias: str, created_by: int) -> int:
        if any(a.alias.lower() == alias.lower() for a in self.items.values()):
            raise AliasTakenError(alias)
        new_id = max(self.items, default=0) + 1
        self.items[new_id] = AdminAlias(new_id, store_code, store_code, alias, WHEN)
        return new_id

    def delete_alias(self, alias_id: int) -> bool:
        return self.items.pop(alias_id, None) is not None


# ------------------------------------------------------------------------------- units
def test_merge_adds_nicknames_to_known_and_new_stores() -> None:
    merged = {
        s.store_code: s
        for s in merge_aliases(
            CAT.stores,
            [
                ("HYD-BJH", "Banjara Hills", "road no 12"),
                ("HYD-NEW", "Tellapur", "tellapur hub"),
            ],
        )
    }
    assert "road no 12" in merged["HYD-BJH"].aliases and "banjara" in merged["HYD-BJH"].aliases
    assert merged["HYD-NEW"].name == "Tellapur" and "tellapur hub" in merged["HYD-NEW"].aliases


@pytest.mark.parametrize(
    ("alias", "code", "problem"),
    [
        ("ab", "HYD-BJH", "3 to 40"),
        ("road <script>", "HYD-BJH", "letters, numbers"),
        ("the store", "HYD-BJH", "common words"),
        ("all my stores", "HYD-BJH", "all my stores"),
        ("Jubilee", "HYD-BJH", "already refers to Jubilee Hills"),
        ("banjara", "HYD-BJH", "already a nickname of Banjara Hills"),
        ("Jubilee Hill", "HYD-BJH", "already refers to Jubilee Hills"),
    ],
)
def test_bad_nicknames_are_rejected(alias: str, code: str, problem: str) -> None:
    message = check_new_alias(alias, code, CAT.stores)
    assert message is not None and problem in message


def test_good_nickname_is_accepted_and_then_matches() -> None:
    assert check_new_alias("Road No. 12", "HYD-BJH", CAT.stores) is None
    from agent_fakes import STORES

    from pizzapulse.semantic import VisibleStore

    visible = [VisibleStore(i, c, n) for i, c, n in STORES]
    merged = merge_aliases(CAT.stores, [("HYD-BJH", "Banjara Hills", "Road No. 12")])
    found = resolve_stores(["road no 12 outlet"], visible, merged).found
    assert [s.store_name for s in found] == ["Banjara Hills"]


def test_cached_aliases_refresh_and_survive_errors() -> None:
    store, now = FakeAliasStore(), [0.0]
    cache = CachedAliases(CAT.stores, store, refresh_s=60, clock=lambda: now[0])
    assert any("road no 12" in s.aliases for s in cache())
    cache()
    assert store.loads == 1
    now[0] = 61.0
    store.fail = True
    assert any("road no 12" in s.aliases for s in cache())  # last good copy kept
    cache.invalidate()
    store.fail = False
    store.items.clear()
    assert not any("road no 12" in s.aliases for s in cache())


def test_agent_resolves_admin_nicknames() -> None:
    store = FakeAliasStore()
    llm = happy_llm(
        understand=[understanding(stores=("road no 12",), standalone="Sales at road no 12?")]
    )
    executor = FakeExecutor(rows_handler(("n",), [(1,)]))
    r = ask(make_agent(llm, executor, store_aliases=CachedAliases(CAT.stores, store)))
    assert r.status == "answered"
    assert (
        "Store filter (the question is about only these stores):"
        in llm.request("generate_sql").user
    )
    assert "- Banjara Hills: store_id 1" in llm.request("generate_sql").user


# --------------------------------------------------------------------------- admin page
@pytest.fixture
def aliases() -> FakeAliasStore:
    return FakeAliasStore()


@pytest.fixture
def client(aliases: FakeAliasStore):  # type: ignore[no-untyped-def]
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    app = create_app(settings, repository=AccountsRepo(), backend=FakeBackend(), aliases=aliases)
    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    client.post("/login", data={"username": "admin", "password": ADMIN_PASSWORD, "csrf": token})
    return client


def _token(client) -> str:  # type: ignore[no-untyped-def]
    html = client.get("/admin/semantic").get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]


def test_semantic_page_shows_layer_check_and_nicknames(client) -> None:  # type: ignore[no-untyped-def]
    page = client.get("/admin/semantic").get_data(as_text=True)
    assert "match the database" in page  # no drift with the fake backend
    assert "road no 12" in page and "banjara" in page
    assert "Revenue (net sales)" in page and "daily_store_sales" in page
    assert 'href="/admin/semantic"' in page


def test_semantic_page_is_admin_only() -> None:
    settings = load_settings({**ENV, "CHAT_REQUESTS_PER_MINUTE": "100"})
    client = create_app(settings, repository=AccountsRepo(), backend=FakeBackend()).test_client()
    assert client.get("/admin/semantic").status_code == 302


def test_admin_adds_and_removes_a_nickname(client, aliases) -> None:  # type: ignore[no-untyped-def]
    client.post(
        "/admin/semantic/aliases",
        data={"csrf": _token(client), "store_code": "HYD-GCB", "alias": "Gachi DLF"},
    )
    assert [a.alias for a in aliases.items.values()] == ["road no 12", "Gachi DLF"]
    assert "now means Gachibowli" in client.get("/admin/semantic").get_data(as_text=True)
    client.post("/admin/semantic/aliases/2/delete", data={"csrf": _token(client)})
    assert 2 not in aliases.items


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"store_code": "HYD-GCB", "alias": "Jubilee"}, "already refers to Jubilee Hills"),
        ({"store_code": "HYD-JBH", "alias": "road no 12"}, "already refers to Banjara Hills"),
        ({"store_code": "NOPE", "alias": "something"}, "Choose a store"),
    ],
)
def test_conflicting_nicknames_are_refused(client, aliases, form, message) -> None:  # type: ignore[no-untyped-def]
    client.post("/admin/semantic/aliases", data={"csrf": _token(client), **form})
    assert len(aliases.items) == 1
    assert message in client.get("/admin/semantic").get_data(as_text=True)


def test_nickname_changes_need_csrf(client, aliases) -> None:  # type: ignore[no-untyped-def]
    client.post(
        "/admin/semantic/aliases", data={"csrf": "x", "store_code": "HYD-GCB", "alias": "abcd"}
    )
    client.post("/admin/semantic/aliases/1/delete", data={"csrf": "x"})
    assert list(aliases.items) == [1]


# ------------------------------------------------------------------------- PostgreSQL
@pytest.mark.integration
def test_pg_alias_store_round_trip() -> None:
    app_url, admin_url = os.getenv("TEST_APP_DATABASE_URL"), os.getenv("TEST_DATABASE_URL")
    if not (app_url and admin_url):
        pytest.skip("TEST_APP_DATABASE_URL and TEST_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    from pizzapulse.web.aliases import PgAliasStore

    nickname = f"it nick {uuid.uuid4().hex[:6]}"
    with ConnectionPool(app_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
        store = PgAliasStore(pool)
        alias_id = store.add_alias("HYD-BJH", nickname, None)  # type: ignore[arg-type]
        try:
            listed = [a for a in store.list_aliases() if a.alias_id == alias_id]
            assert listed and listed[0].store_name == "Banjara Hills"
            with pytest.raises(AliasTakenError):
                store.add_alias("HYD-JBH", nickname.upper(), None)  # type: ignore[arg-type]
        finally:
            assert store.delete_alias(alias_id)
        assert not store.delete_alias(alias_id)
