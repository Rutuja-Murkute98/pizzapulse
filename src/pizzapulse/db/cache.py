"""A short-lived, per-process cache of query results (Tier 2: faster repeat questions).

Wraps the safe executor. The key is the exact validated SQL **plus the store scope**, so a
result is only ever reused for the same stores; nothing is shared between managers whose
scopes differ. Entries expire after ``ttl_s`` seconds (default 60), so new orders show up
quickly, and the cache holds at most ``max_entries`` results (least recently used evicted).
Errors are never cached. ``RESULT_CACHE_TTL_S=0`` turns it off.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from pizzapulse.db.executor import QueryResult, StoreScope
from pizzapulse.db.validator import ValidatedQuery

logger = logging.getLogger(__name__)


class _Runner(Protocol):
    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        """Run a validated query for a store scope."""
        ...


class CachingExecutor:
    """``Executor`` that reuses recent results for the same SQL and the same store scope."""

    def __init__(
        self,
        inner: _Runner,
        *,
        ttl_s: float = 60.0,
        max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_s <= 0 or max_entries < 1:
            raise ValueError("ttl_s and max_entries must be positive")
        self._inner = inner
        self._ttl_s = ttl_s
        self._max = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, tuple[int, ...]], tuple[float, QueryResult]] = (
            OrderedDict()
        )
        self.hits = 0
        self.misses = 0

    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        """Return a fresh cached result for (SQL, scope), or run the query and remember it."""
        key = (query.sql, scope.store_ids)
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and now - entry[0] < self._ttl_s:
                self._entries.move_to_end(key)
                self.hits += 1
                logger.info("result cache hit (stores=%s)", scope.as_setting())
                return _copy(entry[1])
            self._entries.pop(key, None)
            self.misses += 1
        result = self._inner.run(query, scope)  # errors propagate and are not cached
        with self._lock:
            self._entries[key] = (now, result)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)
        return _copy(result)

    def clear(self) -> None:
        """Forget every cached result (e.g. after a data reload)."""
        with self._lock:
            self._entries.clear()


def _copy(result: QueryResult) -> QueryResult:
    """A result whose row list callers may change without touching the cache."""
    return replace(result, rows=list(result.rows))
