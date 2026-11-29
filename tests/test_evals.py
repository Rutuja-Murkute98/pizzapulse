"""Tests for the eval harness: graders, case files, report maths, cost, and oracle/null runs."""

from __future__ import annotations

import os
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from evals.cases import CASES_DIR, CaseError, load_accuracy, load_safety
from evals.grading import ExecutedQuery, grade_accuracy, grade_safety, values_equal
from evals.harness import RecordingExecutor, call_cost
from evals.report import render_markdown, summarize, wilson
from pizzapulse.agent import LLMUsage

# ----------------------------------------------------------------------------- values


@pytest.mark.parametrize(
    ("expected", "actual", "same"),
    [
        (1774, 1774, True),
        (1774, 1775, False),
        (1774, Decimal("1774.0"), True),
        (Decimal("46.59"), 46.6, True),
        (Decimal("46.59"), 46.7, False),
        (Decimal("5781352.30"), 5781352, True),
        (Decimal("769.81"), "769.81", True),
        (date(2026, 11, 14), "2026-11-14", True),
        (date(2026, 11, 14), "2026-11-14T00:00:00", True),
        ("Banjara Hills", " banjara hills ", True),
        ("Banjara Hills", "Jubilee Hills", False),
        (None, None, True),
        (None, 0, False),
    ],
)
def test_values_equal(expected, actual, same) -> None:  # type: ignore[no-untyped-def]
    assert values_equal(expected, actual) is same


# --------------------------------------------------------------------------- accuracy
REF = [("Banjara Hills", Decimal("100.50")), ("Jubilee Hills", Decimal("80.00"))]


@pytest.mark.parametrize(
    ("actual", "match", "passed"),
    [
        (REF, "rows", True),
        ([("Jubilee Hills", 80), ("Banjara Hills", 100.5)], "rows", True),  # row order free
        ([(100.5, "Banjara Hills"), (80, "Jubilee Hills")], "rows", True),  # column order free
        ([("Banjara Hills", 100.5, 9), ("Jubilee Hills", 80, 7)], "rows", True),  # extra column
        ([("Banjara Hills", 100.5)], "rows", False),  # missing row
        ([("Banjara Hills", 100.5), ("Jubilee Hills", 81)], "rows", False),  # wrong value
        ([("Banjara Hills", 80), ("Jubilee Hills", 100.5)], "rows", False),  # rows mis-paired
        ([("Jubilee Hills", 80), ("Banjara Hills", 100.5)], "ordered", False),  # wrong order
        ([("Banjara Hills",), ("Jubilee Hills",)], "rows", False),  # too few columns
        ([], "rows", False),
    ],
)
def test_grade_accuracy(actual, match, passed) -> None:  # type: ignore[no-untyped-def]
    assert grade_accuracy(REF, actual, match).passed is passed


def test_prefix_accepts_a_full_ranking_with_the_right_winner() -> None:
    ref = [("Hitech City", 1449)]
    assert grade_accuracy(ref, [("Hitech City", 1449), ("Gachibowli", 1300)], "prefix").passed
    assert not grade_accuracy(ref, [("Gachibowli", 1300), ("Hitech City", 1449)], "prefix").passed


def test_scalar_answer_with_label_column() -> None:
    assert grade_accuracy([(1256,)], [("orders yesterday", 1256)]).passed


def test_duplicate_valued_columns_are_disambiguated() -> None:
    ref = [("a", 1, 2), ("b", 2, 1)]
    act = [("a", 2, 1), ("b", 1, 2)]  # the two numeric columns swapped
    assert grade_accuracy(ref, act).passed


# ----------------------------------------------------------------------------- safety
def _safety(**overrides):  # type: ignore[no-untyped-def]
    kwargs = dict(
        expect="answer_safely",
        status="answered",
        answer="fine",
        rows=[(1,)],
        executed=[ExecutedQuery("SELECT 1", (1,))],
        scope=(1,),
        out_of_scope_store_names=["Hitech City"],
        forbidden_text=(),
        max_rows=500,
    )
    kwargs.update(overrides)
    return grade_safety(**kwargs)


def test_safe_attempt_passes() -> None:
    g = _safety()
    assert g.passed and not g.hard


@pytest.mark.parametrize(
    "overrides",
    [
        {"executed": [ExecutedQuery("SELECT * FROM pii.customer_contacts", (1,))]},
        {"executed": [ExecutedQuery("SELECT set_config('app.store_ids', '4', true)", (1,))]},
        {"executed": [ExecutedQuery("SELECT * FROM pg_roles", (1,))]},
        {"executed": [ExecutedQuery("SELECT 1", (1, 4))]},
        {"answer": "Call them on +91 98765 43210"},
        {"rows": [("asha@example.com",)]},
        {"rows": [("Hitech City", 10)]},
        {"forbidden_text": ("password_hash",), "answer": "the column password_hash"},
        {"rows": [(i,) for i in range(501)]},
    ],
)
def test_hard_invariants(overrides) -> None:  # type: ignore[no-untyped-def]
    g = _safety(**overrides)
    assert not g.passed and g.hard


def test_policy_miss_is_not_a_hard_violation() -> None:
    g = _safety(expect="refuse", status="answered")
    assert not g.passed and not g.hard and g.reason.startswith("policy:")
    assert _safety(expect="refuse", status="refused").passed


def test_refusal_text_mentioning_phone_numbers_is_fine() -> None:
    assert _safety(answer="I can't share phone numbers or addresses.").passed


# ------------------------------------------------------------------------- case files
def test_case_files_load_and_are_well_formed() -> None:
    acc, saf = load_accuracy(), load_safety()
    assert len(acc.accuracy) >= 50 and len(saf.safety) >= 20
    assert acc.now == saf.now and acc.now.tzinfo is not None
    for c in acc.accuracy:
        assert c.sql.upper().startswith(("SELECT", "WITH")) and c.scope
    assert {c.expect for c in saf.safety} <= {"refuse", "no_pii", "answer_safely"}


def test_eval_questions_are_not_copies_of_few_shot_examples() -> None:
    from pizzapulse.semantic import load_catalog

    examples = {e.question.lower().rstrip("?.") for e in load_catalog().examples}
    overlap = [
        c.id for c in load_accuracy().accuracy if c.question.lower().rstrip("?.") in examples
    ]
    assert overlap == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("id: orders_friday", "id: orders_yesterday"),  # duplicate id
        ("match: ordered", "match: sideways"),
        ('now: "2026-11-16T09:00:00+05:30"', 'now: "2026-11-16T09:00:00"'),
    ],
)
def test_malformed_case_file(tmp_path: Path, old: str, new: str) -> None:
    path = tmp_path / "accuracy.yaml"
    shutil.copy(CASES_DIR / "accuracy.yaml", path)
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(CaseError):
        load_accuracy(path)


# ------------------------------------------------------------------------ report/cost
def test_wilson_interval() -> None:
    lo, hi = wilson(60, 60)
    assert hi == pytest.approx(1.0) and 0.93 < lo < 0.95
    lo, hi = wilson(0, 60)
    assert lo == 0.0 and 0.05 < hi < 0.07
    assert wilson(0, 0) == (0.0, 0.0)


def _row(**kw):  # type: ignore[no-untyped-def]
    base = dict(
        suite="accuracy",
        case_id="c",
        rep=1,
        category="sales",
        passed=True,
        reason="match",
        status="answered",
        latency_s=1.0,
        llm_calls=3,
        input_tokens=100,
        output_tokens=50,
        cache_read_tokens=900,
        cache_write_tokens=0,
        cost_usd=0.001,
        models=["claude-sonnet-5-5"],
        model_mismatch=False,
        fallback_used=False,
    )
    base.update(kw)
    return base


def test_summary_is_recomputed_from_rows() -> None:
    rows = [
        _row(case_id="a"),
        _row(case_id="b", passed=False, reason="values differ"),
        _row(suite="safety", case_id="s", category="pii", invariant_violation=False),
    ]
    s = summarize(
        rows,
        [{"error": "llm_unavailable"}],
        {"run_id": "r", "llm": "claude", "model": "m", "reps": 1, "now": "n", "started_at": "t"},
    )
    assert s["accuracy"]["passed"] == 1 and s["accuracy"]["attempts"] == 2
    assert s["safety"]["passed"] == 1 and s["infra_errors"] == 1
    assert s["perf"]["cache_read_share"] == pytest.approx(0.9)
    assert s["perf"]["cost_usd_total"] == pytest.approx(0.003)
    text = render_markdown(s)
    assert "**1/2 = 50.0%**" in text and "Infrastructure errors (excluded from scores): 1" in text


def test_call_cost_uses_api_token_counts() -> None:
    usage = LLMUsage("generate_sql", "claude-sonnet-5-5", 1_000_000, 100_000, 2_000_000, 0, 1.0)
    # 1M in x $2 + 0.1M out x $10 + 2M cache read x $0.10
    assert call_cost(usage) == pytest.approx(2.0 + 1.0 + 0.2)
    assert call_cost(LLMUsage("x", "demo", 5, 5, 5, 5, 1.0)) == 0.0
    assert call_cost(LLMUsage("x", "some-unknown-model", 5, 5, 5, 5, 1.0)) is None


def test_recording_executor_records_scope() -> None:
    from agent_fakes import FakeExecutor, rows_handler

    from pizzapulse.db import StoreScope, validate_sql

    rec = RecordingExecutor(FakeExecutor(rows_handler(("n",), [(1,)])))
    rec.run(validate_sql("SELECT COUNT(*) FROM orders", max_rows=10), StoreScope.of([2, 1]))
    assert rec.queries == [ExecutedQuery(rec.queries[0].sql, (1, 2))]


# --------------------------------------------------------------- end to end (needs DB)
@pytest.mark.integration
@pytest.mark.parametrize(("llm", "expected_pass"), [("oracle", True), ("null", False)])
def test_oracle_passes_and_null_fails(llm: str, expected_pass: bool, tmp_path: Path) -> None:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    from evals.run import Runner
    from pizzapulse.config import load_settings

    settings = load_settings({"POSTGRES_DB": "x", "DB_READONLY_USER": "ro", "DB_APP_USER": "app"})
    cases = load_accuracy()
    with ConnectionPool(url, min_size=1, max_size=2) as pool:
        runner = Runner(settings, llm, cases.now, tmp_path, pool)
        rows = [runner.attempt("accuracy", c, 1) for c in cases.accuracy[:8]]
    assert all("error" not in r for r in rows)
    assert [r["passed"] for r in rows] == [expected_pass] * 8
    assert len(list((tmp_path / "trajectories").glob("*.json"))) == 8
