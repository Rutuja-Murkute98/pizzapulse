"""Agent state (shared by all graph nodes) and the public request/response types."""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated, Any, Literal, TypedDict

from pizzapulse.agent.llm import LLMUsage
from pizzapulse.agent.schemas import Chart, SqlDraft, Understanding
from pizzapulse.db import MaskedResult, QueryResult, StoreScope, ValidatedQuery
from pizzapulse.semantic import DateRange, PromptContext, VisibleStore

Status = Literal["answered", "clarify", "refused", "failed"]
Route = Literal[
    "understand",
    "resolve",
    "generate",
    "validate",
    "execute",
    "repair",
    "mask",
    "explain",
    "clarify",
    "refuse",
    "fail",
    "end",
]


@dataclass(frozen=True)
class Turn:
    """One earlier exchange, kept for follow-up questions (never any result rows)."""

    question: str
    sql: str | None
    answer: str


@dataclass
class AgentResponse:
    """What the agent returns for one question."""

    request_id: str
    status: Status
    answer: str
    sql: str | None = None
    assumptions: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    rows: list[tuple[Any, ...]] = field(default_factory=list)
    truncated: bool = False
    chart: Chart | None = None
    error_code: str | None = None
    usage: list[LLMUsage] = field(default_factory=list)
    # The question as the agent understood it (follow-ups made self-contained); "" if unknown.
    standalone_question: str = ""
    # Suggested next questions (from the explain step; plain text, shown as chips).
    follow_ups: list[str] = field(default_factory=list)
    # The resolved date ranges the answer used (for "compare with the previous period").
    periods: list[DateRange] = field(default_factory=list)


class AgentState(TypedDict, total=False):
    """LangGraph state. Inputs are set by the caller; nodes fill in the rest."""

    # inputs (trusted: they come from the server-side session, not from the LLM)
    request_id: str
    question: str  # after PII scrubbing
    scope: StoreScope
    now: datetime
    history: list[Turn]

    # load_context
    visible_stores: list[VisibleStore]
    special_days: dict[str, list[date]]
    summary_through: date | None  # last IST day in the summary tables (None: don't use them)

    # understand / resolve
    understanding: Understanding
    date_ranges: list[DateRange]
    default_range: DateRange
    store_filter: list[VisibleStore]
    prompt_context: PromptContext

    # generate / repair / validate / execute
    draft: SqlDraft
    attempts: int
    last_sql: str
    last_error: str
    validated: ValidatedQuery
    result: QueryResult
    masked: MaskedResult

    # output
    route: Route
    status: Status
    answer: str
    assumptions: list[str]
    chart: Chart
    follow_ups: list[str]
    error_code: str
    usage: Annotated[list[LLMUsage], operator.add]
