"""Sanity checks for a loaded dataset: integrity rules, realism ranges and reports.

    python -m data.sanity                  # all checks + distribution reports
    python -m data.sanity --integrity-only # only the hard rules (used by tests)

Exit code 1 if any integrity rule is violated or any realism metric is out of range.
Runs as the admin role (bypasses RLS) using the POSTGRES_* env vars.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass

import psycopg
from dotenv import load_dotenv

from data.load import LoadError, admin_conninfo_from_env

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IntegrityRule:
    """A query that counts rows violating a rule (must return 0)."""

    name: str
    sql: str


@dataclass(frozen=True)
class RealismCheck:
    """A query returning one number that should fall in [low, high] (NULL = not applicable)."""

    name: str
    sql: str
    low: float
    high: float


@dataclass(frozen=True)
class CheckResult:
    """Outcome of one rule or realism check."""

    name: str
    passed: bool
    value: float | None
    detail: str


INTEGRITY_RULES: tuple[IntegrityRule, ...] = (
    IntegrityRule(
        "subtotal equals sum of line totals",
        """
        SELECT count(*) FROM analytics.orders o
        JOIN (SELECT order_id, sum(line_total) AS s FROM analytics.order_items GROUP BY order_id) i
          USING (order_id)
        WHERE o.items_subtotal <> i.s""",
    ),
    IntegrityRule(
        "every order has items",
        """
        SELECT count(*) FROM analytics.orders o
        WHERE NOT EXISTS (SELECT 1 FROM analytics.order_items i WHERE i.order_id = o.order_id)""",
    ),
    IntegrityRule(
        "delivery orders <-> deliveries rows",
        """
        SELECT count(*) FROM analytics.orders o
        LEFT JOIN analytics.deliveries d USING (order_id)
        WHERE (o.fulfilment_type = 'delivery') <> (d.order_id IS NOT NULL)""",
    ),
    IntegrityRule(
        "order status matches delivery status",
        """
        SELECT count(*) FROM analytics.orders o JOIN analytics.deliveries d USING (order_id)
        WHERE (o.status = 'completed') <> (d.delivery_status = 'delivered')
           OR (o.cancel_reason = 'delivery_failed') <> (d.delivery_status = 'failed')""",
    ),
    IntegrityRule(
        "dine-in only at dine-in stores",
        """
        SELECT count(*) FROM analytics.orders o JOIN analytics.stores s USING (store_id)
        WHERE o.fulfilment_type = 'dine_in' AND s.store_format <> 'dine_in'""",
    ),
    IntegrityRule(
        "no walk-ins at delivery-only stores",
        """
        SELECT count(*) FROM analytics.orders o JOIN analytics.stores s USING (store_id)
        WHERE o.channel = 'walk_in' AND s.store_format = 'delivery_only'""",
    ),
    IntegrityRule(
        "no orders before the store opened",
        """
        SELECT count(*) FROM analytics.orders o JOIN analytics.stores s USING (store_id)
        WHERE o.order_date_ist < s.opened_on""",
    ),
    IntegrityRule(
        "customer signed up before ordering",
        """
        SELECT count(*) FROM analytics.orders o JOIN analytics.customers c USING (customer_id)
        WHERE c.signup_date > o.order_date_ist""",
    ),
    IntegrityRule(
        "rider employed on the order date",
        """
        SELECT count(*) FROM analytics.deliveries d
        JOIN analytics.orders o USING (order_id)
        JOIN analytics.staff s ON s.staff_id = d.rider_staff_id
        WHERE s.staff_role <> 'delivery_rider'
           OR s.hired_on > o.order_date_ist
           OR (s.left_on IS NOT NULL AND s.left_on < o.order_date_ist)""",
    ),
    IntegrityRule(
        "menu item on sale on the order date",
        """
        SELECT count(*) FROM analytics.order_items i
        JOIN analytics.orders o USING (order_id)
        JOIN analytics.menu_items m USING (menu_item_id)
        WHERE m.launched_on > o.order_date_ist
           OR (m.discontinued_on IS NOT NULL AND o.order_date_ist > m.discontinued_on)""",
    ),
    IntegrityRule(
        "promotion valid for the order",
        """
        SELECT count(*) FROM analytics.orders o JOIN analytics.promotions p USING (promotion_id)
        WHERE o.order_date_ist NOT BETWEEN p.starts_on AND p.ends_on
           OR (p.store_id IS NOT NULL AND p.store_id <> o.store_id)
           OR o.items_subtotal < p.min_order_value""",
    ),
    IntegrityRule(
        "discount only with a promotion",
        """
        SELECT count(*) FROM analytics.orders
        WHERE (discount_amount > 0) <> (promotion_id IS NOT NULL)""",
    ),
    IntegrityRule(
        "every customer has exactly one contact row",
        """
        SELECT count(*) FROM analytics.customers c
        FULL JOIN pii.customer_contacts p USING (customer_id)
        WHERE c.customer_id IS NULL OR p.customer_id IS NULL""",
    ),
    IntegrityRule(
        "every staff member has exactly one contact row",
        """
        SELECT count(*) FROM analytics.staff s
        FULL JOIN pii.staff_contacts p USING (staff_id)
        WHERE s.staff_id IS NULL OR p.staff_id IS NULL""",
    ),
    IntegrityRule(
        "no PII-looking text in analytics localities",
        r"""
        SELECT count(*) FROM (
            SELECT home_locality AS v FROM analytics.customers
            UNION ALL SELECT delivery_locality FROM analytics.deliveries
        ) t WHERE v ~ '[0-9]' OR v ~ '@'""",
    ),
)

_DAILY = """
    WITH daily AS (
        SELECT order_date_ist AS d, count(*) AS n FROM analytics.orders GROUP BY 1
    )"""

REALISM_CHECKS: tuple[RealismCheck, ...] = (
    RealismCheck(
        "cancellation rate %",
        """
        SELECT 100.0 * avg((status = 'cancelled')::int) FROM analytics.orders""",
        2,
        8,
    ),
    RealismCheck(
        "average order value, INR (completed)",
        """
        SELECT avg(total_amount) FROM analytics.orders WHERE status = 'completed'""",
        450,
        850,
    ),
    RealismCheck(
        "delivery share of orders %",
        """
        SELECT 100.0 * avg((fulfilment_type = 'delivery')::int) FROM analytics.orders""",
        45,
        75,
    ),
    RealismCheck(
        "average delivery time, minutes",
        """
        SELECT avg(extract(epoch FROM d.delivered_at - o.ordered_at) / 60)
        FROM analytics.deliveries d JOIN analytics.orders o USING (order_id)
        WHERE d.delivery_status = 'delivered'""",
        22,
        40,
    ),
    RealismCheck(
        "late deliveries %",
        """
        SELECT 100.0 * avg((d.delivered_at - o.ordered_at
                            > make_interval(mins => d.promised_minutes))::int)
        FROM analytics.deliveries d JOIN analytics.orders o USING (order_id)
        WHERE d.delivery_status = 'delivered'""",
        10,
        35,
    ),
    RealismCheck(
        "weekend / weekday orders per day",
        _DAILY + """
        SELECT avg(n) FILTER (WHERE extract(isodow FROM d) >= 6)
             / avg(n) FILTER (WHERE extract(isodow FROM d) < 6) FROM daily""",
        1.1,
        1.6,
    ),
    RealismCheck(
        "busiest hour of day (IST)",
        """
        SELECT order_hour_ist FROM analytics.orders GROUP BY 1 ORDER BY count(*) DESC LIMIT 1""",
        19,
        21,
    ),
    RealismCheck(
        "New Year's Eve / December average",
        _DAILY + """
        SELECT max(n) FILTER (WHERE d = '2025-12-31')
             / avg(n) FILTER (WHERE d BETWEEN '2025-12-01' AND '2025-12-30') FROM daily""",
        1.5,
        3.0,
    ),
    RealismCheck(
        "Sankranti / January average",
        _DAILY + """
        SELECT max(n) FILTER (WHERE d = '2026-01-15')
             / avg(n) FILTER (WHERE d BETWEEN '2026-01-02' AND '2026-01-31'
                              AND d NOT IN ('2026-01-14', '2026-01-15', '2026-01-26'))
        FROM daily""",
        0.5,
        0.9,
    ),
    RealismCheck(
        "orders using a promotion %",
        """
        SELECT 100.0 * avg((promotion_id IS NOT NULL)::int) FROM analytics.orders""",
        3,
        25,
    ),
    RealismCheck(
        "veg share of pizzas sold %",
        """
        SELECT 100.0 * sum(i.quantity) FILTER (WHERE m.is_veg) / sum(i.quantity)
        FROM analytics.order_items i JOIN analytics.menu_items m USING (menu_item_id)
        WHERE m.category = 'pizza'""",
        40,
        65,
    ),
    RealismCheck(
        "Kokapet first week / September (ramp-up)",
        """
        WITH k AS (SELECT order_date_ist AS d, count(*) AS n FROM analytics.orders
                   WHERE store_id = 10 GROUP BY 1)
        SELECT avg(n) FILTER (WHERE d BETWEEN '2026-06-01' AND '2026-06-07')
             / avg(n) FILTER (WHERE d BETWEEN '2026-09-01' AND '2026-09-30') FROM k""",
        0.3,
        0.8,
    ),
    RealismCheck(
        "repeat customers % (2+ orders)",
        """
        SELECT 100.0 * avg((n >= 2)::int) FROM (
            SELECT count(*) AS n FROM analytics.orders WHERE customer_id IS NOT NULL
            GROUP BY customer_id) t""",
        40,
        95,
    ),
)

REPORTS: tuple[tuple[str, str], ...] = (
    (
        "Row counts",
        """
        SELECT 'stores', count(*) FROM analytics.stores UNION ALL
        SELECT 'menu_items', count(*) FROM analytics.menu_items UNION ALL
        SELECT 'promotions', count(*) FROM analytics.promotions UNION ALL
        SELECT 'special_days', count(*) FROM analytics.special_days UNION ALL
        SELECT 'customers', count(*) FROM analytics.customers UNION ALL
        SELECT 'staff', count(*) FROM analytics.staff UNION ALL
        SELECT 'orders', count(*) FROM analytics.orders UNION ALL
        SELECT 'order_items', count(*) FROM analytics.order_items UNION ALL
        SELECT 'deliveries', count(*) FROM analytics.deliveries UNION ALL
        SELECT 'pii.customer_contacts', count(*) FROM pii.customer_contacts UNION ALL
        SELECT 'pii.staff_contacts', count(*) FROM pii.staff_contacts""",
    ),
    (
        "Date range (IST)",
        """
        SELECT min(order_date_ist), max(order_date_ist), count(DISTINCT order_date_ist)
        FROM analytics.orders""",
    ),
    (
        "Orders and revenue per store (completed)",
        """
        SELECT s.store_name, count(*) AS orders,
               round(sum(o.total_amount) FILTER (WHERE o.status = 'completed')) AS revenue_inr,
               round(avg(o.total_amount) FILTER (WHERE o.status = 'completed')) AS aov_inr
        FROM analytics.orders o JOIN analytics.stores s USING (store_id)
        GROUP BY s.store_name ORDER BY orders DESC""",
    ),
    (
        "Average orders per day by weekday",
        """
        SELECT to_char(d, 'Dy') AS weekday, round(avg(n)) AS avg_orders FROM (
            SELECT order_date_ist AS d, count(*) AS n FROM analytics.orders GROUP BY 1) t
        GROUP BY extract(isodow FROM d), 1 ORDER BY extract(isodow FROM d)""",
    ),
    (
        "Orders by hour (IST)",
        """
        SELECT order_hour_ist, count(*) FROM analytics.orders GROUP BY 1 ORDER BY 1""",
    ),
    (
        "Orders and revenue by month",
        """
        SELECT to_char(order_date_ist, 'YYYY-MM') AS month, count(*) AS orders,
               round(sum(total_amount) FILTER (WHERE status = 'completed')) AS revenue_inr
        FROM analytics.orders GROUP BY 1 ORDER BY 1""",
    ),
    (
        "Special days vs 28-day average",
        """
        WITH daily AS (SELECT order_date_ist AS d, count(*) AS n FROM analytics.orders GROUP BY 1)
        SELECT sd.day, sd.name, dl.n AS orders,
               round(dl.n / (SELECT avg(n) FROM daily x
                             WHERE x.d BETWEEN sd.day - 28 AND sd.day - 1), 2) AS vs_avg
        FROM analytics.special_days sd JOIN daily dl ON dl.d = sd.day ORDER BY sd.day""",
    ),
    (
        "Channel x fulfilment (% of orders)",
        """
        SELECT channel, fulfilment_type,
               round(100.0 * count(*) / sum(count(*)) OVER (), 1) AS pct
        FROM analytics.orders GROUP BY 1, 2 ORDER BY 3 DESC""",
    ),
    (
        "Promotion usage",
        """
        SELECT p.promo_code, count(o.order_id) AS orders, round(sum(o.discount_amount)) AS disc_inr
        FROM analytics.promotions p LEFT JOIN analytics.orders o USING (promotion_id)
        GROUP BY p.promo_code ORDER BY orders DESC""",
    ),
    (
        "Cancellations by reason",
        """
        SELECT cancel_reason, count(*) FROM analytics.orders WHERE status = 'cancelled'
        GROUP BY 1 ORDER BY 2 DESC""",
    ),
)


def _scalar(cur: psycopg.Cursor, query: str) -> float | None:
    cur.execute(query)
    row = cur.fetchone()
    return None if row is None or row[0] is None else float(row[0])


def run_integrity(cur: psycopg.Cursor) -> list[CheckResult]:
    """Run every integrity rule; each must find 0 violating rows."""
    results = []
    for rule in INTEGRITY_RULES:
        violations = _scalar(cur, rule.sql) or 0.0
        results.append(
            CheckResult(rule.name, violations == 0, violations, f"{violations:.0f} violating rows")
        )
    return results


def run_realism(cur: psycopg.Cursor) -> list[CheckResult]:
    """Run every realism check; NULL (not applicable to this date range) counts as a pass."""
    results = []
    for check in REALISM_CHECKS:
        value = _scalar(cur, check.sql)
        if value is None:
            results.append(CheckResult(check.name, True, None, "n/a for this date range"))
            continue
        ok = check.low <= value <= check.high
        results.append(
            CheckResult(
                check.name, ok, value, f"{value:.2f} (expected {check.low:g}-{check.high:g})"
            )
        )
    return results


def log_reports(cur: psycopg.Cursor) -> None:
    """Log the distribution reports as simple text tables."""
    for title, query in REPORTS:
        cur.execute(query)
        logger.info("---- %s", title)
        for row in cur.fetchall():
            logger.info("    %s", " | ".join("" if v is None else str(v) for v in row))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns a process exit code."""
    load_dotenv()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(message)s")
    parser = argparse.ArgumentParser(description="Sanity-check the loaded dataset.")
    parser.add_argument("--integrity-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        with psycopg.connect(admin_conninfo_from_env()) as conn, conn.cursor() as cur:
            results = run_integrity(cur)
            if not args.integrity_only:
                results += run_realism(cur)
                log_reports(cur)
    except (LoadError, psycopg.Error) as exc:
        logger.error("sanity check failed to run: %s", exc)
        return 1

    logger.info("---- Checks")
    for r in results:
        logger.info("  %s  %-45s %s", "PASS" if r.passed else "FAIL", r.name, r.detail)
    failed = [r for r in results if not r.passed]
    logger.info("%d checks, %d failed", len(results), len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
