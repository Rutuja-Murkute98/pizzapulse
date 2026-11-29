"""Rate limits shared by every gunicorn worker, kept in PostgreSQL (``app.rate_limit_events``).

The in-memory ``RateLimiter`` in ``web.security`` counts per process, so with N workers a user
really gets N times the configured limit. ``PgRateLimiter`` keeps a sliding window of events in
the database instead, so the limit holds across workers and restarts.

* Each check runs in one short transaction that takes a per-bucket advisory lock, drops the
  bucket's expired events, counts the rest and records the new one, so concurrent requests from
  different workers can't both slip under the limit.
* Buckets are SHA-256 hashes of ``"<limiter>:<key>"``: no IP addresses or usernames are stored.
* Events older than ``RETENTION_S`` are purged now and then, so the table stays tiny.
* If the database can't be reached, the limiter falls back to per-process limits (logged) rather
  than locking everyone out; sign-in and chat need the database anyway.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
from typing import Protocol

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from pizzapulse.web.security import RateLimiter

logger = logging.getLogger(__name__)

RETENTION_S = 3600  # longest window a limiter may use; older events are purged
PURGE_EVERY = 200  # run the table-wide purge on every n-th check (per process)


class Limiter(Protocol):
    """What the views need from a rate limiter."""

    def allow(self, key: str) -> bool:
        """Record an event for ``key`` and return False if it is over the limit."""
        ...

    def retry_after(self, key: str) -> int:
        """Seconds until ``key`` may try again."""
        ...


class PgRateLimiter:
    """At most ``limit`` events per ``window_s`` seconds per key, across all processes."""

    def __init__(
        self,
        pool: ConnectionPool,
        name: str,
        limit: int,
        window_s: float = 60.0,
        *,
        fallback: Limiter | None = None,
    ) -> None:
        if limit < 1:
            raise ValueError("limit must be positive")
        if not 0 < window_s <= RETENTION_S:
            raise ValueError(f"window_s must be in (0, {RETENTION_S}]")
        self.name = name
        self.limit = limit
        self.window_s = float(window_s)
        self._pool = pool
        self._fallback = fallback or RateLimiter(limit, window_s)
        self._checks = itertools.count(1)

    def bucket(self, key: str) -> str:
        """The stored (hashed) bucket for a key."""
        return hashlib.sha256(f"{self.name}:{key}".encode()).hexdigest()

    def allow(self, key: str) -> bool:
        """Record an event for ``key`` and return False if it is over the limit."""
        bucket = self.bucket(key)
        try:
            with self._pool.connection() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (bucket,))
                conn.execute(
                    "DELETE FROM app.rate_limit_events "
                    "WHERE bucket = %s AND hit_at < now() - make_interval(secs => %s)",
                    (bucket, self.window_s),
                )
                row = conn.execute(
                    "SELECT count(*) FROM app.rate_limit_events WHERE bucket = %s", (bucket,)
                ).fetchone()
                if row is not None and row[0] >= self.limit:
                    return False
                conn.execute("INSERT INTO app.rate_limit_events (bucket) VALUES (%s)", (bucket,))
                if next(self._checks) % PURGE_EVERY == 0:
                    conn.execute(
                        "DELETE FROM app.rate_limit_events "
                        "WHERE hit_at < now() - make_interval(secs => %s)",
                        (float(RETENTION_S),),
                    )
            return True
        except (psycopg.Error, PoolTimeout) as exc:
            self._warn(exc)
            return self._fallback.allow(key)

    def retry_after(self, key: str) -> int:
        """Seconds until the oldest event in the window expires (0 if there is none)."""
        try:
            with self._pool.connection() as conn:
                row = conn.execute(
                    "SELECT extract(epoch FROM min(hit_at) + make_interval(secs => %s) - now()) "
                    "FROM app.rate_limit_events "
                    "WHERE bucket = %s AND hit_at >= now() - make_interval(secs => %s)",
                    (self.window_s, self.bucket(key), self.window_s),
                ).fetchone()
        except (psycopg.Error, PoolTimeout) as exc:
            self._warn(exc)
            return self._fallback.retry_after(key)
        if row is None or row[0] is None:
            return 0
        return max(1, int(float(row[0])) + 1)

    def _warn(self, exc: Exception) -> None:
        logger.warning(
            "rate limiter %s: database unavailable (%s); using per-process limits",
            self.name,
            type(exc).__name__,
        )
