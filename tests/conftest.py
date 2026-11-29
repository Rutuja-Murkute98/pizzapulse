"""Shared pytest fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Databases that hold the real (or shared test) data. A scratch database must be none of these.
_PROTECTED_URL_VARS = ("TEST_DATABASE_URL", "TEST_APP_DATABASE_URL", "TEST_READONLY_DATABASE_URL")


def db_target(conninfo: str) -> tuple[str, str, str]:
    """(host, port, dbname) that a connection string points at, with libpq's defaults filled in."""
    from psycopg.conninfo import conninfo_to_dict

    parts = conninfo_to_dict(conninfo)
    host = str(parts.get("host") or "localhost").lower()
    if host in ("127.0.0.1", "::1"):
        host = "localhost"
    dbname = str(parts.get("dbname") or parts.get("user") or "")
    return host, str(parts.get("port") or "5432"), dbname


def protected_targets(environ: dict[str, str]) -> set[tuple[str, str, str]]:
    """Every database the app or the other integration tests use (from env vars and .env)."""
    from dotenv import dotenv_values

    values = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    values.update(environ)
    targets = {db_target(values[name]) for name in _PROTECTED_URL_VARS if values.get(name)}
    if values.get("POSTGRES_DB"):
        targets.add(
            db_target(
                f"host={values.get('POSTGRES_HOST') or 'localhost'} "
                f"port={values.get('POSTGRES_PORT') or '5432'} dbname={values['POSTGRES_DB']}"
            )
        )
    return targets


@pytest.fixture
def scratch_db_conn() -> Iterator[object]:
    """Owner connection to a THROWAWAY database whose data the test may wipe.

    Set TEST_SCRATCH_DATABASE_URL to an empty database with db/schema.sql applied, e.g.
    postgresql://pizzapulse_admin@localhost:55432/pizzapulse_scratch. The fixture refuses to run
    against the app's database, any other TEST_*_DATABASE_URL database, or any database that
    has user accounts in it: loading data there would delete everyone's store access.
    """
    url = os.getenv("TEST_SCRATCH_DATABASE_URL")
    if not url:
        pytest.skip("TEST_SCRATCH_DATABASE_URL not set")
    if db_target(url) in protected_targets(dict(os.environ)):
        pytest.fail(
            "TEST_SCRATCH_DATABASE_URL points at the app's database (or another test database). "
            "Use a separate throwaway database: these tests wipe its data."
        )
    import psycopg

    with psycopg.connect(url) as conn:
        accounts = conn.execute("SELECT count(*) FROM app.managers").fetchone()[0]
        conn.rollback()
        if accounts:
            pytest.fail(
                f"TEST_SCRATCH_DATABASE_URL database has {accounts} user account(s); refusing to "
                "wipe it. Use an empty database with only db/schema.sql applied."
            )
        yield conn
