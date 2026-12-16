"""Scheduled reports and alerts, delivered to the in-app inbox (Tier 3 phase 3, ADR-0014).

* A **report** re-asks a saved question on a schedule through the normal agent path.
* An **alert** checks one metric from ``metrics.yaml`` against a threshold, per store, with
  fixed SQL (no LLM), and notifies only when a store crosses it.
* ``python -m pizzapulse.scheduler`` runs whatever is due; the web app only stores schedules
  and shows the inbox.
"""

from pizzapulse.reports.alerts import (
    COMPARATORS,
    PERIODS,
    AlertHit,
    alert_message,
    alert_metrics,
    alert_sql,
    evaluate,
    format_value,
)
from pizzapulse.reports.runner import ScheduleRunner
from pizzapulse.reports.store import (
    CLAIM_LEASE,
    MAX_CONSECUTIVE_FAILURES,
    MAX_SCHEDULES,
    NewSchedule,
    Notification,
    PgScheduleStore,
    Schedule,
    ScheduleStore,
)
from pizzapulse.reports.timing import FREQUENCIES, WEEKDAYS, describe, next_run

__all__ = [
    "CLAIM_LEASE",
    "COMPARATORS",
    "FREQUENCIES",
    "MAX_SCHEDULES",
    "MAX_CONSECUTIVE_FAILURES",
    "PERIODS",
    "WEEKDAYS",
    "AlertHit",
    "NewSchedule",
    "Notification",
    "PgScheduleStore",
    "Schedule",
    "ScheduleRunner",
    "ScheduleStore",
    "alert_message",
    "alert_metrics",
    "alert_sql",
    "describe",
    "evaluate",
    "format_value",
    "next_run",
]
