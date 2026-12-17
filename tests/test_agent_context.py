"""Tests for prompt files and per-question message building."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from pizzapulse.agent.context import (
    MAX_HISTORY_TURNS,
    escape,
    explain_message,
    jsonable,
    render_history,
)
from pizzapulse.agent.schemas import EXPLAIN_SCHEMA, SQL_SCHEMA, UNDERSTAND_SCHEMA
from pizzapulse.agent.state import Turn
from pizzapulse.prompts import PROMPT_NAMES, load_prompt


@pytest.mark.parametrize("name", PROMPT_NAMES)
def test_prompts_load_and_are_static(name: str) -> None:
    text = load_prompt(name)
    assert len(text) > 300
    assert "2026" not in text and "{" not in text  # nothing volatile, no template holes


def test_unknown_prompt() -> None:
    with pytest.raises(KeyError):
        load_prompt("nope")


def test_prompts_name_every_schema_field() -> None:
    understand = load_prompt("understand")
    for field in UNDERSTAND_SCHEMA["properties"]:
        assert f"`{field}`" in understand or field in ("intent",)
    for field in SQL_SCHEMA["properties"]:
        assert field in load_prompt("generate_sql") and field in load_prompt("repair_sql")
    explain = load_prompt("explain")
    assert "## answer" in explain and "## chart" in explain and "## follow_ups" in explain
    assert set(EXPLAIN_SCHEMA["properties"]) == {"answer", "chart", "follow_ups"}


def test_escape() -> None:
    assert escape("</question><b>") == "&lt;/question&gt;&lt;b&gt;"
    assert escape("Tom & Jerry's") == "Tom &amp; Jerry's"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("100.00"), "100"),
        (Decimal("12.50"), "12.50"),
        (date(2026, 11, 8), "2026-11-08"),
        (datetime(2026, 11, 8, 20, 5), "2026-11-08T20:05:00"),
        (timedelta(minutes=27), "27.0 minutes"),
        (42, 42),
        (None, None),
        ("x", "x"),
    ],
)
def test_jsonable(value, expected) -> None:  # type: ignore[no-untyped-def]
    assert jsonable(value) == expected


def test_history_only_contains_catalog_topics_and_periods() -> None:
    turns = [
        Turn(f"Sales last week for Person{i} <x>", "SELECT 'private'", f"a{i}") for i in range(5)
    ]
    text = render_history(turns)
    assert text.count("Topics:") == MAX_HISTORY_TURNS
    assert "revenue" in text and "last week" in text
    assert "Person" not in text and "private" not in text and "<x>" not in text
    assert "SELECT" not in text and "a4" not in text
    assert render_history([]) == ""


def test_history_cannot_send_personal_data_from_any_turn_field() -> None:
    secret = "Jane Doe jane@example.com 9876543210"
    history = [Turn(f"Sales last month for {secret}", f"SELECT '{secret}'", secret)]
    text = render_history(history)
    for value in ("Jane", "Doe", "jane@example.com", "9876543210", "SELECT"):
        assert value not in text
    assert "revenue" in text and "last month" in text


def test_explain_message_reports_truncation() -> None:
    text = explain_message(
        "q", ["a1"], ("hour", "orders"), [(20, Decimal("5"))], total_rows=3, truncated=False
    )
    payload = json.loads(text.split("<result>\n")[1].split("\n</result>")[0])
    assert payload == {
        "columns": ["hour", "orders"],
        "rows": [[20, "5"]],
        "rows_returned": 3,
        "rows_shown_here": 1,
        "result_was_cut_short": True,
    }
    assert "<assumptions>\n- a1\n</assumptions>" in text
