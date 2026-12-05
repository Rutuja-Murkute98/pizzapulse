"""Tests for the short-lived result cache (pizzapulse.db.cache)."""

from __future__ import annotations

import pytest

from pizzapulse.db import CachingExecutor, QueryExecutionError, QueryResult, StoreScope
from pizzapulse.db.validator import validate_sql

Q1 = validate_sql("SELECT COUNT(*) FROM orders", max_rows=10)
Q2 = validate_sql("SELECT SUM(total_amount) FROM orders", max_rows=10)
A, B = StoreScope.of([1]), StoreScope.of([2])


class CountingRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[int, ...]]] = []
        self.fail = False

    def run(self, query, scope):  # type: ignore[no-untyped-def]
        self.calls.append((query.sql, scope.store_ids))
        if self.fail:
            raise QueryExecutionError("boom")
        return QueryResult(query.sql, ("n",), [(len(self.calls), scope.store_ids[0])], False, 1.0)


def _cache(runner: CountingRunner, now: list[float], **kw) -> CachingExecutor:  # type: ignore[no-untyped-def]
    return CachingExecutor(runner, clock=lambda: now[0], **kw)


def test_same_sql_and_scope_is_served_from_cache() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now)
    first, second = cache.run(Q1, A), cache.run(Q1, A)
    assert first.rows == second.rows and len(runner.calls) == 1
    assert (cache.hits, cache.misses) == (1, 1)


def test_scopes_never_share_results() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now)
    a, b = cache.run(Q1, A), cache.run(Q1, B)
    assert a.rows[0][1] == 1 and b.rows[0][1] == 2 and len(runner.calls) == 2


def test_different_sql_is_a_different_entry() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now)
    cache.run(Q1, A)
    cache.run(Q2, A)
    assert len(runner.calls) == 2


def test_entries_expire() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now, ttl_s=60)
    cache.run(Q1, A)
    now[0] = 59.9
    cache.run(Q1, A)
    now[0] = 61.0
    cache.run(Q1, A)
    assert len(runner.calls) == 2


def test_least_recently_used_is_evicted() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now, max_entries=2)
    cache.run(Q1, A)
    cache.run(Q1, B)
    cache.run(Q1, A)  # A is now most recent
    cache.run(Q2, A)  # evicts (Q1, B)
    cache.run(Q1, A)
    assert len(runner.calls) == 3
    cache.run(Q1, B)
    assert len(runner.calls) == 4


def test_errors_are_not_cached() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now)
    runner.fail = True
    with pytest.raises(QueryExecutionError):
        cache.run(Q1, A)
    runner.fail = False
    assert cache.run(Q1, A).rows and len(runner.calls) == 2


def test_callers_cannot_change_cached_rows() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now)
    cache.run(Q1, A).rows.clear()
    assert cache.run(Q1, A).rows


def test_clear_and_bad_settings() -> None:
    runner, now = CountingRunner(), [0.0]
    cache = _cache(runner, now)
    cache.run(Q1, A)
    cache.clear()
    cache.run(Q1, A)
    assert len(runner.calls) == 2
    with pytest.raises(ValueError):
        CachingExecutor(runner, ttl_s=0)
