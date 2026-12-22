"""Scheduled reports and alerts (pizzapulse.reports) and the scheduler (pizzapulse.scheduler)."""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from test_web import FakeBackend, FakeRepository

from pizzapulse.agent import AgentResponse
from pizzapulse.config import ConfigError
from pizzapulse.db import QueryResult, StoreScope, ValidatedQuery, validate_sql
from pizzapulse.reports import (
    CLAIM_LEASE,
    MAX_CONSECUTIVE_FAILURES,
    MAX_SCHEDULES,
    AlertHit,
    NewSchedule,
    Notification,
    Schedule,
    ScheduleRunner,
    alert_message,
    alert_metrics,
    alert_sql,
    describe,
    evaluate,
    format_value,
    next_run,
)
from pizzapulse.scheduler import poll_seconds, serve
from pizzapulse.semantic import load_catalog
from pizzapulse.semantic.dates import DEFAULT_TZ, resolve_date_phrase

IST = DEFAULT_TZ
# Saturday 5 Dec 2026, 10:30 IST
NOW = datetime(2026, 12, 5, 10, 30, tzinfo=IST)


class FakeScheduleStore:
    """In-memory ``ScheduleStore`` (also used by the web tests)."""

    def __init__(self) -> None:
        self.schedules: dict[int, Schedule] = {}
        self.notifications: list[tuple[int, Notification]] = []  # (manager_id, item)
        self.notification_keys: set[tuple[int, datetime, str]] = set()
        self.finished: list[tuple[int, str]] = []
        self.pruned = 0

    def list_schedules(self, manager_id: int) -> list[Schedule]:
        return [s for s in self.schedules.values() if s.manager_id == manager_id]

    def create_schedule(
        self, manager_id: int, new: NewSchedule, next_run_at: datetime
    ) -> Schedule | None:
        if len(self.list_schedules(manager_id)) >= MAX_SCHEDULES:
            return None
        sid = max(self.schedules, default=0) + 1
        s = Schedule(
            **new.__dict__,
            schedule_id=sid,
            manager_id=manager_id,
            next_run_at=next_run_at,
            created_at=NOW,
        )
        self.schedules[sid] = s
        return s

    def _mine(self, manager_id: int, schedule_id: int) -> Schedule | None:
        s = self.schedules.get(schedule_id)
        return s if s is not None and s.manager_id == manager_id else None

    def delete_schedule(self, manager_id: int, schedule_id: int) -> bool:
        if self._mine(manager_id, schedule_id) is None:
            return False
        del self.schedules[schedule_id]
        return True

    def set_paused(
        self, manager_id: int, schedule_id: int, paused: bool, next_run_at: datetime | None
    ) -> bool:
        s = self._mine(manager_id, schedule_id)
        if s is None:
            return False
        self.schedules[schedule_id] = replace(
            s,
            paused=paused,
            next_run_at=next_run_at or s.next_run_at,
            consecutive_failures=0 if not paused else s.consecutive_failures,
        )
        return True

    def run_soon(self, manager_id: int, schedule_id: int, when: datetime) -> bool:
        s = self._mine(manager_id, schedule_id)
        if s is None or s.paused:
            return False
        self.schedules[schedule_id] = replace(s, next_run_at=when)
        return True

    def claim_due(self, now: datetime, limit: int) -> list[Schedule]:
        due = sorted(
            (
                s
                for s in self.schedules.values()
                if not s.paused
                and s.next_run_at <= now  # type: ignore[operator]
                and (s.claimed_at is None or s.claimed_at <= now - CLAIM_LEASE)
            ),
            key=lambda s: s.next_run_at,  # type: ignore[arg-type,return-value]
        )[:limit]
        for s in due:
            self.schedules[s.schedule_id] = replace(s, claimed_at=now)
        return [self.schedules[s.schedule_id] for s in due]

    def finish_run(
        self,
        schedule_id: int,
        status: str,
        when: datetime,
        next_run_at: datetime,
        consecutive_failures: int,
        pause: bool,
        claimed_at: datetime,
    ) -> bool:
        if (
            schedule_id not in self.schedules
            or self.schedules[schedule_id].claimed_at != claimed_at
        ):
            return False
        self.finished.append((schedule_id, status))
        if schedule_id in self.schedules:
            self.schedules[schedule_id] = replace(
                self.schedules[schedule_id],
                last_run_at=when,
                last_status=status,
                next_run_at=next_run_at,
                claimed_at=None,
                consecutive_failures=consecutive_failures,
                paused=self.schedules[schedule_id].paused or pause,
            )
        return True

    def notify(
        self,
        manager_id: int,
        schedule_id: int | None,
        kind: str,
        title: str,
        body: str,
        sql: str | None = None,
        run_at: datetime | None = None,
    ) -> None:
        if schedule_id is not None and run_at is not None:
            key = (schedule_id, run_at, kind)
            if key in self.notification_keys:
                return
            self.notification_keys.add(key)
        nid = len(self.notifications) + 1
        item = Notification(nid, schedule_id, kind, title, body, sql, NOW, None)
        self.notifications.append((manager_id, item))

    def inbox(self, manager_id: int, limit: int = 30) -> list[Notification]:
        return [n for m, n in reversed(self.notifications) if m == manager_id][:limit]

    def unread_count(self, manager_id: int) -> int:
        return sum(1 for m, n in self.notifications if m == manager_id and n.read_at is None)

    def mark_read(self, manager_id: int, notification_id: int) -> bool:
        for i, (m, n) in enumerate(self.notifications):
            if m == manager_id and n.notification_id == notification_id and n.read_at is None:
                self.notifications[i] = (m, replace(n, read_at=NOW))
                return True
        return False

    def mark_all_read(self, manager_id: int) -> int:
        changed = 0
        for i, (m, n) in enumerate(self.notifications):
            if m == manager_id and n.read_at is None:
                self.notifications[i] = (m, replace(n, read_at=NOW))
                changed += 1
        return changed

    def prune(self, keep_days: int = 90) -> int:
        self.pruned += 1
        return 0


class FakeExecutor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, error: bool = False) -> None:
        self.rows = rows or []
        self.error = error
        self.calls: list[tuple[ValidatedQuery, StoreScope]] = []

    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        self.calls.append((query, scope))
        if self.error:
            raise RuntimeError("database went away")
        return QueryResult(query.sql, ("store", "value"), list(self.rows), False, 1.0)


def report(**kw: Any) -> NewSchedule:
    base: dict[str, Any] = {
        "kind": "report",
        "title": "Weekly sales",
        "frequency": "daily",
        "hour": 9,
        "question": "Revenue by store last week",
    }
    return NewSchedule(**{**base, **kw})


def alert(**kw: Any) -> NewSchedule:
    base: dict[str, Any] = {
        "kind": "alert",
        "title": "Late deliveries",
        "frequency": "daily",
        "hour": 9,
        "metric_key": "late_delivery_rate",
        "period": "yesterday",
        "comparator": "above",
        "threshold": Decimal("15"),
    }
    return NewSchedule(**{**base, **kw})


def _runner(
    store: FakeScheduleStore,
    *,
    backend: Any = None,
    executor: FakeExecutor | None = None,
    clock: datetime = NOW,
) -> ScheduleRunner:
    return ScheduleRunner(
        store,
        FakeRepository(),
        backend or FakeBackend(),
        executor or FakeExecutor(),
        load_catalog(),
        clock=lambda: clock,
    )


def _due(store: FakeScheduleStore, new: NewSchedule, manager_id: int = 1) -> Schedule:
    created = store.create_schedule(manager_id, new, NOW - timedelta(minutes=1))
    assert created is not None
    return created


# ----------------------------------------------------------------------------- timing
@pytest.mark.parametrize(
    ("frequency", "hour", "weekday", "expected"),
    [
        ("daily", 11, None, datetime(2026, 12, 5, 11, 0, tzinfo=IST)),  # later today
        ("daily", 9, None, datetime(2026, 12, 6, 9, 0, tzinfo=IST)),  # passed: tomorrow
        ("daily", 10, None, datetime(2026, 12, 6, 10, 0, tzinfo=IST)),  # 10:00 < 10:30
        ("weekly", 9, 0, datetime(2026, 12, 7, 9, 0, tzinfo=IST)),  # next Monday
        ("weekly", 11, 5, datetime(2026, 12, 5, 11, 0, tzinfo=IST)),  # Saturday, later today
        ("weekly", 9, 5, datetime(2026, 12, 12, 9, 0, tzinfo=IST)),  # Saturday, passed
    ],
)
def test_next_run_is_in_ist(
    frequency: str, hour: int, weekday: int | None, expected: datetime
) -> None:
    got = next_run(frequency, hour, weekday, NOW.astimezone(UTC))
    assert got == expected and got > NOW


def test_next_run_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        next_run("daily", 9, None, datetime(2026, 12, 5, 10, 30))  # naive
    with pytest.raises(ValueError):
        next_run("hourly", 9, None, NOW)
    with pytest.raises(ValueError):
        next_run("weekly", 9, None, NOW)
    with pytest.raises(ValueError):
        next_run("daily", 24, None, NOW)


def test_describe() -> None:
    assert describe("daily", 9, None) == "Every day at 09:00 IST"
    assert describe("weekly", 18, 0) == "Every Monday at 18:00 IST"


# ----------------------------------------------------------------------------- alerts
def test_alert_metrics_are_per_order_aggregates() -> None:
    keys = {m.key for m in alert_metrics(load_catalog())}
    assert {"revenue", "order_count", "late_delivery_rate", "cancellation_rate"} <= keys
    assert "new_customers" not in keys  # full-query metric
    assert "avg_rating" not in keys  # no orders join, so no order date or store


def test_every_alert_metric_builds_valid_sql() -> None:
    period = resolve_date_phrase("last 7 days", NOW)
    for metric in alert_metrics(load_catalog()):
        sql = alert_sql(metric, period)
        query = validate_sql(sql, max_rows=200)
        assert "stores" in query.tables and "o.order_date_ist >= DATE '2026-11-28'" in sql
        assert "GROUP BY o.store_id" in sql and "LEFT JOIN" in sql


def test_alert_sql_rejects_query_metrics() -> None:
    catalog = load_catalog()
    with pytest.raises(ValueError):
        alert_sql(catalog.metric("new_customers"), resolve_date_phrase("yesterday", NOW))


def test_evaluate_and_message() -> None:
    rows = [("Banjara Hills", Decimal("18.4")), ("Gachibowli", None), ("Kondapur", 9.5)]
    hits = evaluate(rows, "above", Decimal("15"))
    assert hits == [AlertHit("Banjara Hills", Decimal("18.4"))]
    assert [h.store for h in evaluate(rows, "below", Decimal("15"))] == ["Kondapur"]
    with pytest.raises(ValueError):
        evaluate(rows, "equals", Decimal("1"))
    metric = load_catalog().metric("late_delivery_rate")
    title, body = alert_message(
        metric, resolve_date_phrase("yesterday", NOW), "above", Decimal("15"), hits
    )
    assert title == "Late delivery rate above 15% at 1 store"
    assert "Fri 4 Dec 2026" in body and "• Banjara Hills: 18.4%" in body


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [
        (Decimal("123456.7"), "INR", "₹123,457"),
        (Decimal("15"), "percent", "15%"),
        (Decimal("18.43"), "percent", "18.4%"),
        (Decimal("32.54"), "minutes", "32.5 min"),
        (Decimal("1306"), "count", "1,306"),
        (Decimal("4.2"), "rating", "4.20"),
    ],
)
def test_format_value(value: Decimal, unit: str, text: str) -> None:
    assert format_value(value, unit) == text


# ----------------------------------------------------------------------------- runner
def test_report_runs_through_the_agent_with_the_owners_scope() -> None:
    store, backend = FakeScheduleStore(), FakeBackend()
    s = _due(store, report(), manager_id=2)
    assert _runner(store, backend=backend).run_due() == 1
    question, scope, history, _ = backend.calls[0]
    assert question == "Revenue by store last week" and history == []
    assert scope == StoreScope.of([1, 2, 3])
    manager_id, n = store.notifications[0]
    assert manager_id == 2 and n.kind == "report" and n.title == "Weekly sales"
    assert n.body.startswith("You sold 42 pizzas.") and "Assumptions:" in n.body
    assert n.sql == "SELECT 42 LIMIT 500"
    assert store.finished == [(s.schedule_id, "sent")]
    # claimed and moved forward, so it doesn't run again until tomorrow 09:00 IST
    assert store.schedules[s.schedule_id].next_run_at == datetime(2026, 12, 6, 9, tzinfo=IST)
    assert _runner(store, backend=backend).run_due() == 0


def test_abandoned_claim_is_retried_after_lease() -> None:
    store = FakeScheduleStore()
    due = _due(store, report())

    first = store.claim_due(NOW, 1)
    assert first == [replace(due, claimed_at=NOW)]
    assert store.schedules[due.schedule_id].next_run_at == due.next_run_at
    assert store.claim_due(NOW + CLAIM_LEASE - timedelta(seconds=1), 1) == []

    retried = store.claim_due(NOW + CLAIM_LEASE, 1)
    assert len(retried) == 1 and retried[0].schedule_id == due.schedule_id
    assert store.schedules[due.schedule_id].claimed_at == NOW + CLAIM_LEASE


def test_report_claim_recovers_after_restart_without_skipping_or_duplicate_delivery() -> None:
    """Persisted claim is leased; retry after restart delivers one inbox item per run slot."""

    class CrashAfterNotifyStore(FakeScheduleStore):
        crashed = False

        def finish_run(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            if not self.crashed:
                self.crashed = True
                raise RuntimeError("simulated process stop after inbox write")
            return super().finish_run(*args, **kwargs)

    store = CrashAfterNotifyStore()
    due = _due(store, report())
    current = [NOW]
    backend = FakeBackend()
    first_runner = ScheduleRunner(
        store, FakeRepository(), backend, FakeExecutor(), load_catalog(), clock=lambda: current[0]
    )
    with pytest.raises(RuntimeError, match="simulated process stop"):
        first_runner.run_due()
    assert store.schedules[due.schedule_id].next_run_at == due.next_run_at  # still due
    assert len(store.notifications) == 1

    # Simulate a fresh process: it cannot claim before expiry, then recovers the due row.
    current[0] = NOW + CLAIM_LEASE - timedelta(seconds=1)
    assert first_runner.run_due() == 0
    current[0] = NOW + CLAIM_LEASE
    restarted_runner = ScheduleRunner(
        store, FakeRepository(), backend, FakeExecutor(), load_catalog(), clock=lambda: current[0]
    )
    assert restarted_runner.run_due() == 1
    assert len(backend.calls) == 2  # recomputed after the interrupted attempt
    assert len(store.notifications) == 1  # idempotency key suppresses a second delivery
    assert store.schedules[due.schedule_id].next_run_at > current[0]


def test_report_claim_recovers_after_restart_before_inbox_write() -> None:
    store = FakeScheduleStore()
    due = _due(store, report())

    # The old scheduler has claimed the row but stops before invoking the report or writing inbox.
    assert store.claim_due(NOW, 1) == [replace(due, claimed_at=NOW)]
    assert store.notifications == []
    assert store.schedules[due.schedule_id].next_run_at == due.next_run_at

    backend = FakeBackend()
    restarted_runner = ScheduleRunner(
        store,
        FakeRepository(),
        backend,
        FakeExecutor(),
        load_catalog(),
        clock=lambda: NOW + CLAIM_LEASE,
    )
    assert restarted_runner.run_due() == 1
    assert len(backend.calls) == 1
    assert len(store.notifications) == 1
    assert store.notifications[0][1].kind == "report"
    assert store.finished == [(due.schedule_id, "sent")]


class ClarifyingBackend(FakeBackend):
    def ask(self, question, scope, history, request_id):  # type: ignore[no-untyped-def]
        return AgentResponse(request_id=request_id, status="clarify", answer="Which store?")


def test_unanswered_report_becomes_a_problem_item() -> None:
    store = FakeScheduleStore()
    _due(store, report())
    _runner(store, backend=ClarifyingBackend()).run_due()
    _, n = store.notifications[0]
    assert n.kind == "problem" and "Which store?" in n.body and n.sql is None
    assert store.finished[0][1] == "not answered (clarify)"


def test_schedule_pauses_after_repeated_failures_and_resume_resets_count() -> None:
    store = FakeScheduleStore()
    backend = ClarifyingBackend()
    scheduled = _due(store, report())
    runner = _runner(store, backend=backend)

    for attempt in range(MAX_CONSECUTIVE_FAILURES):
        if attempt:
            assert store.run_soon(1, scheduled.schedule_id, NOW)
        assert runner.run_due() == 1

    paused = store.schedules[scheduled.schedule_id]
    assert paused.paused
    assert paused.consecutive_failures == MAX_CONSECUTIVE_FAILURES
    assert paused.last_status.startswith("paused after 5 consecutive failures")
    assert store.notifications[-1][1].body.endswith("resume it on the Schedules page.")
    assert not store.run_soon(1, scheduled.schedule_id, NOW)
    assert runner.run_due() == 0 and len(store.finished) == MAX_CONSECUTIVE_FAILURES

    assert store.set_paused(1, scheduled.schedule_id, False, NOW)
    assert store.schedules[scheduled.schedule_id].consecutive_failures == 0
    success = _runner(store).run_due()
    assert success == 1
    assert store.schedules[scheduled.schedule_id].consecutive_failures == 0


def test_alert_notifies_only_when_a_store_crosses() -> None:
    store = FakeScheduleStore()
    s = _due(store, alert())
    quiet = FakeExecutor([("Banjara Hills", Decimal("8.0"))])
    _runner(store, executor=quiet).run_due()
    assert store.notifications == [] and store.finished[-1][1].startswith("checked")
    query, scope = quiet.calls[0]
    assert scope == StoreScope.of([1])
    assert "2026-12-04" in query.sql and "2026-12-05" in query.sql
    assert "LIMIT 200" in query.sql

    store.run_soon(1, s.schedule_id, NOW)
    loud = FakeExecutor([("Banjara Hills", Decimal("21.5"))])
    _runner(store, executor=loud).run_due()
    _, n = store.notifications[0]
    assert n.kind == "alert" and "21.5%" in n.body and n.sql == loud.calls[0][0].sql
    assert store.finished[-1][1] == "alert sent (1 store)"


@pytest.mark.parametrize(
    ("manager_id", "status"),
    [
        (3, "skipped: the account can't sign in"),  # inactive
        (4, "skipped: no stores assigned"),
        (99, "skipped: the account can't sign in"),  # deleted
    ],
)
def test_runs_are_skipped_for_accounts_that_cant_see_data(manager_id: int, status: str) -> None:
    store, backend = FakeScheduleStore(), FakeBackend()
    _due(store, report(), manager_id=manager_id)
    _runner(store, backend=backend).run_due()
    assert backend.calls == [] and store.notifications == []
    assert store.finished[0][1] == status


def test_a_failing_schedule_does_not_stop_the_others() -> None:
    store, backend = FakeScheduleStore(), FakeBackend()
    _due(store, alert())
    _due(store, report())
    _runner(store, backend=backend, executor=FakeExecutor(error=True)).run_due()
    statuses = [status for _, status in store.finished]
    assert statuses == ["failed: error while running", "sent"]
    kinds = [n.kind for _, n in store.notifications]
    assert kinds == ["problem", "report"]
    assert "database went away" not in store.notifications[0][1].body


def test_unknown_metric_is_a_problem() -> None:
    store = FakeScheduleStore()
    _due(store, alert(metric_key="vanished"))
    _runner(store).run_due()
    assert store.finished[0][1] == "failed: unknown metric"
    assert store.notifications[0][1].kind == "problem"


def test_paused_schedules_do_not_run() -> None:
    store, backend = FakeScheduleStore(), FakeBackend()
    s = _due(store, report())
    store.set_paused(1, s.schedule_id, True, None)
    assert _runner(store, backend=backend).run_due() == 0 and backend.calls == []


# --------------------------------------------------------------------------- scheduler
def test_poll_seconds() -> None:
    assert poll_seconds({}) == 60
    assert poll_seconds({"SCHEDULER_POLL_SECONDS": "30"}) == 30
    for bad in ("5", "abc", "99999"):
        with pytest.raises(ConfigError):
            poll_seconds({"SCHEDULER_POLL_SECONDS": bad})


def test_serve_once_runs_and_prunes() -> None:
    store = FakeScheduleStore()
    _due(store, report())
    assert serve(_runner(store), store, poll=60, stop=threading.Event(), once=True) == 0
    assert store.finished and store.pruned == 1


class BrokenRunner:
    def __init__(self) -> None:
        self.calls = 0

    def run_due(self) -> int:
        self.calls += 1
        raise RuntimeError("db down")


def test_serve_survives_errors_until_stopped() -> None:
    runner, stop = BrokenRunner(), threading.Event()
    assert serve(runner, FakeScheduleStore(), poll=60, stop=threading.Event(), once=True) == 1  # type: ignore[arg-type]
    thread = threading.Thread(
        target=serve, args=(runner, FakeScheduleStore()), kwargs={"poll": 0.01, "stop": stop}
    )
    thread.start()
    while runner.calls < 3:
        threading.Event().wait(0.01)
    stop.set()
    thread.join(timeout=2)
    assert not thread.is_alive()


# -------------------------------------------------------------------------- PostgreSQL
@pytest.mark.integration
def test_pg_schedule_store_round_trip() -> None:
    app_url, admin_url = os.getenv("TEST_APP_DATABASE_URL"), os.getenv("TEST_DATABASE_URL")
    if not (app_url and admin_url):
        pytest.skip("TEST_APP_DATABASE_URL and TEST_DATABASE_URL not set")
    import psycopg
    from psycopg_pool import ConnectionPool

    from pizzapulse.reports import PgScheduleStore
    from pizzapulse.web.repository import PgRepository

    tag = uuid.uuid4().hex[:8]
    with ConnectionPool(app_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
        repo, store = PgRepository(pool), PgScheduleStore(pool)
        me = repo.create_signup(f"it_sch_{tag}", "IT Schedules", "x", "store_manager", [])
        other = repo.create_signup(f"it_sch2_{tag}", "IT Other", "x", "store_manager", [])
        try:
            past = datetime.now(UTC) - timedelta(minutes=1)
            r = store.create_schedule(me, report(), past)
            a = store.create_schedule(me, alert(), past + timedelta(days=1))
            assert r is not None and a is not None and a.threshold == Decimal("15")
            assert [s.kind for s in store.list_schedules(me)] == ["report", "alert"]
            assert store.list_schedules(other) == []
            assert not store.delete_schedule(other, r.schedule_id)  # not theirs

            later = datetime.now(UTC) + timedelta(hours=5)
            claimed = store.claim_due(datetime.now(UTC), 50)
            assert r.schedule_id in {s.schedule_id for s in claimed}
            assert a.schedule_id not in {s.schedule_id for s in claimed}  # not due yet
            again = store.claim_due(datetime.now(UTC), 50)
            assert all(s.manager_id != me for s in again)  # claim lease is active
            recovered = store.claim_due(datetime.now(UTC) + CLAIM_LEASE, 50)
            assert r.schedule_id in {s.schedule_id for s in recovered}  # stale claim is retried
            old = next(s for s in claimed if s.schedule_id == r.schedule_id)
            new = next(s for s in recovered if s.schedule_id == r.schedule_id)
            assert old.claimed_at and new.claimed_at
            assert not store.finish_run(
                r.schedule_id, "stale", datetime.now(UTC), later, 5, True, old.claimed_at
            )
            assert store.list_schedules(me)[0].claimed_at == new.claimed_at
            assert store.finish_run(
                r.schedule_id, "sent", datetime.now(UTC), later, 0, False, new.claimed_at
            )
            assert store.list_schedules(me)[0].last_status == "sent"
            assert store.list_schedules(me)[0].consecutive_failures == 0

            assert store.set_paused(me, a.schedule_id, True, None)
            assert not store.run_soon(me, a.schedule_id, past)  # paused
            assert store.set_paused(me, a.schedule_id, False, later)
            assert store.run_soon(me, a.schedule_id, past)

            store.notify(me, r.schedule_id, "report", "Weekly sales", "Body", "SELECT 1")
            store.notify(me, None, "alert", "Late", "Body 2")
            assert store.unread_count(me) == 2 and store.unread_count(other) == 0
            first = store.inbox(me)[0]
            assert first.title == "Late" and first.read_at is None
            assert not store.mark_read(other, first.notification_id)
            assert store.mark_read(me, first.notification_id)
            assert store.mark_all_read(me) == 1 and store.unread_count(me) == 0
            assert store.prune() >= 0

            for _ in range(MAX_SCHEDULES - 2):
                assert store.create_schedule(me, report(), later) is not None
            assert store.create_schedule(me, report(), later) is None
            assert store.delete_schedule(me, r.schedule_id)
            assert store.inbox(me)[-1].schedule_id is None  # ON DELETE SET NULL
        finally:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute("DELETE FROM app.managers WHERE manager_id = ANY(%s)", ([me, other],))


@pytest.mark.integration
def test_every_alert_metric_runs_on_the_database() -> None:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    from pizzapulse.db import SafeExecutor

    period = resolve_date_phrase("last 7 days", datetime.now(UTC))
    with ConnectionPool(url, min_size=1, max_size=2, open=True) as pool:
        executor = SafeExecutor(pool, max_rows=200, statement_timeout_ms=30000)
        for metric in alert_metrics(load_catalog()):
            result = executor.run(
                validate_sql(alert_sql(metric, period), max_rows=200), StoreScope.of([1])
            )
            assert result.columns == ("store", metric.key)
            assert len(result.rows) <= 1  # one store in scope (row-level security)


def test_zero_revenue_notifies_with_data_warning():
    store = FakeScheduleStore()
    _due(store, alert(metric_key="revenue", comparator="below", threshold=Decimal("100")))
    _runner(store, executor=FakeExecutor([("Banjara Hills", 0)])).run_due()
    assert "missing data" in store.notifications[0][1].body
    assert not evaluate([("A", None), ("B", 100)], "below", Decimal("100"))


@pytest.mark.integration
def test_empty_period_includes_zero_sales_but_no_average():
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    from pizzapulse.db import SafeExecutor

    period = resolve_date_phrase("yesterday", datetime(2099, 1, 1, tzinfo=UTC))
    with ConnectionPool(url, min_size=1, max_size=2) as pool:
        executor = SafeExecutor(pool, max_rows=200, statement_timeout_ms=10000)
        for key, expected in [
            ("revenue", 0),
            ("order_count", 0),
            ("aov", None),
            ("cancellation_rate", None),
        ]:
            sql = alert_sql(load_catalog().metric(key), period)
            rows = executor.run(validate_sql(sql, max_rows=200), StoreScope.of([1, 2])).rows
            assert len(rows) == 2 and all(value == expected for _, value in rows)
