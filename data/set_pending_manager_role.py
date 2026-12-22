"""Set a manager's role while the request is still pending.

This narrowly scoped maintenance command does not approve the account or alter store access.
Run from the project root with
``python -m data.set_pending_manager_role <username> --database <database> --role store_manager``.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import psycopg
from dotenv import load_dotenv

from data.load import admin_conninfo_from_env

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    """Change only the named pending account between manager roles."""
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--role", required=True, choices=("store_manager", "area_manager"))
    parser.add_argument("--database", required=True, help="Must match POSTGRES_DB")
    args = parser.parse_args(argv)
    username = args.username.strip().lower()
    if os.getenv("POSTGRES_DB") != args.database:
        logger.error("refusing to run: POSTGRES_DB must match --database")
        return 2
    try:
        with psycopg.connect(admin_conninfo_from_env()) as conn, conn.transaction():
            row = conn.execute(
                "SELECT manager_id, approval_status, manager_role "
                "FROM app.managers WHERE lower(username) = %s FOR UPDATE",
                (username,),
            ).fetchone()
            if row is None:
                raise ValueError("target account was not found; no changes made")
            manager_id, status, role = row
            if status != "pending":
                raise ValueError("target account is no longer pending; no changes made")
            if role == args.role:
                logger.info("Target is already assigned the requested role; no change needed.")
                return 0
            if role not in ("area_manager", "store_manager"):
                raise ValueError("target role changed unexpectedly; no changes made")
            conn.execute(
                "UPDATE app.managers SET manager_role = %s "
                "WHERE manager_id = %s AND approval_status = 'pending'",
                (args.role, manager_id),
            )
        logger.info("Set only the target pending account role.")
        return 0
    except (ValueError, psycopg.Error) as exc:
        safe_error = str(exc) if isinstance(exc, ValueError) else f"database error {exc.sqlstate}"
        logger.error("Role update stopped: %s", safe_error)
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
