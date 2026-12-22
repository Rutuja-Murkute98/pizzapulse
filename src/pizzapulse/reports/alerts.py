"""Alerts: one metric from ``metrics.yaml``, per store, against a threshold. No LLM involved.

The SQL is built only from the catalog's metric definition and a resolved date range (both
trusted, server-side), then still goes through ``validate_sql`` and the read-only executor
under the manager's row-level security, like every other query.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pizzapulse.semantic.catalog import Catalog, Metric
from pizzapulse.semantic.dates import DateRange

PERIODS = ("yesterday", "last 7 days")
COMPARATORS = ("above", "below")
MAX_BODY = 4000

# Metrics an alert can watch: simple aggregates over orders (so they can be split by store and
# filtered by order date). Full-query metrics (new / repeat customers) are left out.
_ORDERS_ALIAS = re.compile(r"\borders o\b")


@dataclass(frozen=True)
class AlertHit:
    """One store whose value crossed the threshold."""

    store: str
    value: Decimal


def alert_metrics(catalog: Catalog) -> tuple[Metric, ...]:
    """The metrics alerts may use, in catalog order."""
    return tuple(
        m
        for m in catalog.metrics
        if m.query is None and m.select and m.from_ and _ORDERS_ALIAS.search(m.from_)
    )


def alert_sql(metric: Metric, period: DateRange) -> str:
    """``store, <metric>`` per store for the period (validated again before it runs)."""
    if metric.query is not None or not (metric.select and metric.from_ and metric.where):
        raise ValueError(f"metric {metric.key!r} can't be used in an alert")
    # Aggregate before the outer join so COUNT(*) never counts a placeholder row.
    additive = metric.unit == "count" or metric.key in {
        "revenue",
        "gross_sales",
        "amount_collected",
        "item_revenue",
        "discount_given",
    }
    value = "COALESCE(t.amount, 0)" if additive else "t.amount"
    return (
        f"SELECT s.store_name AS store, {value} AS {metric.key} "
        "FROM stores s LEFT JOIN ("
        f"SELECT o.store_id, {metric.select} AS amount FROM {metric.from_} "
        f"WHERE ({metric.where}) AND {period.sql_condition('o.order_date_ist')} "
        "GROUP BY o.store_id) t ON t.store_id = s.store_id ORDER BY s.store_name"
    )


def crossed(value: Decimal, comparator: str, threshold: Decimal) -> bool:
    """True when ``value`` is above / below ``threshold``."""
    if comparator == "above":
        return value > threshold
    if comparator == "below":
        return value < threshold
    raise ValueError(f"unknown comparator {comparator!r}")


def evaluate(rows: Sequence[Sequence[Any]], comparator: str, threshold: Decimal) -> list[AlertHit]:
    """Stores (rows of ``store, value``) that crossed the threshold. Empty values are skipped."""
    hits = []
    for store, value in rows:
        if value is None:
            continue
        number = Decimal(str(value))
        if crossed(number, comparator, threshold):
            hits.append(AlertHit(str(store), number))
    return hits


def format_value(value: Decimal, unit: str) -> str:
    """A metric value for people, e.g. ``₹12,345``, ``18.4%``, ``32.5 min``."""
    if unit == "INR":
        return f"₹{value:,.0f}"
    if unit == "percent":
        return f"{value.normalize():f}%" if value == value.to_integral() else f"{value:.1f}%"
    if unit == "minutes":
        return f"{value:.1f} min"
    if unit == "count":
        return f"{value:,.0f}"
    return f"{value:.2f}"


def alert_message(
    metric: Metric,
    period: DateRange,
    comparator: str,
    threshold: Decimal,
    hits: Sequence[AlertHit],
) -> tuple[str, str]:
    """(title, body) of the notification for a triggered alert."""
    limit = format_value(threshold, metric.unit)
    stores = "1 store" if len(hits) == 1 else f"{len(hits)} stores"
    title = f"{metric.label} {comparator} {limit} at {stores}"[:120]
    lines = [f"{metric.label} for {period.label} was {comparator} your limit of {limit}:"]
    lines += [f"• {h.store}: {format_value(h.value, metric.unit)}" for h in hits]
    if any(hit.value == 0 for hit in hits):
        lines.append("Zero may reflect missing data. Check data freshness before acting.")
    if period.partial:
        lines.append("(Today isn't over yet, so today's figures are partial.)")
    body = "\n".join(lines)
    return title, body[:MAX_BODY]
