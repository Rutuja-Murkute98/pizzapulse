"""Build the per-question user messages for each LLM step.

Everything a user (or an earlier model output) wrote is escaped so it cannot close the tag it
sits in, and is clearly marked as data. Nothing here goes into the cached system prompt.
"""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from pizzapulse.agent.state import Turn
from pizzapulse.semantic import DateRange, VisibleStore, find_date_phrases, load_catalog
from pizzapulse.semantic.retrieval import detect_metrics

MAX_HISTORY_TURNS = 3


def escape(text: str) -> str:
    """Neutralise angle brackets so user text cannot open or close prompt tags."""
    return html.escape(text or "", quote=False)


def jsonable(value: Any) -> Any:
    """Make a database value JSON-friendly for the prompt."""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value == value.to_integral() else str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return f"{value.total_seconds() / 60:.1f} minutes"
    return value


def today_line(now: datetime, today: date) -> str:
    """e.g. 'Today is Sun 15 Nov 2026, 16:05 IST.'"""
    return f"Today is {today:%a} {today.day} {today:%b %Y}, {now:%H:%M} IST."


def render_history(history: Sequence[Turn]) -> str:
    """Share only catalog topics and recognized periods from earlier turns.

    Free text, SQL and answers can contain names or other personal data that pattern
    redaction cannot reliably identify. Never put those fields in a model prompt.
    """
    turns = list(history)[-MAX_HISTORY_TURNS:]
    if not turns:
        return ""
    catalog = load_catalog()
    periods = {
        "today",
        "yesterday",
        "this week",
        "last week",
        "previous week",
        "this month",
        "last month",
        "previous month",
        "this year",
        "last year",
        "last weekend",
        "last 7 days",
        "last 30 days",
    }
    lines = []
    for i, t in enumerate(turns, start=1):
        metrics = detect_metrics(t.question, catalog)
        dates = [p.lower() for p in find_date_phrases(t.question) if p.lower() in periods]
        topic = ", ".join(metrics) or "unknown"
        period = ", ".join(dict.fromkeys(dates)) or "unspecified"
        lines.append(f"{i}. Topics: {topic}. Periods: {period}.")
    return "<history>\n" + "\n".join(lines) + "\n</history>"


def understand_message(
    question: str, history: Sequence[Turn], today: str, stores: Sequence[VisibleStore]
) -> str:
    """User message for the understand step."""
    parts = [
        f"<context>\n{today}\nThe manager's stores: "
        f"{', '.join(s.store_name for s in stores)}.\n</context>",
        render_history(history),
        f"<question>\n{escape(question)}\n</question>",
    ]
    return "\n\n".join(p for p in parts if p)


def _range_line(name: str, r: DateRange) -> str:
    partial = " (today so far)" if r.partial else ""
    return f"- {name} = [{r.start.isoformat()}, {r.end.isoformat()}): {r.label}{partial}"


def generation_context(
    today: str,
    stores: Sequence[VisibleStore],
    store_filter: Sequence[VisibleStore],
    date_ranges: Sequence[DateRange],
    default_range: DateRange | None,
    summary_through: date | None = None,
) -> str:
    """The <context> block shared by the generate and repair steps."""
    lines = [today, "The manager's stores (the database already limits queries to these):"]
    lines += [f"- {s.store_name} = store_id {s.store_id}" for s in stores]
    if store_filter and len(store_filter) < len(stores):
        lines.append("Store filter (the question is about only these stores):")
        lines += [f"- {s.store_name}: store_id {s.store_id}" for s in store_filter]
    else:
        lines.append("Store filter: none (all of the manager's stores).")
    if date_ranges:
        lines.append("Resolved dates (use exactly these):")
        lines += [_range_line(f'"{escape(r.phrase)}"', r) for r in date_ranges]
    elif default_range is None:
        lines.append("Use the entire named campaign lifetime. No rolling date filter.")
    else:
        lines.append("No dates were given. If the question needs a period, use the default:")
        lines.append(_range_line("default period (last 30 complete days)", default_range))
    lines.append(summary_line(summary_through))
    return "<context>\n" + "\n".join(lines) + "\n</context>"


SUMMARY_TABLES = "daily_store_sales, hourly_store_orders, daily_item_sales"


def summary_line(summary_through: date | None) -> str:
    """Which date ranges the summary tables can answer (exclusive end, like the ranges)."""
    if summary_through is None:
        return f"Summary tables ({SUMMARY_TABLES}): not available - use orders / order_items."
    end = summary_through + timedelta(days=1)
    return (
        f"Summary tables ({SUMMARY_TABLES}) cover dates before {end.isoformat()}. Prefer them "
        f"when the date range ends on or before {end.isoformat()} (exclusive end); otherwise "
        "use orders / order_items."
    )


def generate_message(
    context_block: str, examples_text: str, history: Sequence[Turn], question: str
) -> str:
    """User message for the generate step."""
    parts = [
        context_block,
        f"<examples>\n{examples_text}\n</examples>" if examples_text else "",
        render_history(history),
        f"<question>\n{escape(question)}\n</question>",
    ]
    return "\n\n".join(p for p in parts if p)


def repair_message(context_block: str, question: str, failed_sql: str, error: str) -> str:
    """User message for the repair step."""
    return "\n\n".join(
        [
            context_block,
            f"<question>\n{escape(question)}\n</question>",
            f"<failed_sql>\n{escape(failed_sql)}\n</failed_sql>",
            f"<error>\n{escape(error)}\n</error>",
        ]
    )


def explain_message(
    question: str,
    assumptions: Sequence[str],
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    total_rows: int,
    truncated: bool,
) -> str:
    """User message for the explain step (rows are already PII-masked and capped)."""
    result = {
        "columns": list(columns),
        "rows": [[jsonable(v) for v in row] for row in rows],
        "rows_returned": total_rows,
        "rows_shown_here": len(rows),
        "result_was_cut_short": truncated or len(rows) < total_rows,
    }
    assumption_text = "\n".join(f"- {escape(a)}" for a in assumptions) or "- none"
    return "\n\n".join(
        [
            f"<question>\n{escape(question)}\n</question>",
            f"<assumptions>\n{assumption_text}\n</assumptions>",
            f"<result>\n{escape(json.dumps(result, ensure_ascii=False))}\n</result>",
        ]
    )
