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
        "demo_mode": demo_mode,
        "usage": {
            "llm_calls": len(response.usage),
            "input_tokens": sum(u.input_tokens for u in response.usage),
            "output_tokens": sum(u.output_tokens for u in response.usage),
            "cache_read_tokens": sum(u.cache_read_tokens for u in response.usage),
        },
    }
