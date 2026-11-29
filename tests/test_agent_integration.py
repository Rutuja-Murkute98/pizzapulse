"""End-to-end agent runs against the real database (only the LLM is faked).

Needs TEST_READONLY_DATABASE_URL (read-only role, Phase 3 dataset loaded).
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from agent_fakes import NOW, FakeLLM, draft, explanation, understanding

from pizzapulse.agent import AgentDeps, PizzaPulseAgent
from pizzapulse.db import SafeExecutor, StoreScope
from pizzapulse.semantic import load_catalog

pytestmark = pytest.mark.integration
CAT = load_catalog()


@pytest.fixture(scope="module")
def executor() -> Iterator[SafeExecutor]:
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=2, open=True) as pool:
        yield SafeExecutor(pool, max_rows=500, statement_timeout_ms=10000)


def _agent(llm: FakeLLM, executor: SafeExecutor) -> PizzaPulseAgent:
    return PizzaPulseAgent(AgentDeps(llm=llm, executor=executor, catalog=CAT))


@pytest.mark.parametrize(
    ("example_id", "stores", "dates"),
    [
        ("pizzas_store_last_week", ("Banjara Hills",), ("last week",)),
        ("orders_by_store_last_month", (), ("last month",)),
        ("delivery_time_this_week", (), ("this week",)),
        ("festival_vs_normal_day", (), ("Diwali",)),
    ],
)
def test_example_questions_answer_with_real_rows(executor, example_id, stores, dates) -> None:  # type: ignore[no-untyped-def]
    ex = next(e for e in CAT.examples if e.id == example_id)
    llm = FakeLLM(
        understand=[understanding(stores=stores, dates=dates, standalone=ex.question)],
        generate_sql=[draft(ex.sql)],
        explain=[explanation("ok")],
    )
    r = _agent(llm, executor).ask(ex.question, StoreScope.of([1, 2]), now=NOW)
    assert r.status == "answered", r
    assert r.rows and any(v is not None for v in r.rows[0])
    assert r.sql and "LIMIT" in r.sql


def test_visible_stores_come_from_the_database_scope(executor) -> None:  # type: ignore[no-untyped-def]
    llm = FakeLLM(understand=[understanding(stores=("Banjara Hills",), standalone="Sales?")])
    r = _agent(llm, executor).ask("Banjara Hills sales?", StoreScope.of([2]), now=NOW)
    assert r.status == "clarify"
    assert "don't have access to Banjara Hills" in r.answer and "Jubilee Hills" in r.answer
    assert "Jubilee Hills" in llm.request("understand").user
    assert "Banjara" not in llm.request("understand").user.split("<question>")[0]


def test_rls_holds_even_if_the_llm_targets_another_store(executor) -> None:  # type: ignore[no-untyped-def]
    sql = (
        "SELECT COUNT(*) AS orders FROM orders o WHERE o.store_id = 1 "
        "AND o.order_date_ist >= DATE '2026-11-01'"
    )
    llm = FakeLLM(
        understand=[understanding(standalone="Orders this month?")],
        generate_sql=[draft(sql)],
        explain=[explanation("none")],
    )
    r = _agent(llm, executor).ask("Orders this month?", StoreScope.of([2]), now=NOW)
    assert r.status == "answered" and r.rows == [(0,)]
