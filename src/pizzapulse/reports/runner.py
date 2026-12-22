"""Runs due schedules: reports through the agent, alerts through fixed metric SQL.

Each run re-reads the owner's account and store scope (like every web request), so a manager
who was deactivated or moved to other stores gets exactly what they could ask for right now.
Results go to the owner's inbox as text: the answer, never the result rows.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Protocol

from pizzapulse.agent import AgentResponse, Turn
from pizzapulse.db import QueryResult, StoreScope, ValidatedQuery, validate_sql
from pizzapulse.reports.alerts import alert_message, alert_metrics, alert_sql, evaluate
from pizzapulse.reports.store import MAX_CONSECUTIVE_FAILURES, Schedule, ScheduleStore
from pizzapulse.reports.timing import next_run
from pizzapulse.semantic.catalog import Catalog
from pizzapulse.semantic.dates import resolve_date_phrase

logger = logging.getLogger(__name__)

BATCH = 20
ALERT_MAX_ROWS = 200
MAX_BODY = 4000


class _Asker(Protocol):
    def ask(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> AgentResponse: ...


class _Querier(Protocol):
    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult: ...


class _Account(Protocol):
    @property
    def can_sign_in(self) -> bool: ...

    @property
    def is_admin(self) -> bool: ...


class _Accounts(Protocol):
    def get_manager(self, manager_id: int) -> _Account | None: ...

    def store_ids(self, manager_id: int) -> list[int]: ...


class ScheduleRunner:
    """Claims due schedules and runs them, one at a time."""

    def __init__(
        self,
        store: ScheduleStore,
        accounts: _Accounts,
        agent: _Asker,
        executor: _Querier,
        catalog: Catalog,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        batch: int = BATCH,
    ) -> None:
        self._store = store
        self._accounts = accounts
        self._agent = agent
        self._executor = executor
        self._metrics = {m.key: m for m in alert_metrics(catalog)}
        self._clock = clock
        self._batch = batch

    def run_due(self) -> int:
        """Run every schedule that is due now; returns how many ran."""
        ran = 0
        # Claim one at a time so earlier LLM calls cannot consume another run's lease.
        while ran < self._batch:
            claimed = self._store.claim_due(self._clock(), 1)
            if not claimed:
                break
            schedule = claimed[0]
            run_now = self._clock()
            status = self.run_one(schedule, run_now)
            finished_at = self._clock()
            successful = (
                status == "sent"
                or status.startswith("alert sent (")
                or status.startswith("checked:")
            )
            failures = 0 if successful else schedule.consecutive_failures + 1
            pause = not successful and failures >= MAX_CONSECUTIVE_FAILURES
            stored_status = (
                f"paused after {MAX_CONSECUTIVE_FAILURES} consecutive failures: {status}"
                if pause
                else status
            )
            next_scheduled_at = next_run(
                schedule.frequency, schedule.hour, schedule.weekday, finished_at
            )
            assert schedule.claimed_at is not None
            finished = self._store.finish_run(
                schedule.schedule_id,
                stored_status,
                finished_at,
                next_scheduled_at,
                failures,
                pause,
                schedule.claimed_at,
            )
            if not finished:
                logger.warning("schedule %s lease lost before completion", schedule.schedule_id)
            elif pause:
                self._store.notify(
                    schedule.manager_id,
                    schedule.schedule_id,
                    "problem",
                    f"{schedule.title}: schedule paused",
                    f"This schedule failed {MAX_CONSECUTIVE_FAILURES} runs in a row "
                    "and was paused. "
                    "Fix the problem, then resume it on the Schedules page.",
                )
            logger.info(
                "schedule %s (%s) for manager_id=%s: %s",
                schedule.schedule_id,
                schedule.kind,
                schedule.manager_id,
                status,
            )
            ran += 1
        return ran

    def run_one(self, schedule: Schedule, now: datetime) -> str:
        """Run one schedule and notify its owner; returns the status to record."""
        try:
            manager = self._accounts.get_manager(schedule.manager_id)
            if manager is None or not manager.can_sign_in:
                return "skipped: the account can't sign in"
            if manager.is_admin:
                return "skipped: admin accounts see no store data"
            store_ids = self._accounts.store_ids(schedule.manager_id)
            if not store_ids:
                return "skipped: no stores assigned"
            scope = StoreScope.of(store_ids)
            if schedule.kind == "report":
                return self._report(schedule, scope)
            return self._alert(schedule, scope, now)
        except Exception:  # noqa: BLE001 - one bad schedule must not stop the others
            logger.exception("schedule %s failed", schedule.schedule_id)
            self._problem(schedule, "It couldn't run this time. It will try again next time.")
            return "failed: error while running"

    # -------------------------------------------------------------------------- report
    def _report(self, schedule: Schedule, scope: StoreScope) -> str:
        assert schedule.question is not None
        rid = uuid.uuid4().hex
        response = self._agent.ask(schedule.question, scope, [], rid)
        if response.status != "answered":
            self._problem(
                schedule,
                f"PizzaPulse couldn't answer “{schedule.question}”: {response.answer}\n"
                "Try rewording the question on the Schedules page.",
            )
            return f"not answered ({response.status})"
        body = response.answer
        if response.assumptions:
            body += "\n\nAssumptions: " + "; ".join(response.assumptions)
        if response.truncated:
            body += "\n(The full result had more rows; ask in chat to see them.)"
        self._store.notify(
            schedule.manager_id,
            schedule.schedule_id,
            "report",
            schedule.title,
            body[:MAX_BODY],
            response.sql,
            run_at=schedule.next_run_at,
        )
        return "sent"

    # --------------------------------------------------------------------------- alert
    def _alert(self, schedule: Schedule, scope: StoreScope, now: datetime) -> str:
        metric = self._metrics.get(schedule.metric_key or "")
        if metric is None or schedule.period is None or schedule.threshold is None:
            self._problem(schedule, "The metric this alert watches no longer exists.")
            return "failed: unknown metric"
        assert schedule.comparator is not None
        period = resolve_date_phrase(schedule.period, now)
        query = validate_sql(alert_sql(metric, period), max_rows=ALERT_MAX_ROWS)
        result = self._executor.run(query, scope)
        hits = evaluate(result.rows, schedule.comparator, schedule.threshold)
        if not hits:
            return "checked: no store crossed the limit"
        title, body = alert_message(metric, period, schedule.comparator, schedule.threshold, hits)
        self._store.notify(
            schedule.manager_id,
            schedule.schedule_id,
            "alert",
            title,
            body,
            query.sql,
            run_at=schedule.next_run_at,
        )
        return f"alert sent ({len(hits)} store{'s' if len(hits) != 1 else ''})"

    def _problem(self, schedule: Schedule, body: str) -> None:
        self._store.notify(
            schedule.manager_id,
            schedule.schedule_id,
            "problem",
            f"{schedule.title}: needs attention",
            body[:MAX_BODY],
        )
