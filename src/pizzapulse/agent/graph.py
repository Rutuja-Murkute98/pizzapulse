"""Wire the nodes into a LangGraph state machine and expose ``PizzaPulseAgent.ask``."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Hashable, Sequence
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
        final = self._graph.invoke(state, config={"recursion_limit": 40})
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
        )
        logger.info(
            "request %s: status=%s attempts=%s llm_calls=%d",
            rid,
            response.status,
            final.get("attempts", 0),
            len(response.usage),
        )
        return response
