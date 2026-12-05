"""Wire the nodes into a LangGraph state machine; expose ``PizzaPulseAgent.ask``/``ask_stream``."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Hashable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from langgraph.graph import END, START, StateGraph

from pizzapulse.agent.nodes import AgentDeps, AgentNodes
from pizzapulse.agent.state import AgentResponse, AgentState, Turn
from pizzapulse.db import StoreScope

logger = logging.getLogger(__name__)

# node name -> the routes it may take
_EDGES: dict[str, tuple[str, ...]] = {
    "load_context": ("understand", "clarify", "refuse", "fail"),
    "understand": ("resolve", "clarify", "refuse", "fail"),
    "resolve": ("generate", "clarify"),
    "generate": ("validate", "refuse", "fail"),
    "validate": ("execute", "repair", "fail"),
    "execute": ("mask", "repair", "fail"),
    "repair": ("validate", "refuse", "fail"),
    "mask": ("explain",),
    "explain": ("end",),
}
_TERMINALS = ("clarify", "refuse", "fail")


def build_graph(deps: AgentDeps) -> Any:
    """Compile the agent graph for the given dependencies."""
    nodes = AgentNodes(deps)
    graph = StateGraph(AgentState)
    for name in (*_EDGES, *_TERMINALS):
        graph.add_node(name, getattr(nodes, name))
    graph.add_edge(START, "load_context")
    for name, routes in _EDGES.items():
        targets: dict[Hashable, str] = {r: (END if r == "end" else r) for r in routes}
        graph.add_conditional_edges(name, _route_from(routes), targets)
    for name in _TERMINALS:
        graph.add_edge(name, END)
    return graph.compile()


def _route_from(allowed: tuple[str, ...]) -> Any:
    def route(state: AgentState) -> str:
        nxt = state.get("route", "fail")
        if nxt not in allowed:
            raise RuntimeError(f"invalid route {nxt!r}; expected one of {allowed}")
        return nxt

    return route


def _standalone(final: AgentState) -> str:
    understanding = final.get("understanding")
    text = understanding.standalone_question.strip() if understanding is not None else ""
    return text or final.get("question", "")


# What the manager sees while a step runs, keyed by the step about to start.
PROGRESS_LABELS: dict[str, str] = {
    "understand": "Understanding your question…",
    "resolve": "Matching stores and dates…",
    "generate": "Writing the SQL…",
    "validate": "Checking the query is safe…",
    "execute": "Running it on your stores' data…",
    "repair": "Fixing the query…",
    "explain": "Explaining the results…",
}


@dataclass(frozen=True)
class Progress:
    """A step the agent is starting (for live progress in the UI). Carries no data or SQL."""

    step: str
    label: str
    attempt: int = 0  # SQL drafts so far (repair steps only)


class PizzaPulseAgent:
    """Answers one question at a time for one manager's store scope."""

    def __init__(self, deps: AgentDeps) -> None:
        self._graph = build_graph(deps)

    def ask(
        self,
        question: str,
        scope: StoreScope,
        *,
        history: Sequence[Turn] = (),
        now: datetime | None = None,
        request_id: str | None = None,
    ) -> AgentResponse:
        """Run the graph. ``scope`` must come from the server-side session."""
        final: AgentResponse | None = None
        for item in self.ask_stream(
            question, scope, history=history, now=now, request_id=request_id
        ):
            if isinstance(item, AgentResponse):
                final = item
        assert final is not None
        return final

    def ask_stream(
        self,
        question: str,
        scope: StoreScope,
        *,
        history: Sequence[Turn] = (),
        now: datetime | None = None,
        request_id: str | None = None,
    ) -> Iterator[Progress | AgentResponse]:
        """Like ``ask``, but yields a ``Progress`` as each step starts, then the response."""
        if not isinstance(scope, StoreScope):
            raise TypeError("scope must be a StoreScope")
        now = now or datetime.now().astimezone()
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        rid = request_id or uuid.uuid4().hex
        state: AgentState = {
            "request_id": rid,
            "question": question or "",
            "scope": scope,
            "now": now,
            "history": list(history),
            "usage": [],
        }
        final: dict[str, Any] = dict(state)
        for mode, chunk in self._graph.stream(
            state, config={"recursion_limit": 40}, stream_mode=["updates", "values"]
        ):
            if mode == "values":
                final = chunk
                continue
            for update in chunk.values():
                step = (update or {}).get("route")
                if step in PROGRESS_LABELS:
                    attempt = int(final.get("attempts", 0)) if step == "repair" else 0
                    yield Progress(step, PROGRESS_LABELS[step], attempt)
        yield self._response(final, rid)

    @staticmethod
    def _response(final: Any, rid: str) -> AgentResponse:
        result, masked = final.get("result"), final.get("masked")
        validated = final.get("validated")
        response = AgentResponse(
            request_id=rid,
            status=final.get("status", "failed"),
            answer=final.get("answer", ""),
            sql=validated.sql if validated is not None and result is not None else None,
            assumptions=final.get("assumptions", []),
            columns=list(masked.columns) if masked else [],
            rows=list(masked.rows) if masked else [],
            truncated=bool(result.truncated) if result else False,
            chart=final.get("chart"),
            error_code=final.get("error_code"),
            usage=list(final.get("usage", [])),
            standalone_question=_standalone(final),
            follow_ups=list(final.get("follow_ups", [])),
            periods=list(final.get("date_ranges", [])) if result is not None else [],
        )
        logger.info(
            "request %s: status=%s attempts=%s llm_calls=%d",
            rid,
            response.status,
            final.get("attempts", 0),
            len(response.usage),
        )
        return response
