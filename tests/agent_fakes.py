"""Test doubles for the agent: a scripted LLM and an in-memory executor."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pizzapulse.agent import AgentDeps, LLMRequest, LLMResponse, LLMUsage, PizzaPulseAgent
from pizzapulse.db import QueryResult, StoreScope, ValidatedQuery
from pizzapulse.semantic import load_catalog

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 15, 16, 0, tzinfo=IST)  # Sunday 15 Nov 2026
SUMMARY_THROUGH = date(2026, 11, 14)  # summary tables hold complete days only
STORES = [
    (1, "HYD-BJH", "Banjara Hills"),
    (2, "HYD-JBH", "Jubilee Hills"),
    (4, "HYD-HTC", "Hitech City"),
]
SPECIAL = [("Diwali", date(2026, 11, 8)), ("New Year's Eve", date(2025, 12, 31))]


def understanding(
    intent: str = "answerable",
    *,
    reason: str = "none",
    clarify: str = "",
    stores: tuple[str, ...] = (),
    dates: tuple[str, ...] = (),
    standalone: str = "",
) -> dict[str, Any]:
    """An understand-step response."""
    return {
        "intent": intent,
        "out_of_scope_reason": reason,
        "clarifying_question": clarify,
        "store_mentions": list(stores),
        "date_phrases": list(dates),
        "standalone_question": standalone,
    }


def draft(sql: str, *assumptions: str, cannot: str = "") -> dict[str, Any]:
    """A generate/repair-step response."""
    return {"sql": sql, "assumptions": list(assumptions), "cannot_answer": cannot}


def explanation(
    answer: str = "You sold 42 pizzas.", chart: str = "none", x: str = "", y: tuple[str, ...] = ()
) -> dict[str, Any]:
    """An explain-step response."""
    return {"answer": answer, "chart": {"type": chart, "x": x, "y": list(y)}}


class FakeLLM:
    """Returns scripted responses per step, in order; an Exception entry is raised instead."""

    def __init__(self, **steps: list[Any]) -> None:
        self.script = {k: list(v) for k, v in steps.items()}
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        queue = self.script.get(request.step)
        if not queue:
            raise AssertionError(f"unexpected LLM call for step {request.step!r}")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        usage = LLMUsage(request.step, "fake-model", 100, 20, 80, 0, 1.0)
        return LLMResponse(data=item, usage=usage)

    def steps(self) -> list[str]:
        return [r.step for r in self.requests]

    def request(self, step: str, index: int = 0) -> LLMRequest:
        return [r for r in self.requests if r.step == step][index]


Handler = Callable[[ValidatedQuery, StoreScope], QueryResult]


class FakeExecutor:
    """Answers the two context queries itself; everything else goes to ``handler``."""

    def __init__(self, handler: Handler | None = None) -> None:
        self.handler = handler
        self.queries: list[tuple[str, StoreScope]] = []

    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        assert isinstance(query, ValidatedQuery)
        if "FROM stores ORDER BY store_id" in query.sql:
            rows = [r for r in STORES if r[0] in scope.store_ids]
            return result(("store_id", "store_code", "store_name"), rows, query.sql)
        if "FROM special_days" in query.sql:
            return result(("name", "day"), SPECIAL, query.sql)
        if "AS summary_through" in query.sql:
            return result(("summary_through",), [(SUMMARY_THROUGH,)], query.sql)
        if "AS orders_through" in query.sql:
            return result(
                ("store_id", "orders_through", "observed_days"),
                [(sid, date(2026, 11, 15), 365) for sid in scope.store_ids],
                query.sql,
            )
        self.queries.append((query.sql, scope))
        if self.handler is None:
            raise AssertionError(f"unexpected query: {query.sql}")
        return self.handler(query, scope)


def result(
    columns: tuple[str, ...], rows: list[tuple[Any, ...]], sql: str = "", truncated: bool = False
) -> QueryResult:
    """Build a QueryResult."""
    return QueryResult(
        sql=sql, columns=columns, rows=list(rows), truncated=truncated, elapsed_ms=1.0
    )


def rows_handler(columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> Handler:
    """A handler that always returns the same rows."""
    return lambda q, s: result(columns, rows, q.sql)


def make_agent(llm: FakeLLM, executor: FakeExecutor, **kwargs: Any) -> PizzaPulseAgent:
    """An agent wired to fakes."""
    return PizzaPulseAgent(
        AgentDeps(
            llm=llm,
            executor=executor,
            catalog=load_catalog(),
            max_rows=500,
            max_repairs=kwargs.pop("max_repairs", 2),
            **kwargs,
        )
    )
