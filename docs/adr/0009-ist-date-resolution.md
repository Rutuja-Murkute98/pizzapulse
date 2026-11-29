# ADR-0009 — Date phrases resolved in Python, in IST

**Status:** Accepted (2026-11-15). "Last week" = previous Monday–Sunday.

## Context
"Today", "last week" and "this month" are the most common source of wrong answers in
Text-to-SQL. LLMs are unreliable at calendar arithmetic, and the business runs on IST.

## Decision
- `understand` extracts date phrases; a Python resolver (`zoneinfo("Asia/Kolkata")`) turns them
  into half-open ranges `[start, end)` using `now_ist`, frozen at request start.
- Proposed rules:
  - today, yesterday;
  - this week = Monday 00:00 → now;
  - **last week = the previous Monday–Sunday**;
  - this month = the 1st → now; last month = the previous calendar month;
  - last N days = the N complete days ending yesterday (today excluded) *(Phase 5 decision;
    full rule list in `src/pizzapulse/semantic/dates.py`)*;
  - named months/dates ("in October", "on Diwali").
- Timestamps are stored as `timestamptz`; SQL compares on
  `(ordered_at AT TIME ZONE 'Asia/Kolkata')` or on precomputed IST bounds.
- The resolved range is shown to the user as an assumption ("Last week = Mon 9 – Sun 15 Nov").
- Phrases the resolver can't handle → `clarify`.

## Consequences
- Deterministic, unit-testable date logic; the LLM only sees concrete dates.
- New phrases need code + tests, not prompt tweaks.

## Alternatives considered
- Give the LLM today's date and let it compute ranges: inconsistent results, hard to test.
