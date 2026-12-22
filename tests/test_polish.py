import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from agent_fakes import NOW, FakeExecutor, draft, make_agent, rows_handler, understanding
from test_agent_graph import ask, happy_llm

from data import create_admin, set_pending_manager_role
from evals.benchmark import batches, payload
from evals.cases import CASES_DIR, load_accuracy, load_safety
from pizzapulse.agent.intent import date_mentions, mismatch
from pizzapulse.db import validate_sql
from pizzapulse.db.masking import history_text
from pizzapulse.semantic import resolve_date_phrase


def test_holdout_is_distinct_and_blind():
    hold = load_accuracy(CASES_DIR / "heldout.yaml")
    known = [c.question for c in (*load_accuracy().accuracy, *load_safety().safety)]
    known.extend(
        f.read_text(encoding="utf8")
        for f in [
            *Path("src/pizzapulse/prompts").glob("*.md"),
            Path("src/pizzapulse/semantic/definitions/examples.yaml"),
        ]
    )
    corpus = re.sub(r"\W", "", " ".join(known).casefold())
    system, user = payload(hold.accuracy, hold.now.isoformat())
    assert len({c.question for c in hold.accuracy}) == len(hold.accuracy) == 20
    for case in hold.accuracy:
        assert re.sub(r"\W", "", case.question.casefold()) not in corpus
        assert case.sql not in system + user
        validate_sql(case.sql, max_rows=500)


def test_span_and_separate_periods():
    assert date_mentions("between 5 May and 7 May", ["5 May and 7 May"], []) == [
        "between 5 May and 7 May"
    ]
    dates = ["2 Oct", "6 Oct"]
    assert date_mentions("Compare 2 Oct and 6 Oct", dates, []) == dates
    span = date_mentions("From 2 Oct to 6 Oct", dates, [])[0]
    r = resolve_date_phrase(span, NOW)
    assert str(r.end) == "2026-10-07"
    assert mismatch(
        "orders", "SELECT count(*) FROM orders WHERE order_date_ist < DATE '2026-10-06'", [r]
    )


def test_pronoun_and_independent_payment_repair():
    q = "How many card orders did we receive from customers who visited us?"
    sql = "SELECT COUNT(*) FROM orders WHERE payment_method='card'"
    bad = sql + " AND fulfilment_type='delivery'"
    llm = happy_llm(
        understand=[understanding(stores=("us",), standalone=q)],
        generate_sql=[draft(bad)],
        repair_sql=[draft(sql)],
    )
    result = ask(make_agent(llm, FakeExecutor(rows_handler(("n",), [(5,)]))), q)
    assert result.status == "answered"
    assert "fulfilment filter" in llm.request("repair_sql").user
    assert not mismatch("Card deliveries for our branches", bad, [])


def test_grouped_and_ranked():
    sql = "SELECT SUM(CASE WHEN x THEN 1 END),SUM(CASE WHEN y THEN 1 END) FROM orders"
    assert mismatch("Lunch vs dinner", sql, [])
    assert not mismatch("Lunch vs dinner in columns", sql, [])
    ranked = "SELECT staff_code,count(*) AS n FROM staff GROUP BY staff_code ORDER BY n DESC"
    assert mismatch("Top performers", ranked, [])
    assert not mismatch("Top performers", ranked + ",staff_code", [])


def test_campaign_dates():
    q = "Orders for coupon SPRING25"
    sql = "SELECT count(*) FROM orders WHERE order_date_ist >= DATE '2026-10-01'"
    assert mismatch(q, sql, [])
    assert not mismatch(q + " in October", sql, [resolve_date_phrase("October", NOW)])
    assert not mismatch("discounts by month", sql, [])


@pytest.mark.parametrize(
    "text",
    [
        "customer name: Mary Jones",
        "Mr. Dev Singh",
        "named Alex Smith",
        "rider Tara Das",
        "Flat 24, Broadway",
        "address: 123 West Road",
        "14 Park Lane",
        "staff ID: A123456",
        "1234 5678 9012",
        "ABCDE1234Z",
    ],
)
def test_history(text):
    assert history_text(text) == "[redacted]"


def test_history_preserves_business_terms():
    text = "Banjara Hills sold 120 orders on 2026-10-01 using SAVE20"
    assert history_text(text) == text


def test_admin_guards(monkeypatch):
    monkeypatch.setenv("POSTGRES_DB", "test")
    db = MagicMock()
    monkeypatch.setattr(create_admin.psycopg, "connect", db)
    assert create_admin.main(["--database", "wrong", "--username", "example"]) == 2
    db.assert_not_called()
    monkeypatch.setattr(set_pending_manager_role, "admin_conninfo_from_env", lambda: "fixture")
    args = ["Example", "--role", "store_manager", "--database", "test"]
    conn = db.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = (3, "approved", "area_manager")
    assert set_pending_manager_role.main(args) == 1
    assert conn.execute.call_count == 1
    conn.execute.return_value.fetchone.return_value = (3, "pending", "area_manager")
    assert set_pending_manager_role.main(args) == 0
    assert conn.execute.call_args.args[1] == ("store_manager", 3)


def test_resume_smaller_batches():
    cases = load_accuracy().accuracy
    chunks = list(batches(cases, 20, 40))
    assert [len(chunk) for chunk in chunks] == [20, 20, 5, 5, 5, 5]
    assert tuple(case for chunk in chunks for case in chunk) == cases
    assert chunks[:2] == list(batches(cases, 20, None))[:2]
