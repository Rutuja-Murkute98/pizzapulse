"""Rebuild the summary tables (daily_store_sales, hourly_store_orders, daily_item_sales).

    python -m data.refresh_rollups               # every complete day (before today, IST)
    python -m data.refresh_rollups --days 3      # only the last 3 complete days (nightly job)

Only complete IST days are summarised, so the agent never reads a half-finished "today" from
the summary tables (it uses the orders table for today).

``data.load`` already refreshes them after every load. Runs as the admin/owner role
(``POSTGRES_*`` env vars, read from ``.env`` if present), because only the owner may call
``analytics.refresh_rollups()``.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

from data.load import admin_conninfo_from_env

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def refresh_range(days: int | None, today: date | None = None) -> tuple[date | None, date]:
    """[from, to) for the refresh: complete IST days only (``to`` is today, exclusive)."""
    today = today or datetime.now(IST).date()
    if days is None:
        return None, today
    if days < 1:
        raise ValueError("--days must be at least 1")
    return today - timedelta(days=days), today


def refresh(conn: psycopg.Connection, start: date | None, end: date | None) -> int:
    """Rebuild the summary rows for [start, end) in one transaction; returns store-days."""
    with conn.transaction():
        row = conn.execute("SELECT analytics.refresh_rollups(%s, %s)", (start, end)).fetchone()
    return int(row[0]) if row else 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, help="only the last N complete IST days")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    load_dotenv()
    start, end = refresh_range(args.days)
    with psycopg.connect(admin_conninfo_from_env()) as conn:
        n = refresh(conn, start, end)
    logger.info("refreshed %d store-days (%s to before %s)", n, start or "start", end)
    return 0


if __name__ == "__main__":
    sys.exit(main())
