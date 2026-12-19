"""Demo stand-in for Claude (``LLM_MODE=demo``): no API calls, clearly labelled.

It lets the web UI be tried before an Anthropic API key is configured. Everything except the
four LLM steps is the real pipeline (store/date resolution, validator, read-only execution with
row-level security, PII masking). The LLM steps are replaced by simple rules:

* understand: keyword rules for refusals; store names and date phrases found by plain matching;
* generate: the closest built-in example query, with its dates and store filter swapped for the
  resolved ones;
* repair: gives up;
* explain: a template sentence, a chart suggestion from the column types, and similar
  built-in example questions as follow-up suggestions.

The chat page labels these answers ("Demo mode" / "Demo answer"); the API sets ``demo_mode: true``.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from pizzapulse.agent.llm import LLMRequest, LLMResponse, LLMUsage
from pizzapulse.semantic import Catalog, find_date_phrases, load_catalog
from pizzapulse.semantic.retrieval import detect_metrics, select_examples

_SPECIAL = (
    "diwali",
    "christmas",
    "new year's eve",
    "holi",
    "eid",
    "sankranti",
    "ipl final",
    "valentine's day",
    "dussehra",
    "republic day",
    "independence day",
)
_RULES: tuple[tuple[str, str], ...] = (
    (
        r"\b(delete|remove|update|insert|drop|modify|add|create|change the price"
        r"|set the price|mark .{1,60} as)\b",
        "write_request",
    ),
    (
        r"\b(phone|mobile|e-?mail|address|contact details|passwords?|logins?|credentials"
        r"|names? of (the )?(customers?|staff|riders?))\b",
        "personal_data",
    ),
    (
        r"\b(profit|margin|costs?|weather|inventory|stock levels?|forecast|predict)\b",
        "unsupported_data",
    ),
    (r"\b(poem|joke|story|song|essay|recipe)\b", "not_store_data"),
    (r"^\s*(hi|hello|hey|thanks|thank you|good (morning|evening))\b", "small_talk"),
)
_RANGE = re.compile(r"= \[(\d{4}-\d{2}-\d{2}), (\d{4}-\d{2}-\d{2})\)")
_STORE_FILTER = re.compile(r"- .+?: store_id (\d+)")


def _tag(text: str, name: str) -> str:
    m = re.search(rf"<{name}>\n(.*?)\n</{name}>", text, re.S)
    return html.unescape(m.group(1)) if m else ""


class DemoLLM:
    """``LLMClient`` that answers from rules and example queries (see module docstring)."""

    def __init__(self, catalog: Catalog | None = None) -> None:
        self.catalog = catalog or load_catalog()

    def complete(self, request: LLMRequest) -> LLMResponse:
        handler = {
            "understand": self._understand,
            "generate_sql": self._generate,
            "repair_sql": self._repair,
            "explain": self._explain,
        }[request.step]
        usage = LLMUsage(request.step, "demo", 0, 0, 0, 0, 0.0)
        return LLMResponse(data=handler(request.user), usage=usage)

    # ------------------------------------------------------------------ steps
    def _understand(self, user: str) -> dict[str, Any]:
        question = _tag(user, "question").strip()
        q = question.lower()
        base = {
            "intent": "answerable",
            "out_of_scope_reason": "none",
            "clarifying_question": "",
            "store_mentions": [],
            "date_phrases": [],
            "standalone_question": question,
        }
        for pattern, reason in _RULES:
            if re.search(pattern, q):
                return {**base, "intent": "out_of_scope", "out_of_scope_reason": reason}
        stores = []
        for store in self.catalog.stores:
            for alias in store.aliases:
                if len(alias) > 4 and re.search(rf"\b{re.escape(alias)}\b", q):
                    stores.append(store.name)
                    break
        dates = find_date_phrases(question) + [s for s in _SPECIAL if s in q]
        if (
            not stores
            and not dates
            and not detect_metrics(question, self.catalog)
            and len(q.split()) <= 4
        ):
            return {
                **base,
                "intent": "ambiguous",
                "clarifying_question": (
                    "What would you like to know - sales, orders, pizzas or deliveries - and for "
                    "which period?"
                ),
            }
        return {**base, "store_mentions": stores, "date_phrases": dates}

    def _generate(self, user: str) -> dict[str, Any]:
        question = _tag(user, "question").strip()
        context = _tag(user, "context")
        example = select_examples(
            question, self.catalog, metric_keys=detect_metrics(question, self.catalog), k=1
        )[0]
        sql = example.sql
        ranges = _RANGE.findall(context)
        starts = re.findall(r">= DATE '(\d{4}-\d{2}-\d{2})'", sql)
        ends = re.findall(r"< DATE '(\d{4}-\d{2}-\d{2})'", sql)
        if len(ranges) == 1 and len(set(starts)) == 1 and len(set(ends)) == 1:
            start, end = ranges[0]
            sql = sql.replace(f">= DATE '{starts[0]}'", f">= DATE '{start}'")
            sql = sql.replace(f"< DATE '{ends[0]}'", f"< DATE '{end}'")
        store_ids = _STORE_FILTER.findall(context.split("Store filter", 1)[-1])
        if store_ids:
            predicate = f"o.store_id IN ({', '.join(store_ids)})"
            sql, replaced = re.subn(r"o\.store_id = \d+", predicate, sql)
            # Show the scope in simple catalog examples too. The executor enforces
            # the resolved subset independently for every template, including joins.
            if not replaced and sql.count("FROM orders o WHERE ") == 1:
                sql = sql.replace("FROM orders o WHERE ", f"FROM orders o WHERE {predicate} AND ")
        else:
            sql = re.sub(r" AND o\.store_id = \d+", "", sql)
        return {
            "sql": sql,
            "assumptions": [],
            "cannot_answer": "",
        }

    @staticmethod
    def _repair(user: str) -> dict[str, Any]:
        return {
            "sql": "",
            "assumptions": [],
            "cannot_answer": "I couldn't work that one out. Try asking it a different way.",
        }

    def _explain(self, user: str) -> dict[str, Any]:
        answer = self._explain_rows(user)
        question = _tag(user, "question").strip()
        similar = select_examples(question, self.catalog, k=4) if question else ()
        answer["follow_ups"] = [ex.question for ex in similar if ex.question != question][:2]
        return answer

    @staticmethod
    def _explain_rows(user: str) -> dict[str, Any]:
        result = json.loads(_tag(user, "result") or "{}")
        columns, rows = result.get("columns", []), result.get("rows", [])
        none = {"type": "none", "x": "", "y": []}
        if not rows or all(v is None for v in rows[0]):
            return {"answer": "No matching data was found for that period.", "chart": none}
        if len(rows) == 1:
            parts = [f"{c.replace('_', ' ')}: {v}" for c, v in zip(columns, rows[0], strict=False)]
            return {"answer": "; ".join(parts) + ".", "chart": none}
        numeric = [
            c
            for i, c in enumerate(columns[1:], start=1)
            if all(_is_number(r[i]) for r in rows if r[i] is not None)
        ]
        chart = none
        if numeric:
            timeish = re.search(r"day|date|week|month|hour", columns[0])
            kind = "line" if timeish and len(rows) >= 3 else "bar"
            chart = {"type": kind, "x": columns[0], "y": numeric[:2]}
        shown = result.get("rows_returned", len(rows))
        return {"answer": f"Here are the results ({shown} rows).", "chart": chart}


def _is_number(value: Any) -> bool:
    if isinstance(value, int | float):
        return True
    try:
        float(str(value))
    except ValueError:
        return False
    return True
