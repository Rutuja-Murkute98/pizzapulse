"""The LangGraph agent: question -> understand -> resolve -> SQL -> validate -> execute -> explain.

See docs/agent-graph.md. Build one with ``create_agent(settings, pool)`` in the app, or with
``PizzaPulseAgent(AgentDeps(...))`` in tests (inject a fake LLM and executor).
"""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from pizzapulse.agent.demo_llm import DemoLLM
from pizzapulse.agent.graph import PizzaPulseAgent, build_graph
from pizzapulse.agent.llm import ClaudeClient, LLMClient, LLMRequest, LLMResponse, LLMUsage
from pizzapulse.agent.nodes import AgentDeps
from pizzapulse.agent.state import AgentResponse, Turn
from pizzapulse.config import Settings
from pizzapulse.db import SafeExecutor
from pizzapulse.semantic import load_catalog


def build_agent_deps(settings: Settings, pool: ConnectionPool) -> AgentDeps:
    """Production dependencies: Claude (or the demo stand-in), the read-only pool, the catalog.

    The eval runner uses this too, so it measures exactly what ships.
    """
    catalog = load_catalog()
    llm: LLMClient = DemoLLM(catalog) if settings.llm.mode == "demo" else ClaudeClient(settings.llm)
    executor = SafeExecutor(
        pool,
        max_rows=settings.safety.max_rows,
        statement_timeout_ms=settings.safety.statement_timeout_ms,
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
    )


def create_agent(settings: Settings, pool: ConnectionPool) -> PizzaPulseAgent:
    """The production agent."""
    return PizzaPulseAgent(build_agent_deps(settings, pool))


__all__ = [
    "AgentDeps",
    "AgentResponse",
    "ClaudeClient",
    "DemoLLM",
    "LLMClient",
    "LLMRequest",
    "LLMResponse",
    "LLMUsage",
    "PizzaPulseAgent",
    "Turn",
    "build_agent_deps",
    "build_graph",
    "create_agent",
]
