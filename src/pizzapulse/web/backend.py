"""What the web layer needs from the agent and the read-only database (faked in tests)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from typing import Protocol

from psycopg_pool import ConnectionPool

from pizzapulse.agent import AgentResponse, Progress, Turn, create_agent
from pizzapulse.config import Settings
from pizzapulse.db import SafeExecutor, StoreScope, validate_sql
from pizzapulse.semantic import ExampleSelector
from pizzapulse.semantic.catalog import StoreAliases
from pizzapulse.semantic.drift import DbColumn, fetch_columns


class ChatBackend(Protocol):
    """Answers questions and lists stores for a store scope."""

    demo_mode: bool

    def ask(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> AgentResponse:
        """Run the agent."""
        ...

    def ask_stream(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> Iterator[Progress | AgentResponse]:
        """Run the agent, yielding progress as each step starts and the response last."""
        ...

    def store_names(self, scope: StoreScope) -> list[str]:
        """Names of the stores in the scope (read under row-level security)."""
        ...

    def healthy(self) -> bool:
        """True if the read-only database answers."""
        ...

    def db_columns(self) -> list[DbColumn] | None:
        """Columns the read-only role can see (for the schema check), or None if unavailable."""
        ...


class AgentBackend:
    """Production ``ChatBackend``: the LangGraph agent plus the read-only pool."""

    def __init__(
        self,
        settings: Settings,
        readonly_pool: ConnectionPool,
        *,
        examples: ExampleSelector | None = None,
        store_aliases: Callable[[], Sequence[StoreAliases]] | None = None,
    ) -> None:
        self.demo_mode = settings.llm.mode == "demo"
        self._pool = readonly_pool
        self._agent = create_agent(
            settings, readonly_pool, examples=examples, store_aliases=store_aliases
        )
        self._executor = SafeExecutor(
            readonly_pool, max_rows=100, statement_timeout_ms=settings.safety.statement_timeout_ms
        )

    def ask(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> AgentResponse:
        return self._agent.ask(question, scope, history=history, request_id=request_id)

    def ask_stream(
        self, question: str, scope: StoreScope, history: Sequence[Turn], request_id: str
    ) -> Iterator[Progress | AgentResponse]:
        return self._agent.ask_stream(question, scope, history=history, request_id=request_id)

    def store_names(self, scope: StoreScope) -> list[str]:
        query = validate_sql("SELECT store_name FROM stores ORDER BY store_name", max_rows=100)
        return [str(r[0]) for r in self._executor.run(query, scope).rows]

    def healthy(self) -> bool:
        try:
            self.store_names(StoreScope.of([1]))
        except Exception:  # noqa: BLE001 - any failure means "not healthy"
            return False
        return True

    def db_columns(self) -> list[DbColumn] | None:
        try:
            with self._pool.connection() as conn:
                return fetch_columns(conn)
        except Exception:  # noqa: BLE001 - the admin page just shows "unavailable"
            return None
