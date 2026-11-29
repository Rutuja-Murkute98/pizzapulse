"""Tests for the database-backed rate limiter (pizzapulse.web.ratelimit)."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from psycopg_pool import PoolTimeout

from pizzapulse.web.ratelimit import RETENTION_S, PgRateLimiter
from pizzapulse.web.security import RateLimiter


class DownPool:
    """A pool whose database is unreachable."""

    @contextmanager
    def connection(self) -> Iterator[Any]:
        raise PoolTimeout("no connection")
        yield  # pragma: no cover


def test_buckets_are_hashed_and_namespaced() -> None:
    chat = PgRateLimiter(DownPool(), "chat", 5)  # type: ignore[arg-type]
    login = PgRateLimiter(DownPool(), "login", 5)  # type: ignore[arg-type]
    bucket = chat.bucket("10.0.0.7")
    assert len(bucket) == 64 and "10.0.0.7" not in bucket
    assert bucket == chat.bucket("10.0.0.7") != login.bucket("10.0.0.7")


@pytest.mark.parametrize(("limit", "window"), [(0, 60), (5, 0), (5, RETENTION_S + 1)])
def test_bad_settings_rejected(limit: int, window: float) -> None:
    with pytest.raises(ValueError):
        PgRateLimiter(DownPool(), "chat", limit, window)  # type: ignore[arg-type]


def test_falls_back_to_per_process_limits_when_the_database_is_down(caplog) -> None:  # type: ignore[no-untyped-def]
    limiter = PgRateLimiter(DownPool(), "chat", 2, fallback=RateLimiter(2))  # type: ignore[arg-type]
    assert [limiter.allow("m1") for _ in range(3)] == [True, True, False]
    assert limiter.retry_after("m1") >= 1
    assert "database unavailable" in caplog.text


@pytest.fixture
def pg_limiter_pool() -> Iterator[Any]:
    url = os.getenv("TEST_APP_DATABASE_URL")
    if not url:
        pytest.skip("TEST_APP_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=4, kwargs={"autocommit": True}) as pool:
        yield pool


@pytest.mark.integration
def test_limit_is_shared_between_limiter_instances(pg_limiter_pool) -> None:  # type: ignore[no-untyped-def]
    """Two instances stand in for two gunicorn workers: together they get `limit` events."""
    name = f"it-{uuid.uuid4().hex[:8]}"
    workers = [PgRateLimiter(pg_limiter_pool, name, 3) for _ in range(2)]
    results = [workers[i % 2].allow("manager:1") for i in range(5)]
    assert results == [True, True, True, False, False]
    assert 1 <= workers[0].retry_after("manager:1") <= 61
    assert workers[1].allow("manager:2")  # other keys are unaffected
    assert workers[0].retry_after("manager:3") == 0
    with pg_limiter_pool.connection() as conn:
        buckets = [w.bucket(k) for w in workers[:1] for k in ("manager:1", "manager:2")]
        conn.execute("DELETE FROM app.rate_limit_events WHERE bucket = ANY(%s)", (buckets,))


@pytest.mark.integration
def test_events_expire_after_the_window(pg_limiter_pool) -> None:  # type: ignore[no-untyped-def]
    limiter = PgRateLimiter(pg_limiter_pool, f"it-{uuid.uuid4().hex[:8]}", 1, window_s=0.5)
    assert limiter.allow("k") and not limiter.allow("k")
    with pg_limiter_pool.connection() as conn:
        conn.execute("SELECT pg_sleep(0.6)")
    assert limiter.allow("k")
    with pg_limiter_pool.connection() as conn:
        conn.execute("DELETE FROM app.rate_limit_events WHERE bucket = %s", (limiter.bucket("k"),))


def test_app_factory_uses_shared_limits_only_with_a_real_pool() -> None:
    from pizzapulse.web import _limiter

    assert isinstance(_limiter(None, "chat", 10), RateLimiter)
    shared = _limiter(DownPool(), "chat", 10)  # type: ignore[arg-type]
    assert isinstance(shared, PgRateLimiter) and shared.name == "chat" and shared.limit == 10
