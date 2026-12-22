"""The graph nodes (see docs/agent-graph.md).

LLM nodes: understand, generate, repair, explain. Code nodes: load_context, resolve, validate,
execute, mask. Terminal nodes: clarify, refuse, fail. Every node returns a partial state update
including ``route``, which the graph uses to pick the next node.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError

from pizzapulse.agent import context as ctx
from pizzapulse.agent import intent, messages
from pizzapulse.agent.llm import (
    LLMClient,
    LLMError,
    LLMRefusalError,
    LLMRequest,
    LLMUnavailableError,
)
from pizzapulse.agent.schemas import (
    EXPLAIN_SCHEMA,
    NO_CHART,
    SQL_SCHEMA,
    UNDERSTAND_SCHEMA,
    Chart,
    Explanation,
    SqlDraft,
    Understanding,
)
from pizzapulse.agent.state import AgentState
from pizzapulse.db import (
    DatabaseUnavailableError,
    QueryExecutionError,
    QueryRejectedError,
    QueryResult,
    QueryTimeoutError,
    SQLValidationError,
    StoreScope,
    ValidatedQuery,
    mask_result,
    validate_sql,
)
from pizzapulse.db.masking import redact_text
from pizzapulse.prompts import load_prompt
from pizzapulse.semantic import (
    Catalog,
    DatePhraseError,
    ExampleSelector,
    VisibleStore,
    build_prompt_context,
    find_date_phrases,
    resolve_date_phrase,
    resolve_stores,
)
from pizzapulse.semantic.catalog import StoreAliases
from pizzapulse.semantic.dates import today_in
from pizzapulse.semantic.retrieval import static_prompt_text

logger = logging.getLogger(__name__)

MAX_QUESTION_LENGTH = 1000
DEFAULT_PERIOD = "last 30 days"
_STORES_SQL = "SELECT store_id, store_code, store_name FROM stores ORDER BY store_id"
_SPECIAL_DAYS_SQL = "SELECT name, day FROM special_days ORDER BY day"
_SUMMARY_SQL = "SELECT max(order_date_ist) AS summary_through FROM daily_store_sales"


def _requested_scope(state: AgentState) -> StoreScope:
    """Restrict execution independently of the SQL chosen by the model."""
    authorized = state["scope"]
    stores = state.get("store_filter", [])
    if not stores:
        return authorized
    requested = {store.store_id for store in stores}
    if not requested.issubset(authorized.store_ids):
        raise ValueError("Resolved store outside authorized scope")
    return StoreScope.of(requested)


class Executor(Protocol):
    """What the agent needs from the database layer (``SafeExecutor`` in production)."""

    def run(self, query: ValidatedQuery, scope: StoreScope) -> QueryResult:
        """Run a validated query for a store scope."""
        ...


@dataclass(frozen=True)
class AgentDeps:
    """Everything the nodes depend on, injected so tests can use fakes."""

    llm: LLMClient
    executor: Executor
    catalog: Catalog
    max_rows: int = 500
    max_sql_length: int = 10000
    max_repairs: int = 3
    explain_row_limit: int = 50
    timezone: str = "Asia/Kolkata"
    # Few-shot example choice; None = keyword ranking over the catalog's examples.
    examples: ExampleSelector | None = None
    # Store aliases incl. admin-added nicknames; None = the catalog's stores.yaml aliases.
    store_aliases: Callable[[], Sequence[StoreAliases]] | None = None


def _parse(model: type[BaseModel], data: dict[str, Any]) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise LLMError(f"unexpected {model.__name__} output: {exc.error_count()} errors") from exc


MAX_FOLLOW_UPS = 3
MAX_FOLLOW_UP_CHARS = 120


def clean_follow_ups(suggestions: Sequence[str], question: str) -> list[str]:
    """At most 3 short, distinct suggestions that differ from the question just asked."""
    seen = {" ".join(question.lower().split())}
    out: list[str] = []
    for text in suggestions:
        text = " ".join(str(text).split())
        key = text.lower()
        if not text or len(text) > MAX_FOLLOW_UP_CHARS or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) == MAX_FOLLOW_UPS:
            break
    return out


class AgentNodes:
    """Node implementations bound to their dependencies."""

    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps
        self.tz = ZoneInfo(deps.timezone)
        self.static_context = static_prompt_text(deps.catalog)

    # ------------------------------------------------------------------ helpers
    def _today(self, state: AgentState) -> str:
        now = state["now"]
        return ctx.today_line(now.astimezone(self.tz), today_in(now, self.tz))

    def _llm(
        self,
        step: str,
        user: str,
        schema: dict[str, Any],
        effort: str,
        max_tokens: int,
        *,
        state: AgentState,
        with_schema: bool = True,
    ) -> tuple[dict[str, Any], Any]:
        response = self.deps.llm.complete(
            LLMRequest(
                step=step,
                instructions=load_prompt(step),
                user=user,
                schema=schema,
                static_context=self.static_context if with_schema else "",
                effort=effort,
                max_tokens=max_tokens,
                request_id=state["request_id"],
                previous_sql=tuple(
                    u.model
                    for u in state.get("usage", [])
                    if u.step in ("generate_sql", "repair_sql")
                ),
            )
        )
        return response.data, response.usage

    @staticmethod
    def _llm_failure(exc: LLMError, step: str) -> dict[str, Any]:
        if isinstance(exc, LLMRefusalError):
            return {"route": "refuse", "error_code": "model_refusal"}
        code = "llm_unavailable" if isinstance(exc, LLMUnavailableError) else "internal"
        logger.warning("LLM step %s failed: %s", step, exc)
        return {"route": "fail", "error_code": code}

    def _context_block(self, state: AgentState) -> str:
        return ctx.generation_context(
            self._today(state),
            state["visible_stores"],
            state.get("store_filter", []),
            state.get("date_ranges", []),
            (
                None
                if intent.campaign(state["understanding"].standalone_question or state["question"])
                else state["default_range"]
            ),
            state.get("summary_through"),
        )

    def _after_draft(self, state: AgentState, draft: SqlDraft) -> dict[str, Any]:
        if draft.cannot_answer.strip() or not draft.sql.strip():
            return {
                "draft": draft,
                "route": "refuse",
                "error_code": "cannot_answer",
                "answer": draft.cannot_answer.strip() or messages.REFUSALS["unsupported_data"],
            }
        return {"draft": draft, "last_sql": draft.sql, "route": "validate"}

    # -------------------------------------------------------------------- nodes
    def load_context(self, state: AgentState) -> dict[str, Any]:
        """Scrub the question; load visible stores, special days and summary-table coverage."""
        question, _ = redact_text(state.get("question", "").strip())
        if not question:
            return {"question": question, "route": "refuse", "error_code": "empty_question"}
        if len(question) > MAX_QUESTION_LENGTH:
            return {"question": question, "route": "clarify", "answer": messages.QUESTION_TOO_LONG}
        try:
            run = self.deps.executor.run
            stores = run(validate_sql(_STORES_SQL, max_rows=100), state["scope"])
            days = run(validate_sql(_SPECIAL_DAYS_SQL, max_rows=1000), state["scope"])
        except DatabaseUnavailableError:
            return {"question": question, "route": "fail", "error_code": "db_unavailable"}
        except QueryExecutionError as exc:
            logger.error("could not load context: %s", exc.safe_message)
            return {"question": question, "route": "fail", "error_code": "internal"}
        special: dict[str, list] = {}
        summary_through = self._summary_through(state)
        for name, day in days.rows:
            special.setdefault(name, []).append(day)
        visible = [VisibleStore(int(i), str(c), str(n)) for i, c, n in stores.rows]
        default_range = resolve_date_phrase(DEFAULT_PERIOD, state["now"], tz=self.tz)
        return {
            "question": question,
            "visible_stores": visible,
            "special_days": special,
            "default_range": default_range,
            "summary_through": summary_through,
            "attempts": 0,
            "route": "understand",
        }

    def _summary_through(self, state: AgentState) -> Any:
        """Last IST day in the summary tables (for this scope), or None if unavailable."""
        try:
            result = self.deps.executor.run(validate_sql(_SUMMARY_SQL, max_rows=1), state["scope"])
        except QueryExecutionError as exc:  # e.g. migration 004 not applied yet
            logger.warning("summary tables unavailable: %s", exc.safe_message)
            return None
        return result.rows[0][0] if result.rows else None

    def understand(self, state: AgentState) -> dict[str, Any]:
        """LLM: classify the request and extract store and date mentions."""
        user = ctx.understand_message(
            state["question"], state.get("history", []), self._today(state), state["visible_stores"]
        )
        try:
            data, usage = self._llm("understand", user, UNDERSTAND_SCHEMA, "low", 4000, state=state)
            u: Understanding = _parse(Understanding, data)
        except LLMError as exc:
            return self._llm_failure(exc, "understand")
        update: dict[str, Any] = {"understanding": u, "usage": [usage]}
        if u.intent == "answerable":
            return {**update, "route": "resolve"}
        if u.intent == "ambiguous":
            text = u.clarifying_question.strip() or messages.FAILURES["sql_failed"]
            return {**update, "route": "clarify", "answer": text}
        reason = u.out_of_scope_reason if u.out_of_scope_reason != "none" else "not_store_data"
        return {**update, "route": "refuse", "error_code": reason}

    def resolve(self, state: AgentState) -> dict[str, Any]:
        """Code: map store mentions to visible store ids and date phrases to IST ranges."""
        u = state["understanding"]
        visible = state["visible_stores"]
        names = [s.store_name for s in visible]
        aliases = self.deps.store_aliases() if self.deps.store_aliases else self.deps.catalog.stores
        mentions = [
            m
            for m in u.store_mentions
            if m.strip().casefold() not in {"us", "we", "our", "ours", "me", "my", "mine"}
        ]
        stores = resolve_stores(mentions, visible, aliases)
        if stores.out_of_scope:
            return {
                "route": "clarify",
                "answer": messages.stores_out_of_scope(stores.out_of_scope, names),
            }
        if stores.ambiguous:
            mention, options = stores.ambiguous[0]
            return {"route": "clarify", "answer": messages.store_ambiguous(mention, options)}
        if stores.unknown:
            return {"route": "clarify", "answer": messages.store_unknown(stores.unknown, names)}

        question = u.standalone_question.strip() or state["question"]
        phrases = intent.date_mentions(question, u.date_phrases, find_date_phrases(question))
        ranges = []
        for phrase in dict.fromkeys(p.strip() for p in phrases if p.strip()):
            try:
                ranges.append(
                    resolve_date_phrase(
                        phrase, state["now"], tz=self.tz, special_days=state.get("special_days", {})
                    )
                )
            except DatePhraseError as exc:
                return {"route": "clarify", "answer": messages.date_unclear(phrase, exc.reason)}
        return {
            "store_filter": list(stores.found),
            "date_ranges": ranges,
            "prompt_context": build_prompt_context(
                question, self.deps.catalog, selector=self.deps.examples
            ),
            "route": "generate",
        }

    def generate(self, state: AgentState) -> dict[str, Any]:
        """LLM: write the SQL."""
        question = state["understanding"].standalone_question.strip() or state["question"]
        user = ctx.generate_message(
            self._context_block(state),
            state["prompt_context"].examples_text(),
            state.get("history", []),
            question,
        )
        try:
            data, usage = self._llm("generate_sql", user, SQL_SCHEMA, "medium", 16000, state=state)
            draft: SqlDraft = _parse(SqlDraft, data)
        except LLMError as exc:
            return self._llm_failure(exc, "generate_sql")
        return {**self._after_draft(state, draft), "attempts": 1, "usage": [usage]}

    def validate(self, state: AgentState) -> dict[str, Any]:
        """Code: sqlglot validation and LIMIT."""
        try:
            validated = validate_sql(
                state["draft"].sql, max_rows=self.deps.max_rows, max_length=self.deps.max_sql_length
            )
        except SQLValidationError as exc:
            logger.info("validation rejected attempt %d: %s", state["attempts"], exc)
            return self._retry_or_fail(
                state, f"The safety validator rejected the query: " f"{exc.reason}", "sql_failed"
            )
        question = state["understanding"].standalone_question or state["question"]
        issue = intent.mismatch(question, validated.sql, state.get("date_ranges", []))
        if issue:
            return self._retry_or_fail(state, issue, "sql_failed")
        return {"validated": validated, "route": "execute"}

    def execute(self, state: AgentState) -> dict[str, Any]:
        """Code: run read-only, store-scoped, with timeouts."""
        try:
            result = self.deps.executor.run(state["validated"], _requested_scope(state))
        except QueryTimeoutError:
            return {"route": "fail", "error_code": "timeout"}
        except QueryRejectedError:
            return {"route": "fail", "error_code": "rejected"}
        except DatabaseUnavailableError:
            return {"route": "fail", "error_code": "db_unavailable"}
        except QueryExecutionError as exc:
            logger.info("execution failed on attempt %d: %s", state["attempts"], exc.safe_message)
            return self._retry_or_fail(state, f"PostgreSQL error: {exc.safe_message}", "sql_failed")
        return {"result": result, "route": "mask"}

    def _retry_or_fail(self, state: AgentState, error: str, code: str) -> dict[str, Any]:
        repairs_done = state["attempts"] - 1
        if repairs_done < self.deps.max_repairs:
            return {"last_error": error, "route": "repair"}
        return {"last_error": error, "route": "fail", "error_code": code}

    def repair(self, state: AgentState) -> dict[str, Any]:
        """LLM: fix the SQL using the validator or database error."""
        question = state["understanding"].standalone_question.strip() or state["question"]
        user = ctx.repair_message(
            self._context_block(state), question, state["last_sql"], state["last_error"]
        )
        try:
            data, usage = self._llm("repair_sql", user, SQL_SCHEMA, "medium", 16000, state=state)
            draft: SqlDraft = _parse(SqlDraft, data)
        except LLMError as exc:
            return {**self._llm_failure(exc, "repair_sql"), "attempts": state["attempts"] + 1}
        return {
            **self._after_draft(state, draft),
            "attempts": state["attempts"] + 1,
            "usage": [usage],
        }

    def mask(self, state: AgentState) -> dict[str, Any]:
        """Code: drop PII-looking columns and redact PII patterns before the LLM sees rows."""
        result = state["result"]
        masked = mask_result(result.columns, result.rows)
        if masked.dropped_columns or masked.redacted_cells:
            logger.warning(
                "masked result: dropped=%s redacted_cells=%d",
                masked.dropped_columns,
                masked.redacted_cells,
            )
        return {"masked": masked, "route": "explain"}

    def explain(self, state: AgentState) -> dict[str, Any]:
        """LLM: plain-English answer and chart suggestion, from masked and capped rows."""
        masked, result = state["masked"], state["result"]
        assumptions = self.assumptions(state)
        coverage = self._coverage_warning(state)
        if coverage:
            assumptions.append(coverage)
        shown = masked.rows[: self.deps.explain_row_limit]
        question = state["understanding"].standalone_question.strip() or state["question"]
        user = ctx.explain_message(
            question,
            assumptions,
            masked.columns,
            shown,
            total_rows=len(masked.rows),
            truncated=result.truncated,
        )
        update: dict[str, Any] = {"status": "answered", "assumptions": assumptions, "route": "end"}
        try:
            data, usage = self._llm(
                "explain", user, EXPLAIN_SCHEMA, "low", 4000, state=state, with_schema=False
            )
            explanation: Explanation = _parse(Explanation, data)
        except LLMError as exc:
            logger.warning("explain failed, returning rows without a summary: %s", exc)
            answer = messages.EXPLAIN_FALLBACK
            return {
                **update,
                "answer": f"{answer} {coverage}" if coverage else answer,
                "chart": NO_CHART,
            }
        answer = explanation.answer.strip()
        return {
            **update,
            "answer": f"{answer} {coverage}" if coverage else answer,
            "chart": self._checked_chart(explanation.chart, masked.columns),
            "follow_ups": clean_follow_ups(explanation.follow_ups, question),
            "usage": [usage],
        }

    def _coverage_warning(self, state: AgentState) -> str:
        """Report the latest observed order date for the requested stores and periods."""
        periods = state.get("date_ranges", [])
        if not periods:
            return ""
        scope = _requested_scope(state)
        unknown = "Data coverage could not be established for all requested stores."
        gaps = False
        for period in periods:
            # Count observed days, not orders. A quiet day can also mean missing input.
            sql = (
                "SELECT store_id, max(order_date_ist) AS orders_through, "
                "count(DISTINCT order_date_ist) FILTER (WHERE "
                f"{period.sql_condition()}) AS observed_days FROM orders GROUP BY store_id"
            )
            try:
                result = self.deps.executor.run(
                    validate_sql(sql, max_rows=len(scope.store_ids)), scope
                )
            except (QueryExecutionError, DatabaseUnavailableError):
                return unknown
            if result.truncated or {row[0] for row in result.rows} != set(scope.store_ids):
                return unknown
            if any(not isinstance(row[1], date) for row in result.rows):
                return unknown
            through = min(row[1] for row in result.rows)
            if period.last_day > through:
                return (
                    "Data may be incomplete. The latest available order date for at least "
                    f"one requested store is {through:%d %b %Y}."
                )
            gaps |= any(row[2] < period.days for row in result.rows)
        if gaps:
            return (
                "Data may be incomplete. At least one store has days with no recorded "
                "orders. These may be zero-sales days or missing data."
            )
        return ""

    @staticmethod
    def _checked_chart(chart: Chart, columns: tuple[str, ...]) -> Chart:
        if chart.type == "none":
            return NO_CHART
        if chart.x not in columns or not chart.y or not set(chart.y) <= set(columns):
            return NO_CHART
        if chart.type == "pie" and len(chart.y) != 1:
            return Chart(type="bar", x=chart.x, y=chart.y)
        return chart

    @staticmethod
    def assumptions(state: AgentState) -> list[str]:
        """Date definitions first (from code), then the SQL writer's assumptions."""
        items = [r.assumption() for r in state.get("date_ranges", [])]
        draft = state.get("draft")
        if draft is not None:
            items += [a.strip() for a in draft.assumptions if a.strip()]
        return list(dict.fromkeys(items))

    # ---------------------------------------------------------------- terminals
    def clarify(self, state: AgentState) -> dict[str, Any]:
        """Terminal: ask the manager a question."""
        return {"status": "clarify", "route": "end"}

    def refuse(self, state: AgentState) -> dict[str, Any]:
        """Terminal: a fixed, polite refusal (or the SQL writer's own explanation)."""
        code = state.get("error_code", "not_store_data")
        answer = state.get("answer") if code == "cannot_answer" else None
        return {
            "status": "refused",
            "route": "end",
            "answer": answer or messages.REFUSALS.get(code, messages.REFUSALS["not_store_data"]),
        }

    def fail(self, state: AgentState) -> dict[str, Any]:
        """Terminal: a friendly failure message; details stay in the server logs."""
        code = state.get("error_code", "internal")
        logger.warning(
            "request %s failed: %s (last error: %s)",
            state.get("request_id"),
            code,
            state.get("last_error"),
        )
        return {
            "status": "failed",
            "route": "end",
            "answer": messages.FAILURES.get(code, messages.FAILURES["internal"]),
        }
