"""Resolve date phrases to concrete IST date ranges in code, not in the LLM (ADR-0009).

Every range is half-open, ``[start, end)``, in IST business dates, and never extends past today.
Definitions (shown to the manager as assumptions):

* today / yesterday / day before yesterday / N days ago
* this week = Monday to today; **last week = the previous Monday-Sunday**
* this month / this year = 1st to today; last month / last year = the previous calendar period
* last (or past) N days = the N complete days ending yesterday (today is excluded)
* last N weeks / months = the previous N complete Monday-Sunday weeks / calendar months
* past week / past month / past year = the last 7 / 30 / 365 complete days
* this weekend / last weekend = Saturday-Sunday of this / last week
* a weekday ("on Friday", "last Friday") = the most recent one before today
* a month ("in October", "Oct 2025"), a date ("5 Nov", "2026-11-05", "05/11/2026" = DD/MM/YYYY)
* since X, between X and Y, from X to Y (inclusive of Y)
* a special day by name ("Diwali", "New Year's Eve"), most recent occurrence
* all time / ever / overall

Anything else raises ``DatePhraseError`` so the agent can ask a clarifying question.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TZ = ZoneInfo("Asia/Kolkata")
ALL_TIME_START = date(2000, 1, 1)

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}
_NUMBER_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "couple of": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fourteen": 14,
    "fifteen": 15,
    "thirty": 30,
    "ninety": 90,
}
# Keys and values are in _normalise() form ("new year's eve" -> "new year eve").
_SPECIAL_ALIASES = {"nye": "new year eve", "xmas": "christmas", "new year": "new year day"}

_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAY_RE = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_NUM_RE = r"\d+|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))
_LAST = r"(?:last|past|previous|prior|the last|the past)"
_LEADING = re.compile(r"^(?:in|on|for|during|over|of|at|across|the|so far)\s+")
# "to date" is not stripped: "week/month/year to date" are phrases in their own right.
_TRAILING = re.compile(r"\s+(?:so far|till now|until now)$")


class DatePhraseError(ValueError):
    """The phrase couldn't be turned into a date range (unknown, invalid or in the future)."""

    def __init__(self, phrase: str, reason: str) -> None:
        super().__init__(f"{phrase!r}: {reason}")
        self.phrase = phrase
        self.reason = reason


@dataclass(frozen=True)
class DateRange:
    """A half-open IST date range ``[start, end)`` with a human-readable label."""

    start: date
    end: date
    phrase: str
    label: str
    partial: bool  # includes today, which is not over yet

    @property
    def last_day(self) -> date:
        """The last date included in the range."""
        return self.end - timedelta(days=1)

    @property
    def days(self) -> int:
        """Number of days in the range."""
        return (self.end - self.start).days

    def sql_condition(self, column: str = "order_date_ist") -> str:
        """SQL predicate for this range, e.g. ``order_date_ist >= DATE '…' AND … < DATE '…'``."""
        if not re.fullmatch(r"[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)?", column):
            raise ValueError(f"invalid column name: {column!r}")
        return (
            f"{column} >= DATE '{self.start.isoformat()}' "
            f"AND {column} < DATE '{self.end.isoformat()}'"
        )

    def assumption(self) -> str:
        """Sentence shown to the manager, e.g. "'last week' = Mon 9 Nov to Sun 15 Nov 2026"."""
        suffix = " (today so far)" if self.partial else ""
        return f"'{self.phrase}' = {self.label}{suffix}"


# ----------------------------------------------------------------------------- helpers
def _fmt_day(d: date, *, year: bool = True) -> str:
    return f"{d:%a} {d.day} {d:%b}" + (f" {d.year}" if year else "")


def _label(start: date, end: date) -> str:
    last = end - timedelta(days=1)
    if start == ALL_TIME_START:
        return f"all dates up to {_fmt_day(last)}"
    if start == last:
        return _fmt_day(start)
    return f"{_fmt_day(start, year=start.year != last.year)} to {_fmt_day(last)}"


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    return date(d.year + y, m + 1, 1)


def _number(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBER_WORDS[token]


def _normalise(phrase: str) -> str:
    text = phrase.lower().replace("’", "'")
    text = re.sub(r"'s\b", "", text).replace("'", "")
    text = re.sub(r"[^a-z0-9/\-. ]+", " ", text)
    text = " ".join(text.split())
    for _ in range(3):
        text = _LEADING.sub("", text)
    return _TRAILING.sub("", text).strip(" .")


def _safe_date(year: int, month: int, day: int, phrase: str) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise DatePhraseError(phrase, "not a valid calendar date") from exc


def _most_recent(month: int, day: int, today: date, phrase: str) -> date:
    candidate = _safe_date(today.year, month, day, phrase)
    return candidate if candidate <= today else _safe_date(today.year - 1, month, day, phrase)


# ------------------------------------------------------------------------- the resolver
class _Resolver:
    def __init__(self, phrase: str, today: date, special_days: Mapping[str, Sequence[date]]):
        self.phrase = phrase
        self.today = today
        self.tomorrow = today + timedelta(days=1)
        self.monday = today - timedelta(days=today.weekday())
        self.special = {_normalise(k): sorted(v) for k, v in special_days.items()}

    def single_point(self, text: str) -> tuple[date, date] | None:
        """A phrase that denotes one day or one month (used alone and inside since/between)."""
        t, today = text, self.today
        if t in ("today", "now"):
            return today, self.tomorrow
        if t == "yesterday":
            return today - timedelta(days=1), today
        if t == "day before yesterday":
            return today - timedelta(days=2), today - timedelta(days=1)
        if m := re.fullmatch(rf"({_NUM_RE}) days? ago", t):
            d = today - timedelta(days=_number(m.group(1)))
            return d, d + timedelta(days=1)
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t):
            d = _safe_date(int(m[1]), int(m[2]), int(m[3]), self.phrase)
            return d, d + timedelta(days=1)
        if m := re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})", t):  # DD/MM/YYYY
            year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
            d = _safe_date(year, int(m[2]), int(m[1]), self.phrase)
            return d, d + timedelta(days=1)
        if m := re.fullmatch(rf"(\d{{1,2}})(?:st|nd|rd|th)? ({_MONTH_RE})(?: (\d{{4}}))?", t):
            return self._day_month(int(m[1]), _MONTHS[m[2]], m[3])
        if m := re.fullmatch(rf"({_MONTH_RE}) (\d{{1,2}})(?:st|nd|rd|th)?(?: (\d{{4}}))?", t):
            return self._day_month(int(m[2]), _MONTHS[m[1]], m[3])
        if m := re.fullmatch(rf"({_MONTH_RE})(?: (\d{{4}}))?", t):
            month = _MONTHS[m[1]]
            year = int(m[2]) if m[2] else (today.year if month <= today.month else today.year - 1)
            start = date(year, month, 1)
            return start, _add_months(start, 1)
        if m := re.fullmatch(rf"(?:(last|this) )?({_WEEKDAY_RE})", t):
            target = _WEEKDAYS[m[2]]
            if m[1] == "this":
                d = self.monday + timedelta(days=target)
            else:
                back = (today.weekday() - target) % 7 or 7
                d = today - timedelta(days=back)
            return d, d + timedelta(days=1)
        return self.special_day(t)

    def _day_month(self, day: int, month: int, year: str | None) -> tuple[date, date]:
        d = (
            _safe_date(int(year), month, day, self.phrase)
            if year
            else _most_recent(month, day, self.today, self.phrase)
        )
        return d, d + timedelta(days=1)

    def special_day(self, text: str) -> tuple[date, date] | None:
        if not self.special or len(text) < 3:
            return None
        text = _SPECIAL_ALIASES.get(text, text)
        names = [
            k
            for k in self.special
            if k == text or (len(text) >= 4 and text in k) or (len(k) >= 4 and k in text)
        ]
        if not names:
            return None
        name = max(names, key=len)
        past = [d for d in self.special[name] if d <= self.today]
        if not past:
            raise DatePhraseError(self.phrase, f"{name} has not happened yet in the data")
        return past[-1], past[-1] + timedelta(days=1)

    def period(self, t: str) -> tuple[date, date] | None:
        """Relative periods: weeks, months, years, last N units, weekends, all time."""
        today, monday = self.today, self.monday
        if re.fullmatch(r"(?:this|current) week|week to date|wtd", t):
            return monday, self.tomorrow
        if re.fullmatch(r"(?:last|previous|prior) week", t):
            return monday - timedelta(days=7), monday
        if re.fullmatch(r"(?:this|current) month|month to date|mtd", t):
            return _month_start(today), self.tomorrow
        if re.fullmatch(r"(?:last|previous|prior) month", t):
            return _add_months(_month_start(today), -1), _month_start(today)
        if re.fullmatch(r"(?:this|current) year|year to date|ytd", t):
            return date(today.year, 1, 1), self.tomorrow
        if re.fullmatch(r"(?:last|previous|prior) year", t):
            return date(today.year - 1, 1, 1), date(today.year, 1, 1)
        if re.fullmatch(r"(?:this )?weekend", t):
            return monday + timedelta(days=5), monday + timedelta(days=7)
        if re.fullmatch(r"(?:last|previous|past) weekend", t):
            return monday - timedelta(days=2), monday
        if fixed := {"past week": 7, "past month": 30, "past year": 365}.get(t):
            return today - timedelta(days=fixed), today
        if m := re.fullmatch(rf"{_LAST} ({_NUM_RE}) (days?|weeks?|months?)", t):
            n = _number(m[1])
            if n < 1:
                raise DatePhraseError(self.phrase, "the number of periods must be at least 1")
            unit = m[2].rstrip("s")
            if unit == "day":
                return today - timedelta(days=n), today
            if unit == "week":
                return monday - timedelta(days=7 * n), monday
            return _add_months(_month_start(today), -n), _month_start(today)
        if re.fullmatch(
            r"all time|ever|overall|since the beginning|since beginning|"
            r"since opening|till date|to date|lifetime",
            t,
        ):
            return ALL_TIME_START, self.tomorrow
        return None

    def resolve(self) -> DateRange:
        t = _normalise(self.phrase)
        if not t:
            raise DatePhraseError(self.phrase, "empty date phrase")
        bounds = self.period(t) or self.single_point(t)
        if bounds is None and (m := re.fullmatch(r"since (.+)", t)):
            start_point = self.single_point(m[1])
            bounds = (start_point[0], self.tomorrow) if start_point else None
        if bounds is None and (
            m := re.fullmatch(r"(?:between|from) (.+?) (?:and|to|till|until|-) (.+)", t)
        ):
            first, second = self.single_point(m[1]), self.single_point(m[2])
            if first and second:
                bounds = (first[0], second[1])
                if bounds[0] >= bounds[1]:
                    raise DatePhraseError(self.phrase, "the start date is after the end date")
        if bounds is None:
            raise DatePhraseError(self.phrase, "unrecognised date phrase")
        start, end = bounds
        if start > self.today:
            raise DatePhraseError(self.phrase, "that period is in the future")
        end = min(end, self.tomorrow)
        return DateRange(
            start, end, self.phrase.strip(), _label(start, end), partial=end == self.tomorrow
        )


def today_in(now: datetime, tz: ZoneInfo = DEFAULT_TZ) -> date:
    """The business date of ``now`` (must be timezone-aware) in ``tz``."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(tz).date()


def resolve_date_phrase(
    phrase: str,
    now: datetime,
    *,
    special_days: Mapping[str, Sequence[date]] | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> DateRange:
    """Turn a date phrase into a ``DateRange`` relative to ``now`` (timezone-aware)."""
    return _Resolver(phrase, today_in(now, tz), special_days or {}).resolve()


# Phrases findable in free text (used to cross-check what the LLM extracted).
_FINDERS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"\b(?:between|from) .{3,40}? (?:and|to|till|until) .{3,25}?(?=$|[,.?!]| for| at| in)",
        r"\bsince \S+(?: \S+)?",
        rf"\b(?:last|past|previous|prior) (?:{_NUM_RE}) (?:days?|weeks?|months?)\b",
        r"\b(?:this|current|last|previous|past) (?:week|month|year|weekend)\b",
        r"\b(?:week|month|year) to date\b|\b(?:wtd|mtd|ytd)\b",
        r"\bday before yesterday\b|\byesterday\b|\btoday\b",
        rf"\b(?:{_NUM_RE}) days? ago\b",
        r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
        rf"\b\d{{1,2}}(?:st|nd|rd|th)? (?:{_MONTH_RE})(?: \d{{4}})?\b",
        rf"\b(?:{_MONTH_RE}) \d{{1,2}}(?:st|nd|rd|th)?(?: \d{{4}})?\b",
        rf"\b(?:last |this )?(?:{_WEEKDAY_RE})\b",
        # a bare "may" is usually the verb, so it only counts with a year
        r"\bmay \d{4}\b",
        rf"\b(?:{_MONTH_RE.replace('may|', '')})(?: \d{{4}})?\b",
        r"\ball time\b",
    )
)


def find_date_phrases(text: str) -> list[str]:
    """Find date phrases in a question, longest first, without overlaps."""
    lowered = text.lower().replace("’", "'")
    spans: list[tuple[int, int]] = []
    for pattern in _FINDERS:
        for m in pattern.finditer(lowered):
            if not any(m.start() < e and s < m.end() for s, e in spans):
                spans.append((m.start(), m.end()))
    return [lowered[s:e].strip() for s, e in sorted(spans)]
