"""Create demo manager accounts (dev / demo only).

    python -m data.seed_managers

Runs as the admin role (POSTGRES_* env vars). The password for every demo account comes from
DEMO_MANAGER_PASSWORD in .env; it is stored only as a salted hash. Re-running replaces the
demo accounts and their store access; other accounts are untouched.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Sequence

import psycopg
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

from data.load import LoadError, admin_conninfo_from_env

logger = logging.getLogger(__name__)

# username, display name, role, store ids (see data/reference.py)
DEMO_MANAGERS: tuple[tuple[str, str, str, tuple[int, ...]], ...] = (
    ("banjara.manager", "Priya Reddy", "store_manager", (1,)),
    ("gachibowli.manager", "Karthik Rao", "store_manager", (3,)),
    ("area.west", "Ananya Sharma", "area_manager", (1, 2, 3, 4, 5, 10)),
    ("area.east", "Imran Khan", "area_manager", (6, 7, 8, 9)),
    # approves sign-ups on /admin/approvals; sees no store data
    ("admin", "PizzaPulse Admin", "admin", ()),
)
MIN_PASSWORD_LENGTH = 12


def seed(conn: psycopg.Connection, password: str) -> int:
    """Replace the demo accounts. Returns how many were written."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise LoadError(f"DEMO_MANAGER_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters")
    with conn.transaction(), conn.cursor() as cur:
        for username, display_name, role, store_ids in DEMO_MANAGERS:
            cur.execute("DELETE FROM app.managers WHERE lower(username) = lower(%s)", (username,))
            cur.execute(
                "INSERT INTO app.managers (username, display_name, password_hash, manager_role) "
                "VALUES (%s, %s, %s, %s) RETURNING manager_id",
                (username, display_name, generate_password_hash(password), role),
            )
            row = cur.fetchone()
            assert row is not None
            cur.executemany(
                "INSERT INTO app.manager_stores (manager_id, store_id) VALUES (%s, %s)",
                [(row[0], sid) for sid in store_ids],
            )
            logger.info("seeded %-20s stores=%s", username, list(store_ids))
    return len(DEMO_MANAGERS)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    load_dotenv()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(message)s")
    password = os.getenv("DEMO_MANAGER_PASSWORD", "")
    try:
        with psycopg.connect(admin_conninfo_from_env()) as conn:
            seed(conn, password)
    except (LoadError, psycopg.Error) as exc:
        logger.error("seeding failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
