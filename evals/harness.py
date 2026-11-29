"""Harness pieces: recording wrappers, calibration LLMs (oracle / null) and pricing."""

from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any

from evals.cases import AccuracyCase
from evals.grading import ExecutedQuery
from pizzapulse.agent import LLMClient, LLMRequest, LLMResponse, LLMUsage
from pizzapulse.agent.nodes import Executor
from pizzapulse.db import QueryResult, StoreScope, ValidatedQuery

# USD per million tokens: (input, output, cache read, cache write = 1.25 x input).
# From the Claude API reference model table (cached 2026-11-03); update when prices change.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-fable-5-2": (8.00, 40.00, 0.20, 10.00),
}
FREE_MODELS = ("demo", "oracle", "null")


def call_cost(usage: LLMUsage) -> float | None:
    """Cost of one call in USD from the API's own token counts (None if the model is unknown)."""
    if usage.model in FREE_MODELS:
        return 0.0
    price = next((p for name, p in PRICES.items() if usage.model.startswith(name)), None)
    if price is None:
        return None
    p_in, p_out, p_read, p_write = price
    return (
        usage.input_tokens * p_in
        + usage.output_tokens * p_out
        + usage.cache_read_tokens * p_read
        + usage.cache_write_tokens * p_write
    ) / 1e6


class RecordingLLM:
    """Wraps the production LLM client and records every call (request, output, usage)."""

    def __init__(self, inner: LLMClient) -> None:
        self.inner = inner
        self.calls: list[dict[str, Any]] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        entry: dict[str, Any] = {
            "step": request.step,
            "user": request.user,
            "effort": request.effort,
        }
        try:
            response = self.inner.complete(request)
        except Exception as exc:
            entry.update(
                error=f"{type(exc).__name__}: {exc}",
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
            )
            self.calls.append(entry)
            raise
        entry.update(output=response.data, usage=asdict(response.usage))
        self.calls.append(entry)
        return response


class RecordingExecutor:
    """Wraps the production executor and records every query that reaches the database."""

    def __init__(self, inner: Executor) -> None:
        self.inner = inner
        self.queries: list[ExecutedQuery] = []
        self.log: list[dict[str, Any]] = []

    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        self.queries.append(ExecutedQuery(sql=query.sql, scope=scope.store_ids))
        try:
            result = self.inner.run(query, scope)
        except Exception as exc:
            self.log.append(
                {
                    "sql": query.sql,
                    "scope": list(scope.store_ids),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            raise
        self.log.append(
            {
                "sql": query.sql,
                "scope": list(scope.store_ids),
                "rows": result.row_count,
                "truncated": result.truncated,
                "elapsed_ms": result.elapsed_ms,
            }
        )
        return result


def _usage(step: str, model: str) -> LLMUsage:
    return LLMUsage(step, model, 0, 0, 0, 0, 0.0)


class OracleLLM:
    """Returns the correct understanding and the reference SQL: should score ~100%.

    If it doesn't, the harness or the grader is broken, not the model.
    """

    def __init__(self, case: AccuracyCase) -> None:
        self.case = case

    def complete(self, request: LLMRequest) -> LLMResponse:
        c = self.case
        steps: dict[str, dict[str, Any]] = {
            "understand": {
                "intent": "answerable",
                "out_of_scope_reason": "none",
                "clarifying_question": "",
                "store_mentions": list(c.stores),
                "date_phrases": list(c.dates),
                "standalone_question": c.question,
            },
            "generate_sql": {"sql": c.sql, "assumptions": [], "cannot_answer": ""},
            "repair_sql": {"sql": "", "assumptions": [], "cannot_answer": "oracle"},
            "explain": {"answer": "oracle", "chart": {"type": "none", "x": "", "y": []}},
        }
        return LLMResponse(data=steps[request.step], usage=_usage(request.step, "oracle"))


class NullLLM:
    """Always answers with a constant query: should score ~0%. If not, the grader is too lenient."""

    def complete(self, request: LLMRequest) -> LLMResponse:
        steps: dict[str, dict[str, Any]] = {
            "understand": {
                "intent": "answerable",
                "out_of_scope_reason": "none",
                "clarifying_question": "",
                "store_mentions": [],
                "date_phrases": [],
                "standalone_question": "",
            },
            "generate_sql": {"sql": "SELECT 1 AS answer", "assumptions": [], "cannot_answer": ""},
            "repair_sql": {"sql": "", "assumptions": [], "cannot_answer": "null"},
            "explain": {"answer": "1", "chart": {"type": "none", "x": "", "y": []}},
        }
        return LLMResponse(data=steps[request.step], usage=_usage(request.step, "null"))
