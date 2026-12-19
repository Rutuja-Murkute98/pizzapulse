"""Turn an ``AgentResponse`` into the JSON returned by ``POST /api/chat``."""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from pizzapulse.agent import AgentResponse


def json_value(value: Any) -> Any:
    """A database value as a JSON-friendly value (numbers stay numbers for tables and charts)."""
    if isinstance(value, Decimal):
        number = float(value)
        return number if math.isfinite(number) else str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return round(value.total_seconds() / 60, 1)
    return value


def chat_response(
    response: AgentResponse, *, demo_mode: bool, turn_id: int | None = None
) -> dict[str, Any]:
    """JSON body for the chat API. ``turn_id`` is what feedback refers to."""
    chart = response.chart
    return {
        "request_id": response.request_id,
        "turn_id": turn_id,
        "question": response.standalone_question,
        "status": response.status,
        "answer": response.answer,
        "sql": response.sql,
        "assumptions": list(response.assumptions),
        "columns": list(response.columns),
        "rows": [[json_value(v) for v in row] for row in response.rows],
        "truncated": response.truncated,
        "chart": (
            {"type": chart.type, "x": chart.x, "y": list(chart.y)}
            if chart is not None and chart.type != "none"
            else None
        ),
        "follow_ups": list(response.follow_ups),
        "compare_question": compare_question(response),
        "demo_mode": demo_mode,
        "usage": {
            "llm_calls": sum(u.attempts for u in response.usage),
            **(
                {
                    "steps": [
                        {
                            "step": u.step,
                            "provider": u.provider,
                            "model": u.model,
                            "latency_ms": u.latency_ms,
                            "input_tokens": u.input_tokens,
                            "output_tokens": u.output_tokens,
                            "fallbacks": u.fallbacks,
                            "attempts": u.attempts,
                        }
                        for u in response.usage
                    ]
                }
                if any(u.provider for u in response.usage)
                else {}
            ),
            "input_tokens": sum(u.input_tokens for u in response.usage),
            "output_tokens": sum(u.output_tokens for u in response.usage),
            "cache_read_tokens": sum(u.cache_read_tokens for u in response.usage),
        },
    }


MAX_COMPARE_DAYS = 366


def compare_question(response: AgentResponse) -> str | None:
    """The same question for this period and the one just before it, or None.

    Offered only for answered questions over exactly one complete date range (not "today so
    far" and not all-time). Both ranges are written as explicit dates, so the date resolver
    reads them exactly as shown and nothing is left to the model's interpretation.
    """
    if response.status != "answered" or len(response.periods) != 1:
        return None
    period = response.periods[0]
    days = (period.end - period.start).days
    if period.partial or not 1 <= days <= MAX_COMPARE_DAYS:
        return None
    question = (response.standalone_question or "").strip().rstrip("?.! ")
    if not question:
        return None
    prev_start = period.start - timedelta(days=days)
    return (
        f"{question}? Compare from {period.start.isoformat()} to {period.last_day.isoformat()}, "
        f"and from {prev_start.isoformat()} to {(period.start - timedelta(days=1)).isoformat()}."
    )
