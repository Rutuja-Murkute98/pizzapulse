"""Tests for data/load.py and data/sanity.py.

The integration tests load a tiny dataset into the throwaway TEST_SCRATCH_DATABASE_URL database
(empty, with db/schema.sql applied) and run the integrity rules on it. See ``scratch_db_conn``:
it refuses the app's database, because loading with replace=True wipes every account's stores.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from data.generate import GeneratorConfig, generate
from data.load import LoadError, admin_conninfo_from_env, load
from data.patterns import IST
from data.sanity import run_integrity


def test_conninfo_requires_db_and_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_DB", raising=False)
    monkeypatch.setenv("POSTGRES_USER", "someone")
    with pytest.raises(LoadError):
        admin_conninfo_from_env()


def test_conninfo_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DB", "pp")
    monkeypatch.setenv("POSTGRES_USER", "admin")
    monkeypatch.setenv("POSTGRES_HOST", "db.local")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    info = admin_conninfo_from_env()
    assert "dbname=pp" in info and "host=db.local" in info and "port=6543" in info
    assert "password" not in info


def test_load_rejects_missing_files(tmp_path: Path) -> None:
    with pytest.raises(LoadError, match="missing CSV"):
        load(None, tmp_path)  # type: ignore[arg-type]


def test_scratch_guard_recognises_the_app_and_test_databases() -> None:
    from conftest import db_target, protected_targets

    env = {
        "POSTGRES_HOST": "localhost",
        "POSTGRES_PORT": "55432",
        "POSTGRES_DB": "pizzapulse",
        "TEST_READONLY_DATABASE_URL": "postgresql://ro:pw@127.0.0.1:55432/pizzapulse_ro",
    }
    targets = protected_targets(env)
    assert db_target("postgresql://admin@localhost:55432/pizzapulse") in targets
    assert db_target("postgresql://admin@LOCALHOST:55432/pizzapulse_ro") in targets
    assert db_target("host=localhost port=55432 dbname=pizzapulse user=x") in targets
    assert db_target("postgresql://admin@localhost:55432/pizzapulse_scratch") not in targets
    default_port = db_target("postgresql://admin@localhost/pizzapulse")
    assert default_port == ("localhost", "5432", "pizzapulse")


@pytest.fixture(scope="module")
def tiny_dataset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("tiny")
    generate(
        GeneratorConfig(
            start=date(2026, 5, 28),
            end=date(2026, 6, 10),
            now=datetime(2026, 6, 11, 2, 0, tzinfo=IST),
            seed=3,
            scale=0.03,
            out_dir=out,
        )
    )
    return out


@pytest.mark.integration
def test_load_then_integrity_rules_pass(scratch_db_conn, tiny_dataset: Path) -> None:  # type: ignore[no-untyped-def]
    loaded = load(scratch_db_conn, tiny_dataset, replace=True)
    manifest = json.loads((tiny_dataset / "manifest.json").read_text(encoding="utf-8"))
    assert loaded["analytics.orders"] == manifest["rows"]["orders"]
    assert loaded["pii.customer_contacts"] == manifest["rows"]["pii_customer_contacts"]

    with scratch_db_conn.cursor() as cur:
        failures = [r for r in run_integrity(cur) if not r.passed]
        assert failures == []
        # identity sequences were moved past the loaded ids
        cur.execute("SELECT nextval(pg_get_serial_sequence('analytics.orders', 'order_id'))")
        assert cur.fetchone()[0] == manifest["rows"]["orders"] + 1
    scratch_db_conn.rollback()


@pytest.mark.integration
def test_load_refuses_to_overwrite_without_replace(scratch_db_conn, tiny_dataset: Path) -> None:  # type: ignore[no-untyped-def]
    load(scratch_db_conn, tiny_dataset, replace=True)
    with pytest.raises(LoadError, match="not empty"):
        load(scratch_db_conn, tiny_dataset)


@pytest.mark.integration
def test_replace_keeps_account_store_links(scratch_db_conn, tiny_dataset: Path, caplog) -> None:  # type: ignore[no-untyped-def]
    conn = scratch_db_conn
    load(conn, tiny_dataset, replace=True)
    # Everything below is rolled back, so the scratch database stays free of accounts.
    with conn.transaction(force_rollback=True), conn.cursor() as cur:
        cur.execute(
            "INSERT INTO analytics.stores"
            " (store_code, store_name, locality, store_format, opened_on)"
            " VALUES ('HYD-ZZZ', 'Closing Soon', 'Nowhere', 'delivery_only', '2020-01-01')"
        )
        cur.execute(
            "INSERT INTO app.managers (username, display_name, password_hash, manager_role)"
            " VALUES ('it_keep', 'Keep Me', 'x', 'area_manager') RETURNING manager_id"
        )
        manager_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO app.manager_stores (manager_id, store_id) SELECT %s, store_id"
            " FROM analytics.stores WHERE store_code IN ('HYD-BJH', 'HYD-JBH', 'HYD-ZZZ')",
            (manager_id,),
        )
        cur.execute(
            "INSERT INTO app.access_requests (manager_id, store_id) SELECT %s, store_id"
            " FROM analytics.stores WHERE store_code = 'HYD-BJH'",
            (manager_id,),
        )

        with caplog.at_level("WARNING", logger="data.load"):
            loaded = load(conn, tiny_dataset, replace=True)

        def codes(table: str) -> list[str]:
            cur.execute(
                f"SELECT s.store_code FROM {table} l JOIN analytics.stores s USING (store_id)"
                " WHERE l.manager_id = %s ORDER BY 1",
                (manager_id,),
            )
            return [r[0] for r in cur.fetchall()]

        assert codes("app.manager_stores") == ["HYD-BJH", "HYD-JBH"]
        assert codes("app.access_requests") == ["HYD-BJH"]
        assert loaded["app.manager_stores"] == 2 and loaded["app.access_requests"] == 1
        assert "HYD-ZZZ" in caplog.text  # the link to the vanished store is reported
