"""Tests for pizzapulse.semantic.dates (IST date-phrase resolution)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from pizzapulse.semantic.dates import (
    DatePhraseError,
    find_date_phrases,
    resolve_date_phrase,
)

IST = ZoneInfo("Asia/Kolkata")
SUNDAY = datetime(2026, 11, 15, 16, 0, tzinfo=IST)  # Sunday 15 Nov 2026
MONDAY_JAN = datetime(2026, 1, 5, 9, 30, tzinfo=IST)  # Monday 5 Jan 2026 (year boundary)
SPECIAL = {
    "Diwali": [date(2025, 10, 20), date(2026, 11, 8)],
    "New Year's Eve": [date(2025, 12, 31)],
    "IPL Final": [date(2026, 5, 31)],
}


def d(s: str) -> date:
    return date.fromisoformat(s)


@pytest.mark.parametrize(
    ("phrase", "start", "end", "partial"),
    [
        ("today", "2026-11-15", "2026-11-16", True),
        ("so far today", "2026-11-15", "2026-11-16", True),
        ("yesterday", "2026-11-14", "2026-11-15", False),
        ("day before yesterday", "2026-11-13", "2026-11-14", False),
        ("3 days ago", "2026-11-12", "2026-11-13", False),
        ("this week", "2026-11-09", "2026-11-16", True),
        ("week to date", "2026-11-09", "2026-11-16", True),
        ("last week", "2026-11-02", "2026-11-09", False),
        ("Last Week's", "2026-11-02", "2026-11-09", False),
        ("previous week", "2026-11-02", "2026-11-09", False),
        ("this month", "2026-11-01", "2026-11-16", True),
        ("MTD", "2026-11-01", "2026-11-16", True),
        ("last month", "2026-10-01", "2026-11-01", False),
        ("this year", "2026-01-01", "2026-11-16", True),
        ("last year", "2025-01-01", "2026-01-01", False),
        ("last 7 days", "2026-11-08", "2026-11-15", False),
        ("the past 30 days", "2026-10-16", "2026-11-15", False),
        ("last seven days", "2026-11-08", "2026-11-15", False),
        ("past week", "2026-11-08", "2026-11-15", False),
        ("past month", "2026-10-16", "2026-11-15", False),
        ("last 2 weeks", "2026-10-26", "2026-11-09", False),
        ("last three months", "2026-08-01", "2026-11-01", False),
        ("this weekend", "2026-11-14", "2026-11-16", True),
        ("last weekend", "2026-11-07", "2026-11-09", False),
        ("on Friday", "2026-11-13", "2026-11-14", False),
        ("last sunday", "2026-11-08", "2026-11-09", False),
        ("this monday", "2026-11-09", "2026-11-10", False),
        ("in October", "2026-10-01", "2026-11-01", False),
        ("november", "2026-11-01", "2026-11-16", True),
        ("december", "2025-12-01", "2026-01-01", False),
        ("Oct 2025", "2025-10-01", "2025-11-01", False),
        ("5th Nov", "2026-11-05", "2026-11-06", False),
        ("Nov 5", "2026-11-05", "2026-11-06", False),
        ("25 december", "2025-12-25", "2025-12-26", False),
        ("2026-11-05", "2026-11-05", "2026-11-06", False),
        ("05/11/2026", "2026-11-05", "2026-11-06", False),  # DD/MM/YYYY
        ("5.11.26", "2026-11-05", "2026-11-06", False),
        ("since 1 nov", "2026-11-01", "2026-11-16", True),
        ("since October", "2026-10-01", "2026-11-16", True),
        ("between 1 nov and 7 nov", "2026-11-01", "2026-11-08", False),
        ("from oct to nov", "2026-10-01", "2026-11-16", True),
        ("Diwali", "2026-11-08", "2026-11-09", False),
        ("on diwali", "2026-11-08", "2026-11-09", False),
        ("new year's eve", "2025-12-31", "2026-01-01", False),
        ("NYE", "2025-12-31", "2026-01-01", False),
        ("the IPL final", "2026-05-31", "2026-06-01", False),
        ("all time", "2000-01-01", "2026-11-16", True),
    ],
)
def test_phrases_on_sunday(phrase: str, start: str, end: str, partial: bool) -> None:
    r = resolve_date_phrase(phrase, SUNDAY, special_days=SPECIAL)
    assert (r.start, r.end, r.partial) == (d(start), d(end), partial)


@pytest.mark.parametrize(
    ("phrase", "start", "end"),
    [
        ("last week", "2025-12-29", "2026-01-05"),
        ("this week", "2026-01-05", "2026-01-06"),
        ("last month", "2025-12-01", "2026-01-01"),
        ("this year", "2026-01-01", "2026-01-06"),
        ("last 3 months", "2025-10-01", "2026-01-01"),
        ("december", "2025-12-01", "2026-01-01"),
        ("on monday", "2025-12-29", "2025-12-30"),
        ("last 7 days", "2025-12-29", "2026-01-05"),
    ],
)
def test_year_boundary(phrase: str, start: str, end: str) -> None:
    r = resolve_date_phrase(phrase, MONDAY_JAN)
    assert (r.start, r.end) == (d(start), d(end))


def test_now_is_converted_to_ist() -> None:
    utc_evening = datetime(2026, 11, 14, 20, 0, tzinfo=UTC)  # 01:30 on 15 Nov in IST
    assert resolve_date_phrase("today", utc_evening).start == d("2026-11-15")


def test_naive_now_rejected() -> None:
    with pytest.raises(ValueError):
        resolve_date_phrase("today", datetime(2026, 11, 15, 12, 0))


@pytest.mark.parametrize(
    ("phrase", "reason"),
    [
        ("tomorrow", "unrecognised"),
        ("next week", "unrecognised"),
        ("sometime soon", "unrecognised"),
        ("", "empty"),
        ("2026-12-01", "future"),
        ("31/02/2026", "not a valid calendar date"),
        ("between 7 nov and 1 nov", "start date is after"),
        ("last 0 days", "at least 1"),
        ("christmas", "unrecognised"),  # not in the special-day list given
    ],
)
def test_errors(phrase: str, reason: str) -> None:
    with pytest.raises(DatePhraseError) as info:
        resolve_date_phrase(phrase, SUNDAY, special_days=SPECIAL)
    assert reason in info.value.reason


def test_this_weekend_midweek_is_in_the_future() -> None:
    wednesday = datetime(2026, 11, 11, 12, 0, tzinfo=IST)
    with pytest.raises(DatePhraseError, match="future"):
        resolve_date_phrase("this weekend", wednesday)


def test_special_day_not_yet_happened() -> None:
    with pytest.raises(DatePhraseError, match="not happened"):
        resolve_date_phrase(
            "diwali",
            datetime(2025, 10, 1, tzinfo=IST),
            special_days={"Diwali": [date(2025, 10, 20)]},
        )


def test_labels_and_sql() -> None:
    r = resolve_date_phrase("last week", SUNDAY)
    assert r.label == "Mon 2 Nov to Sun 8 Nov 2026"
    assert r.assumption() == "'last week' = Mon 2 Nov to Sun 8 Nov 2026"
    assert r.days == 7 and r.last_day == d("2026-11-08")
    assert r.sql_condition("o.order_date_ist") == (
        "o.order_date_ist >= DATE '2026-11-02' AND o.order_date_ist < DATE '2026-11-09'"
    )
    today = resolve_date_phrase("today", SUNDAY)
    assert today.assumption().endswith("(today so far)")
    with pytest.raises(ValueError):
        r.sql_condition("x; DROP TABLE orders")


def test_cross_year_label() -> None:
    assert resolve_date_phrase("last 3 months", MONDAY_JAN).label == (
        "Wed 1 Oct to Wed 31 Dec 2025"
    )
    assert resolve_date_phrase("since december", MONDAY_JAN).label == (
        "Mon 1 Dec 2025 to Mon 5 Jan 2026"
    )


@pytest.mark.parametrize(
    ("question", "phrases"),
    [
        ("How many pizzas were ordered in Banjara Hills last week?", ["last week"]),
        ("Revenue for the last 14 days vs this month", ["last 14 days", "this month"]),
        ("sales yesterday and today", ["yesterday", "today"]),
        ("orders on 5th nov", ["5th nov"]),
        ("What happened in October 2025?", ["october 2025"]),
        ("May I see the top pizzas?", []),
        ("orders since monday", ["since monday"]),
    ],
)
def test_find_date_phrases(question: str, phrases: list[str]) -> None:
    assert find_date_phrases(question) == phrases


def test_every_found_phrase_resolves() -> None:
    q = "Compare last week, the last 30 days, this month, yesterday and 5th Nov"
    for phrase in find_date_phrases(q):
        resolve_date_phrase(phrase, SUNDAY)
