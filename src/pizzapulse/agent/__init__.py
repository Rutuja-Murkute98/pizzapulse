"""The LangGraph agent: question -> understand -> resolve -> SQL -> validate -> execute -> explain.

See docs/agent-graph.md. Build one with ``create_agent(settings, pool)`` in the app, or with
``PizzaPulseAgent(AgentDeps(...))`` in tests (inject a fake LLM and executor).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from psycopg_pool import ConnectionPool

from pizzapulse.agent.demo_llm import DemoLLM
from pizzapulse.agent.graph import PROGRESS_LABELS, PizzaPulseAgent, Progress, build_graph
from pizzapulse.agent.llm import ClaudeClient, LLMClient, LLMRequest, LLMResponse, LLMUsage
from pizzapulse.agent.nodes import AgentDeps, Executor
from pizzapulse.agent.state import AgentResponse, Turn
from pizzapulse.config import Settings
from pizzapulse.db import CachingExecutor, SafeExecutor
from pizzapulse.semantic import Catalog, ExampleSelector, load_catalog
from pizzapulse.semantic.catalog import StoreAliases


def build_agent_deps(
    settings: Settings,
    pool: ConnectionPool,
    *,
    catalog: Catalog | None = None,
    examples: ExampleSelector | None = None,
    result_cache: bool = True,
    store_aliases: Callable[[], Sequence[StoreAliases]] | None = None,
) -> AgentDeps:
    """Production dependencies: configured LLM client, the read-only pool, the catalog.

    ``examples`` picks few-shot examples (the web app passes the learned-example selector).
    The eval runner uses this too (with ``result_cache=False`` so repeated runs measure the
    database, not the cache), so it measures what ships.
    """
    catalog = catalog or load_catalog()
    llm: LLMClient
    if settings.llm.mode == "free":
        from pizzapulse.agent.free import FreeClient
        from pizzapulse.agent.quota import PostgresBudget

        budget = (
            PostgresBudget(settings.free_llm.daily_request_cap, settings.database.app_conninfo())
            if settings.free_llm.persistent
            else None
        )
        llm = FreeClient(settings.free_llm, catalog, budget=budget)
    elif settings.llm.mode == "demo":
        llm = DemoLLM(catalog)
    else:
        llm = ClaudeClient(settings.llm)
    executor: Executor = SafeExecutor(
        pool,
        max_rows=settings.safety.max_rows,
        statement_timeout_ms=settings.safety.statement_timeout_ms,
    )
    if result_cache and settings.safety.result_cache_ttl_s > 0:
        executor = CachingExecutor(
            executor,
            ttl_s=settings.safety.result_cache_ttl_s,
            max_entries=settings.safety.result_cache_entries,
        )
    return AgentDeps(
        llm=llm,
        executor=executor,
        catalog=catalog,
        max_rows=settings.safety.max_rows,
        max_sql_length=settings.safety.max_sql_length,
        max_repairs=settings.safety.agent_max_retries,
        explain_row_limit=settings.llm.explain_row_limit,
        timezone=settings.timezone,
        examples=examples,
        store_aliases=store_aliases,
    )


def create_agent(
    settings: Settings,
    pool: ConnectionPool,
    *,
    catalog: Catalog | None = None,
    examples: ExampleSelector | None = None,
    store_aliases: Callable[[], Sequence[StoreAliases]] | None = None,
) -> PizzaPulseAgent:
    """The production agent."""
    return PizzaPulseAgent(
        build_agent_deps(
            settings, pool, catalog=catalog, examples=examples, store_aliases=store_aliases
        )
    )


__all__ = [
    "AgentDeps",
    "AgentResponse",
    "ClaudeClient",
    "DemoLLM",
    "LLMClient",
    "LLMRequest",
    "LLMResponse",
    "LLMUsage",
    "PROGRESS_LABELS",
    "PizzaPulseAgent",
    "Progress",
    "Turn",
    "build_agent_deps",
    "build_graph",
    "create_agent",
]
