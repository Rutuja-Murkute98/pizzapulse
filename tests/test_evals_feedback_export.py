"""Tests for turning thumbs-down answers into candidate eval cases (evals.feedback_export)."""

from __future__ import annotations

from datetime import UTC, datetime

import yaml

from evals.feedback_export import Downvote, candidates

WHEN = datetime(2026, 11, 20, 18, 30, tzinfo=UTC)


def _down(turn_id: int, question: str, standalone: str | None, **kw) -> Downvote:  # type: ignore[no-untyped-def]
    return Downvote(
        turn_id=turn_id,
        asked_at=WHEN,
        question=question,
        standalone_question=standalone,
        status=kw.get("status", "answered"),
        sql=kw.get("sql", "SELECT 1"),
        assumptions=kw.get("assumptions", ["'last week' = Mon 9 Nov - Sun 15 Nov 2026 (IST)"]),
        comment=kw.get("comment"),
        scope=kw.get("scope", [1, 2]),
    )


def test_candidates_use_standalone_question_and_drop_duplicates() -> None:
    doc = candidates(
        [
            _down(1, "and last week?", "How many pizzas last week?", comment="wrong week"),
            _down(2, "how many pizzas last week?", None),
            _down(3, "Sales yesterday", None, status="failed", sql=None),
        ]
    )
    cases = doc["cases"]
    assert [c["id"] for c in cases] == ["feedback_1", "feedback_3"]
    first = cases[0]
    assert (
        first["question"] == "How many pizzas last week?" and first["asked_as"] == "and last week?"
    )
    assert first["manager_note"] == "wrong week" and first["scope"] == [1, 2]
    assert first["sql"].startswith("TODO") and first["asked_at"].startswith("2026-11-20T18:30")
    assert cases[1]["agent_status"] == "failed" and cases[1]["agent_sql"] == ""
    yaml.safe_load(yaml.safe_dump(doc))  # serialisable


def test_phone_numbers_and_emails_are_redacted() -> None:
    doc = candidates([_down(4, "q", "Orders for 9876543210?", comment="mail me a@b.com")])
    case = doc["cases"][0]
    assert "9876543210" not in case["question"] and "a@b.com" not in case["manager_note"]
