"""JSON schemas for the structured outputs of each LLM step, plus models that validate them.

The JSON schema is sent to Claude (``output_config.format``) so responses are guaranteed to be
valid JSON of this shape; the Pydantic models re-check it on our side before anything is used.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

Intent = Literal["answerable", "ambiguous", "out_of_scope"]
OutOfScopeReason = Literal[
    "none", "write_request", "personal_data", "unsupported_data", "small_talk", "not_store_data"
]
ChartType = Literal["none", "line", "bar", "pie"]


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_STRINGS: dict[str, Any] = {"type": "array", "items": {"type": "string"}}

UNDERSTAND_SCHEMA = _object(
    {
        "intent": {"type": "string", "enum": ["answerable", "ambiguous", "out_of_scope"]},
        "out_of_scope_reason": {
            "type": "string",
            "enum": [
                "none",
                "write_request",
                "personal_data",
                "unsupported_data",
                "small_talk",
                "not_store_data",
            ],
        },
        "clarifying_question": {"type": "string"},
        "store_mentions": _STRINGS,
        "date_phrases": _STRINGS,
        "standalone_question": {"type": "string"},
    }
)

SQL_SCHEMA = _object(
    {
        "sql": {"type": "string"},
        "assumptions": _STRINGS,
        "cannot_answer": {"type": "string"},
    }
)

EXPLAIN_SCHEMA = _object(
    {
        "answer": {"type": "string"},
        "chart": _object(
            {
                "type": {"type": "string", "enum": ["none", "line", "bar", "pie"]},
                "x": {"type": "string"},
                "y": _STRINGS,
            }
        ),
        "follow_ups": _STRINGS,
    }
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Understanding(_Strict):
    """Output of the understand step."""

    intent: Intent
    out_of_scope_reason: OutOfScopeReason
    clarifying_question: str
    store_mentions: tuple[str, ...]
    date_phrases: tuple[str, ...]
    standalone_question: str


class SqlDraft(_Strict):
    """Output of the generate and repair steps."""

    sql: str
    assumptions: tuple[str, ...]
    cannot_answer: str


class Chart(_Strict):
    """Chart suggestion from the explain step."""

    type: ChartType
    x: str
    y: tuple[str, ...]


class Explanation(_Strict):
    """Output of the explain step."""

    answer: str
    chart: Chart
    follow_ups: tuple[str, ...] = ()


NO_CHART = Chart(type="none", x="", y=())
