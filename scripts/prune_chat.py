"""Preview or prune expired chat history from a separate maintenance process."""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Sequence

import psycopg

logger = logging.getLogger(__name__)
_EXPIRED = "created_at < CURRENT_TIMESTAMP - INTERVAL '90 days'"


def prune(conn: psycopg.Connection, *, apply: bool = False) -> int:
    """Return eligible or deleted turns. The caller owns the transaction."""
    if apply:
        return conn.execute("DELETE FROM app.chat_turns WHERE " + _EXPIRED).rowcount
    row = conn.execute("SELECT count(*) FROM app.chat_turns WHERE " + _EXPIRED).fetchone()
    assert row is not None
    return int(row[0])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Delete expired turns")
    args = parser.parse_args(argv)
    url = os.getenv("CHAT_MAINTENANCE_DATABASE_URL")
    if not url:
        logger.error("Set CHAT_MAINTENANCE_DATABASE_URL in the maintenance process only.")
        return 2
    try:
        with psycopg.connect(url, connect_timeout=10) as conn:
            conn.execute("SET LOCAL lock_timeout = '5s'")
            conn.execute("SET LOCAL statement_timeout = '60s'")
            count = prune(conn, apply=args.apply)
    except psycopg.Error as exc:
        logger.error("Chat maintenance failed (SQLSTATE %s).", exc.sqlstate)
        return 1
    logger.info("%s %d expired chat turns.", "Deleted" if args.apply else "Would delete", count)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
