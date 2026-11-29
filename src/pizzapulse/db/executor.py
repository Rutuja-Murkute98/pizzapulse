"""Run validated SQL as the read-only role, scoped to the manager's stores (ADR-0004/0005).

Each query runs in its own transaction that is:

* ``READ ONLY`` (and REPEATABLE READ, so multi-part queries see one snapshot);
* given a ``statement_timeout`` and ``lock_timeout``;
* given ``search_path = analytics``;
* given ``app.store_ids`` for row-level security, as a **bound parameter**, transaction-local;
* always rolled back.

Rows are read through a server-side cursor and capped at ``max_rows`` even if a LIMIT were
somehow missing. Database errors are turned into short, sanitised messages.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import errors as pg_errors
from psycopg_pool import ConnectionPool, PoolTimeout

from pizzapulse.db.validator import ValidatedQuery

logger = logging.getLogger(__name__)

MAX_STORES_PER_SCOPE = 50
_LOCK_TIMEOUT_MS = 1000
_ERROR_MESSAGE_LIMIT = 300


class QueryExecutionError(Exception):
    """The query failed in the database. ``safe_message`` may be shown to the LLM for repair."""

    def __init__(self, safe_message: str, *, sqlstate: str | None = None) -> None:
        super().__init__(safe_message)
        self.safe_message = safe_message
        self.sqlstate = sqlstate


class QueryTimeoutError(QueryExecutionError):
    """The query hit the statement timeout."""


class QueryRejectedError(QueryExecutionError):
    """The database refused the query for security reasons (privileges / read-only)."""


class DatabaseUnavailableError(Exception):
    """No database connection could be obtained."""


@dataclass(frozen=True)
class StoreScope:
    """The stores a request may see. Built from the server-side session, never from the LLM."""

    store_ids: tuple[int, ...]

    def __post_init__(self) -> None:
        if not self.store_ids:
            raise ValueError("a store scope needs at least one store")
        if len(self.store_ids) > MAX_STORES_PER_SCOPE:
            raise ValueError(f"at most {MAX_STORES_PER_SCOPE} stores per scope")
        for sid in self.store_ids:
            if isinstance(sid, bool) or not isinstance(sid, int) or sid <= 0:
                raise ValueError(f"invalid store id: {sid!r}")

    @classmethod
    def of(cls, store_ids: Iterable[int]) -> StoreScope:
        """Build a scope from any iterable of ids (deduplicated, sorted)."""
        return cls(tuple(sorted(set(store_ids))))

    def as_setting(self) -> str:
        """Value for the ``app.store_ids`` setting, e.g. ``'3,7'``."""
        return ",".join(str(s) for s in self.store_ids)


@dataclass(frozen=True)
class QueryResult:
    """Rows returned by a query (at most ``max_rows``)."""

    sql: str
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]
    truncated: bool
    elapsed_ms: float

    @property
    def row_count(self) -> int:
        """Number of rows returned (after the cap)."""
        return len(self.rows)


def _sanitise(exc: psycopg.Error) -> str:
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) or str(exc).splitlines()[0]
    hint = getattr(diag, "message_hint", None)
    text = f"{primary} (hint: {hint})" if hint else primary
    return text[:_ERROR_MESSAGE_LIMIT]


class SafeExecutor:
    """Executes ``ValidatedQuery`` objects with all per-transaction safety settings."""

    def __init__(self, pool: ConnectionPool, *, max_rows: int, statement_timeout_ms: int) -> None:
        if max_rows < 1 or statement_timeout_ms < 1:
            raise ValueError("max_rows and statement_timeout_ms must be positive")
        self._pool = pool
        self._max_rows = max_rows
        self._timeout_ms = statement_timeout_ms

    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        """Run one validated query for one store scope."""
        if not isinstance(query, ValidatedQuery):
            raise TypeError("SafeExecutor only runs ValidatedQuery objects from validate_sql()")
        if not isinstance(scope, StoreScope):
            raise TypeError("scope must be a StoreScope")

        started = time.perf_counter()
        try:
            with self._pool.connection() as conn:
                columns, rows = self._run_in_transaction(conn, query.sql, scope)
        except PoolTimeout as exc:
            raise DatabaseUnavailableError("no database connection available") from exc
        except (pg_errors.QueryCanceled, pg_errors.LockNotAvailable) as exc:
            raise QueryTimeoutError(
                f"query took longer than {self._timeout_ms} ms and was cancelled",
                sqlstate=exc.sqlstate,
            ) from exc
        except (pg_errors.InsufficientPrivilege, pg_errors.ReadOnlySqlTransaction) as exc:
            logger.warning("database rejected a validated query: %s", _sanitise(exc))
            raise QueryRejectedError("the query is not permitted", sqlstate=exc.sqlstate) from exc
        except psycopg.OperationalError as exc:
            if exc.sqlstate is None:  # connection-level failure, not a query problem
                raise DatabaseUnavailableError("database connection failed") from exc
            raise QueryExecutionError(_sanitise(exc), sqlstate=exc.sqlstate) from exc
        except psycopg.Error as exc:
            raise QueryExecutionError(_sanitise(exc), sqlstate=exc.sqlstate) from exc

        truncated = len(rows) > self._max_rows
        result = QueryResult(
            sql=query.sql,
            columns=columns,
            rows=rows[: self._max_rows],
            truncated=truncated,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        logger.info(
            "query ok: rows=%d truncated=%s elapsed_ms=%.1f stores=%s",
            result.row_count,
            truncated,
            result.elapsed_ms,
            scope.as_setting(),
        )
        return result

    def _run_in_transaction(
        self, conn: psycopg.Connection, sql: str, scope: StoreScope
    ) -> tuple[tuple[str, ...], list[tuple[Any, ...]]]:
        with conn.transaction(force_rollback=True):
            with conn.cursor() as setup:
                setup.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                setup.execute(
                    "SELECT set_config('statement_timeout', %s, true),"
                    "       set_config('lock_timeout', %s, true),"
                    "       set_config('search_path', 'analytics', true),"
                    "       set_config('app.store_ids', %s, true)",
                    (str(self._timeout_ms), str(_LOCK_TIMEOUT_MS), scope.as_setting()),
                )
            with conn.cursor(name="pizzapulse_query") as cur:
                cur.execute(sql)
                rows = cur.fetchmany(self._max_rows + 1)
                columns = tuple(d.name for d in (cur.description or ()))
        return columns, rows
