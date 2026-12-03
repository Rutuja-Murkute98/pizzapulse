"""Admin-managed store nicknames (``app.store_aliases``), merged with ``stores.yaml``.

Nicknames are used only by the deterministic store matcher; they never reach the LLM. The agent
reads them through ``CachedAliases`` (refreshed every 60 s per process; a database error keeps
the last good copy, so a question is never blocked by this).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import psycopg
from psycopg import errors as pg_errors
from psycopg_pool import ConnectionPool, PoolTimeout

from pizzapulse.semantic.catalog import StoreAliases
from pizzapulse.semantic.stores import alias_key, merge_aliases

logger = logging.getLogger(__name__)
REFRESH_S = 60.0


@dataclass(frozen=True)
class AdminAlias:
    """One admin-added nickname."""

    alias_id: int
    store_code: str
    store_name: str
    alias: str
    created_at: datetime
    created_by: str = ""


class AliasTakenError(ValueError):
    """Another nickname with the same normalised form exists."""


class AliasStore(Protocol):
    """What the admin page and the agent need (a fake is used in tests)."""

    def list_aliases(self) -> list[AdminAlias]:
        """Every admin-added nickname, by store."""
        ...

    def add_alias(self, store_code: str, alias: str, created_by: int) -> int:
        """Add a nickname; raises AliasTakenError if its normalised form exists."""
        ...

    def delete_alias(self, alias_id: int) -> bool:
        """Remove a nickname; False if it didn't exist."""
        ...


class PgAliasStore:
    """``AliasStore`` backed by the app role's pool (autocommit)."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def list_aliases(self) -> list[AdminAlias]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT a.alias_id, a.store_code, coalesce(s.store_name, a.store_code), a.alias, "
                "       a.created_at, coalesce(m.display_name, '') "
                "FROM app.store_aliases a "
                "LEFT JOIN analytics.stores s ON s.store_code = a.store_code "
                "LEFT JOIN app.managers m ON m.manager_id = a.created_by "
                "ORDER BY 3, a.alias"
            ).fetchall()
        return [AdminAlias(*r) for r in rows]

    def add_alias(self, store_code: str, alias: str, created_by: int) -> int:
        text = " ".join(alias.split())
        try:
            with self._pool.connection() as conn:
                row = conn.execute(
                    "INSERT INTO app.store_aliases (store_code, alias, alias_key, created_by) "
                    "VALUES (%s, %s, %s, %s) RETURNING alias_id",
                    (store_code, text, alias_key(text), created_by),
                ).fetchone()
        except pg_errors.UniqueViolation as exc:
            raise AliasTakenError(text) from exc
        assert row is not None
        return int(row[0])

    def delete_alias(self, alias_id: int) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute(
                "DELETE FROM app.store_aliases WHERE alias_id = %s RETURNING alias_id", (alias_id,)
            ).fetchone()
        return row is not None


class CachedAliases:
    """Callable for the agent: ``stores.yaml`` aliases merged with admin nicknames (cached)."""

    def __init__(
        self,
        catalog_stores: Sequence[StoreAliases],
        store: AliasStore,
        *,
        refresh_s: float = REFRESH_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._catalog = list(catalog_stores)
        self._store = store
        self._refresh_s = refresh_s
        self._clock = clock
        self._lock = threading.Lock()
        self._merged = list(catalog_stores)
        self._loaded_at: float | None = None

    def __call__(self) -> list[StoreAliases]:
        now = self._clock()
        with self._lock:
            if self._loaded_at is not None and now - self._loaded_at < self._refresh_s:
                return self._merged
            try:
                extra = [(a.store_code, a.store_name, a.alias) for a in self._store.list_aliases()]
                self._merged = merge_aliases(self._catalog, extra)
            except (psycopg.Error, PoolTimeout) as exc:
                logger.warning("could not load store nicknames: %s", type(exc).__name__)
            self._loaded_at = now
            return self._merged

    def invalidate(self) -> None:
        """Reload on the next call (after an admin change)."""
        with self._lock:
            self._loaded_at = None
