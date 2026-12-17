"""When a schedule runs: every day, or one weekday a week, on the hour, in IST."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pizzapulse.semantic.dates import DEFAULT_TZ

FREQUENCIES = ("daily", "weekly")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def next_run(
    frequency: str, hour: int, weekday: int | None, after: datetime, tz: ZoneInfo = DEFAULT_TZ
) -> datetime:
    """The first run time strictly after ``after`` (timezone-aware), as an aware datetime."""
    if after.tzinfo is None:
        raise ValueError("after must be timezone-aware")
    if frequency not in FREQUENCIES or not 0 <= hour <= 23:
        raise ValueError(f"bad schedule: {frequency!r} at hour {hour!r}")
    local = after.astimezone(tz)
    candidate = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if frequency == "daily":
        return candidate if candidate > local else candidate + timedelta(days=1)
    if weekday is None or not 0 <= weekday <= 6:
        raise ValueError("a weekly schedule needs a weekday from 0 (Monday) to 6 (Sunday)")
    candidate += timedelta(days=(weekday - candidate.weekday()) % 7)
    return candidate if candidate > local else candidate + timedelta(days=7)


def describe(frequency: str, hour: int, weekday: int | None) -> str:
    """E.g. "Every day at 09:00 IST" or "Every Monday at 18:00 IST"."""
    when = "day" if frequency == "daily" or weekday is None else WEEKDAYS[weekday]
    return f"Every {when} at {hour:02d}:00 IST"
