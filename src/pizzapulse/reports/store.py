"""Schedules (``app.schedules``) and the in-app inbox (``app.notifications``).

Every manager-facing method takes the manager's id and only touches that manager's rows.
The scheduler claims due schedules with ``FOR UPDATE SKIP LOCKED`` and a short lease. The due
time advances only after a run finishes, so a stopped worker's claim can be retried.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from psycopg_pool import ConnectionPool

MAX_SCHEDULES = 10  # per manager (reports cost an LLM call per run)
MAX_CONSECUTIVE_FAILURES = 5
INBOX_LIMIT = 30
KEEP_DAYS = 90
CLAIM_LEASE = timedelta(minutes=45)

_SCHEDULE_COLUMNS = (
    "schedule_id, manager_id, kind, title, question, metric_key, period, comparator, "
    "threshold, frequency, weekday, hour, paused, next_run_at, claimed_at, "
    "consecutive_failures, last_run_at, last_status, created_at"
)
_NOTIFICATION_COLUMNS = "notification_id, schedule_id, kind, title, body, sql, created_at, read_at"


@dataclass(frozen=True)
class NewSchedule:
    """What a manager fills in (already validated by the web form)."""

    kind: str  # "report" | "alert"
    title: str
    frequency: str  # "daily" | "weekly"
    hour: int  # 0-23, IST
    weekday: int | None = None  # 0 = Monday; weekly only
    question: str | None = None  # report
    metric_key: str | None = None  # alert
    period: str | None = None  # alert: "yesterday" | "last 7 days"
    comparator: str | None = None  # alert: "above" | "below"
    threshold: Decimal | None = None  # alert


@dataclass(frozen=True)
class Schedule(NewSchedule):
    """A stored schedule."""

    schedule_id: int = 0
    manager_id: int = 0
    paused: bool = False
    next_run_at: datetime | None = None
    claimed_at: datetime | None = None
    consecutive_failures: int = 0
    last_run_at: datetime | None = None
    last_status: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class Notification:
    """One inbox item."""

    notification_id: int
    schedule_id: int | None
    kind: str  # "report" | "alert" | "problem"
    title: str
    body: str
    sql: str | None
    created_at: datetime
    read_at: datetime | None


class ScheduleStore(Protocol):
    """Schedules and notifications (faked in tests)."""

    def list_schedules(self, manager_id: int) -> list[Schedule]:
        """The manager's schedules, oldest first."""
        ...

    def create_schedule(
        self, manager_id: int, new: NewSchedule, next_run_at: datetime
    ) -> Schedule | None:
        """Store a schedule; None if the manager already has ``MAX_SCHEDULES``."""
        ...

    def delete_schedule(self, manager_id: int, schedule_id: int) -> bool:
        """Delete one of the manager's schedules."""
        ...

    def set_paused(
        self, manager_id: int, schedule_id: int, paused: bool, next_run_at: datetime | None
    ) -> bool:
        """Pause, or resume (with a fresh ``next_run_at``), one of the manager's schedules."""
        ...

    def run_soon(self, manager_id: int, schedule_id: int, when: datetime) -> bool:
        """Make an active schedule due at ``when`` (the scheduler picks it up next poll)."""
        ...

    def claim_due(self, now: datetime, limit: int) -> list[Schedule]:
        """Claim due schedules; stale claims can be retried after ``CLAIM_LEASE``."""
        ...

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
        """Finish only the matching lease. Return False if another worker has reclaimed it."""
        ...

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
        """Add an inbox item."""
        ...

    def inbox(self, manager_id: int, limit: int = INBOX_LIMIT) -> list[Notification]:
        """Newest inbox items first."""
        ...

    def unread_count(self, manager_id: int) -> int:
        """Unread inbox items."""
        ...

    def mark_read(self, manager_id: int, notification_id: int) -> bool:
        """Mark one item read."""
        ...

    def mark_all_read(self, manager_id: int) -> int:
        """Mark every item read; returns how many changed."""
        ...

    def prune(self, keep_days: int = KEEP_DAYS) -> int:
        """Delete inbox items older than ``keep_days``."""
        ...


def _schedule(row: tuple[Any, ...]) -> Schedule:
    (sid, mid, kind, title, question, metric, period, comp, threshold, freq, weekday, hour,
     paused, next_run, claimed, failures, last_run, last_status, created) = row  # fmt: skip
    return Schedule(
        kind=kind,
        title=title,
        frequency=freq,
        hour=hour,
        weekday=weekday,
        question=question,
        metric_key=metric,
        period=period,
        comparator=comp,
        threshold=threshold,
        schedule_id=sid,
        manager_id=mid,
        paused=paused,
        next_run_at=next_run,
        claimed_at=claimed,
        consecutive_failures=failures,
        last_run_at=last_run,
        last_status=last_status,
        created_at=created,
    )


def _notification(row: tuple[Any, ...]) -> Notification:
    return Notification(*row)


class PgScheduleStore:
    """``ScheduleStore`` on the app role's pool (autocommit connections)."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def list_schedules(self, manager_id: int) -> list[Schedule]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT {_SCHEDULE_COLUMNS} FROM app.schedules WHERE manager_id = %s "
                "ORDER BY schedule_id",
                (manager_id,),
            ).fetchall()
        return [_schedule(r) for r in rows]

    def create_schedule(
        self, manager_id: int, new: NewSchedule, next_run_at: datetime
    ) -> Schedule | None:
        with self._pool.connection() as conn, conn.transaction():
            # Serialise concurrent creates for one manager so the cap holds.
            conn.execute(
                "SELECT 1 FROM app.managers WHERE manager_id = %s FOR UPDATE", (manager_id,)
            )
            (count,) = conn.execute(  # type: ignore[misc]
                "SELECT count(*) FROM app.schedules WHERE manager_id = %s", (manager_id,)
            ).fetchone()
            if count >= MAX_SCHEDULES:
                return None
            row = conn.execute(
                "INSERT INTO app.schedules (manager_id, kind, title, question, metric_key, "
                "period, comparator, threshold, frequency, weekday, hour, next_run_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                f"RETURNING {_SCHEDULE_COLUMNS}",
                (
                    manager_id,
                    new.kind,
                    new.title,
                    new.question,
                    new.metric_key,
                    new.period,
                    new.comparator,
                    new.threshold,
                    new.frequency,
                    new.weekday,
                    new.hour,
                    next_run_at,
                ),
            ).fetchone()
        assert row is not None
        return _schedule(row)

    def delete_schedule(self, manager_id: int, schedule_id: int) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "DELETE FROM app.schedules WHERE schedule_id = %s AND manager_id = %s",
                (schedule_id, manager_id),
            )
            return cur.rowcount == 1

    def set_paused(
        self, manager_id: int, schedule_id: int, paused: bool, next_run_at: datetime | None
    ) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "UPDATE app.schedules SET paused = %s, "
                "next_run_at = COALESCE(%s, next_run_at), "
                "consecutive_failures = CASE WHEN NOT %s THEN 0 ELSE consecutive_failures END "
                "WHERE schedule_id = %s AND manager_id = %s",
                (paused, next_run_at, paused, schedule_id, manager_id),
            )
            return cur.rowcount == 1

    def run_soon(self, manager_id: int, schedule_id: int, when: datetime) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "UPDATE app.schedules SET next_run_at = %s "
                "WHERE schedule_id = %s AND manager_id = %s AND NOT paused",
                (when, schedule_id, manager_id),
            )
            return cur.rowcount == 1

    def claim_due(self, now: datetime, limit: int) -> list[Schedule]:
        with self._pool.connection() as conn, conn.transaction():
            rows = conn.execute(
                f"SELECT {_SCHEDULE_COLUMNS} FROM app.schedules "
                "WHERE NOT paused AND next_run_at <= %s "
                "AND (claimed_at IS NULL OR claimed_at <= %s) "
                "ORDER BY next_run_at LIMIT %s FOR UPDATE SKIP LOCKED",
                (now, now - CLAIM_LEASE, limit),
            ).fetchall()
            claimed = [replace(_schedule(r), claimed_at=now) for r in rows]
            for s in claimed:
                conn.execute(
                    "UPDATE app.schedules SET claimed_at = %s WHERE schedule_id = %s",
                    (now, s.schedule_id),
                )
        return claimed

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
        with self._pool.connection() as conn:
            cur = conn.execute(
                "UPDATE app.schedules SET last_run_at = %s, last_status = %s, "
                "next_run_at = %s, claimed_at = NULL, consecutive_failures = %s, "
                "paused = paused OR %s "
                "WHERE schedule_id = %s AND claimed_at = %s",
                (
                    when,
                    status[:200],
                    next_run_at,
                    consecutive_failures,
                    pause,
                    schedule_id,
                    claimed_at,
                ),
            )
            return cur.rowcount == 1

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
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO app.notifications "
                "(manager_id, schedule_id, kind, title, body, sql, run_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (schedule_id, run_at, kind) WHERE run_at IS NOT NULL DO NOTHING",
                (manager_id, schedule_id, kind, title[:120], body[:4000], sql, run_at),
            )

    def inbox(self, manager_id: int, limit: int = INBOX_LIMIT) -> list[Notification]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT {_NOTIFICATION_COLUMNS} FROM app.notifications WHERE manager_id = %s "
                "ORDER BY created_at DESC, notification_id DESC LIMIT %s",
                (manager_id, limit),
            ).fetchall()
        return [_notification(r) for r in rows]

    def unread_count(self, manager_id: int) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT count(*) FROM app.notifications WHERE manager_id = %s AND read_at IS NULL",
                (manager_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def mark_read(self, manager_id: int, notification_id: int) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "UPDATE app.notifications SET read_at = now() "
                "WHERE notification_id = %s AND manager_id = %s AND read_at IS NULL",
                (notification_id, manager_id),
            )
            return cur.rowcount == 1

    def mark_all_read(self, manager_id: int) -> int:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "UPDATE app.notifications SET read_at = now() "
                "WHERE manager_id = %s AND read_at IS NULL",
                (manager_id,),
            )
            return cur.rowcount

    def prune(self, keep_days: int = KEEP_DAYS) -> int:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "DELETE FROM app.notifications "
                "WHERE created_at < now() - make_interval(days => %s)",
                (keep_days,),
            )
            return cur.rowcount
