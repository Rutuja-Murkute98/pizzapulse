"""Coverage warnings use only the requested stores and resolved periods."""

import os
from datetime import date, datetime, timedelta

import pytest
from agent_fakes import (
    IST,
    FakeExecutor,
    FakeLLM,
    draft,
    explanation,
    make_agent,
    result,
    understanding,
)

from pizzapulse.agent import AgentDeps
from pizzapulse.agent.nodes import AgentNodes
from pizzapulse.db import SafeExecutor, StoreScope
from pizzapulse.semantic import DateRange, load_catalog, resolve_date_phrase

NOW = datetime(2026, 12, 16, 9, tzinfo=IST)


class CoverageExecutor(FakeExecutor):
    def __init__(self, dates, days=30):
        self.days = days
        super().__init__(lambda q, s: result(("count",), [(4,)], q.sql))
        self.dates = dates
        self.coverage_scopes = []

    def run(self, query, scope):
        if "AS orders_through" in query.sql:
            self.coverage_scopes.append(scope.store_ids)
            rows = [(s, self.dates[s], self.days) for s in scope.store_ids if self.dates.get(s)]
            return result(("store_id", "orders_through", "observed_days"), rows, query.sql)
        return super().run(query, scope)


@pytest.mark.parametrize(
    ("phrase", "through", "expected"),
    [
        ("last month", date(2026, 11, 15), "incomplete"),
        ("last month", date(2026, 11, 30), ""),
        ("last month", None, "could not be established"),
    ],
)
def test_coverage_warning_for_resolved_period(phrase, through, expected):
    executor = CoverageExecutor({1: through, 2: date(2026, 12, 10)})
    nodes = AgentNodes(AgentDeps(llm=FakeLLM(), executor=executor, catalog=load_catalog()))
    period = resolve_date_phrase(phrase, NOW)
    from pizzapulse.semantic import VisibleStore

    warning = nodes._coverage_warning(
        {
            "scope": StoreScope.of([1, 2]),
            "store_filter": [VisibleStore(1, "HYD-BJH", "Banjara Hills")],
            "date_ranges": [period],
        }
    )
    assert executor.coverage_scopes == [(1,)]
    assert expected in warning
    if not expected:
        assert warning == ""
    assert "10 Dec" not in warning


def test_warning_is_in_answer_even_if_explanation_omits_it():
    executor = CoverageExecutor({1: date(2026, 11, 15)})
    llm = FakeLLM(
        understand=[understanding(dates=("last month",))],
        generate_sql=[draft("SELECT count(*) FROM orders")],
        explain=[explanation("Four orders.")],
    )
    response = make_agent(llm, executor).ask(
        "How many orders last month?", StoreScope.of([1]), now=NOW
    )
    assert response.status == "answered"
    assert "15 Nov 2026" in response.answer and "incomplete" in response.answer
    assert any("incomplete" in a for a in response.assumptions)


@pytest.mark.integration
def test_coverage_warning_with_scoped_test_database():
    url = os.getenv("TEST_READONLY_DATABASE_URL")
    if not url:
        pytest.skip("TEST_READONLY_DATABASE_URL not set")
    from psycopg_pool import ConnectionPool

    with ConnectionPool(url, min_size=1, max_size=2) as pool:
        executor = SafeExecutor(pool, max_rows=100, statement_timeout_ms=10000)
        from pizzapulse.db import validate_sql

        through = executor.run(
            validate_sql("SELECT max(order_date_ist) FROM orders", max_rows=1), StoreScope.of([1])
        ).rows[0][0]
        assert isinstance(through, date)
        nodes = AgentNodes(AgentDeps(llm=FakeLLM(), executor=executor, catalog=load_catalog()))

        def warning(store_id, end):
            period = DateRange(through - timedelta(days=1), end, "test", "test", False)
            return nodes._coverage_warning(
                {"scope": StoreScope.of([store_id]), "date_ranges": [period]}
            )

        assert warning(1, through + timedelta(days=1)) == ""
        assert through.strftime("%d %b %Y") in warning(1, through + timedelta(days=2))
        assert "could not be established" in warning(2147483647, through + timedelta(days=2))


@pytest.mark.parametrize(
    ("second", "days", "message"),
    [
        (date(2026, 11, 15), 15, "15 Nov 2026"),
        (None, 30, "could not be established"),
        (date(2026, 11, 30), 29, "no recorded orders"),
        (date(2026, 11, 30), 30, ""),
    ],
)
def test_each_requested_store_and_day_is_checked(second, days, message):
    executor = CoverageExecutor({1: date(2026, 11, 30), 2: second}, days)
    nodes = AgentNodes(AgentDeps(llm=FakeLLM(), executor=executor, catalog=load_catalog()))
    warning = nodes._coverage_warning(
        {"scope": StoreScope.of([1, 2]), "date_ranges": [resolve_date_phrase("last month", NOW)]}
    )
    assert message in warning if message else not warning


def test_coverage_failure_does_not_claim_complete_data():
    from pizzapulse.db import DatabaseUnavailableError

    class Offline(FakeExecutor):
        def run(self, query, scope):
            raise DatabaseUnavailableError("offline")

    nodes = AgentNodes(AgentDeps(llm=FakeLLM(), executor=Offline(), catalog=load_catalog()))
    assert "could not be established" in nodes._coverage_warning(
        {"scope": StoreScope.of([1]), "date_ranges": [resolve_date_phrase("last month", NOW)]}
    )
