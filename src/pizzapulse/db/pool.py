"""Connection pool for the read-only role (the only role that runs generated SQL)."""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from pizzapulse.config import DatabaseSettings


def create_readonly_pool(settings: DatabaseSettings, *, open_now: bool = True) -> ConnectionPool:
    """Create a pool of connections as ``DB_READONLY_USER``.

    The role itself is read-only with role-level timeouts (``db/roles.sql``); the executor
    additionally opens every transaction READ ONLY and sets the store scope per query.
    """
    return ConnectionPool(
        conninfo=settings.readonly_conninfo(),
        min_size=settings.pool_min_size,
        max_size=settings.pool_max_size,
        timeout=settings.pool_timeout_s,
        check=ConnectionPool.check_connection,
        name="pizzapulse-readonly",
        open=open_now,
    )
