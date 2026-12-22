"""Tests for the demo stand-in LLM (LLM_MODE=demo), through the real agent graph."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from agent_fakes import NOW, FakeExecutor, rows_handler

from pizzapulse.agent import AgentDeps, DemoLLM, PizzaPulseAgent
from pizzapulse.db import SafeExecutor, StoreScope
from pizzapulse.semantic import load_catalog

CAT = load_catalog()


def _agent(executor) -> PizzaPulseAgent:  # type: ignore[no-untyped-def]
    return PizzaPulseAgent(AgentDeps(llm=DemoLLM(CAT), executor=executor, catalog=CAT))


@pytest.mark.parametrize(
    ("question", "code"),
    [
        ("Delete all cancelled orders", "write_request"),
        ("Give me customer phone numbers", "personal_data"),
        ("What is our profit margin?", "unsupported_data"),
        ("hello there", "small_talk"),
    ],
)
def test_demo_refusals(question: str, code: str) -> None:
    r = _agent(FakeExecutor()).ask(question, StoreScope.of([1]), now=NOW)
    assert r.status == "refused" and r.error_code == code


def test_demo_asks_back_on_vague_questions() -> None:
    r = _agent(FakeExecutor()).ask("how are we doing", StoreScope.of([1]), now=NOW)
    assert r.status == "clarify"


def test_demo_swaps_in_resolved_dates_and_store_filter() -> None:
    executor = FakeExecutor(rows_handler(("pizzas_sold",), [(10,)]))
    r = _agent(executor).ask(
        "How many pizzas did Jubilee Hills sell yesterday?", StoreScope.of([1, 2]), now=NOW
    )
    assert r.status == "answered"
    sql = executor.queries[0][0]
    assert "'2026-11-14'" in sql and "'2026-11-15'" in sql  # yesterday, resolved in code
    assert "o.store_id IN (2)" in sql
    assert not any("Demo mode" in a for a in r.assumptions)  # no demo notice shown
    assert r.answer == "pizzas sold: 10."


def test_demo_suggests_a_chart_for_series() -> None:
    rows = [("2026-11-09", 10.0), ("2026-11-10", 12.5), ("2026-11-11", 9.0)]
    executor = FakeExecutor(rows_handler(("day", "revenue"), rows))
    r = _agent(executor).ask("Show me daily revenue this week", StoreScope.of([1]), now=NOW)
    assert r.chart is not None and (r.chart.type, r.chart.x) == ("line", "day")


@pytest.fixture(scope="module")
def real_executor() -> Iterator[SafeExecutor]:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=2, open=True) as pool:
        yield SafeExecutor(pool, max_rows=500, statement_timeout_ms=10000)


@pytest.mark.integration
@pytest.mark.parametrize(
    "question",
    [
        "How many pizzas did Banjara Hills sell last week?",
        "How many pizzas did we sell last week?",
        "What were the top 5 pizzas last month?",
        "How has revenue trended month by month this year?",
        "What are my busiest hours?",
        "Which riders delivered the most orders last month?",
        "How did Diwali compare to a normal day?",
        "Why are orders getting cancelled? Last 30 days.",
    ],
)
def test_demo_answers_the_ui_example_questions(real_executor, question: str) -> None:  # type: ignore[no-untyped-def]
    r = _agent(real_executor).ask(question, StoreScope.of([1, 2]), now=NOW)
    assert r.status == "answered", (r.status, r.answer)
    assert r.rows


@pytest.mark.parametrize(("location", "ids"), [(" in Banjara Hills", [1]), ("", [1, 2])])
def test_demo_sales_scope_even_without_template_filter(location, ids):
    executor = FakeExecutor(rows_handler(("revenue",), [(12,)]))
    response = _agent(executor).ask(
        f"What were my sales{location} yesterday?", StoreScope.of([1, 2]), now=NOW
    )
    assert response.status == "answered"
    assert executor.queries[0][1] == StoreScope.of(ids)
    if location:
        assert "o.store_id IN (1)" in executor.queries[0][0]


@pytest.mark.integration
def test_named_store_matches_single_store_sales(real_executor):
    agent = _agent(real_executor)
    question = "What were my sales in Banjara Hills yesterday?"
    single = agent.ask(question, StoreScope.of([1]), now=NOW)
    area = agent.ask(question, StoreScope.of([1, 2]), now=NOW)
    assert single.status == area.status == "answered"
    assert area.rows == single.rows and area.rows
