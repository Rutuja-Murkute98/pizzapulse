"""Create the first PizzaPulse admin without reseeding demo or user accounts.

Run from the project root with
``python -m data.create_admin --username <username> --database <database>``.
The password is entered twice at a non-echoing terminal prompt and stored only as a salted hash.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from data.load import admin_conninfo_from_env  # noqa: E402
from pizzapulse.web.forms import (  # noqa: E402
    USERNAME_RE,
    FormErrors,
    check_password,
    normalise_username,
)

logger = logging.getLogger(__name__)


def _prompt_password(username: str) -> str:
    """Prompt without echo and apply the same password checks as account signup."""
    try:
        password = getpass.getpass("New admin password (input is hidden): ")
        confirm = getpass.getpass("Confirm admin password: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise ValueError("password entry was cancelled") from exc
    errors = FormErrors()
    check_password(password, confirm, username, errors)
    if errors:
        raise ValueError("password validation failed: " + "; ".join(errors.errors.values()))
    return password


def main(argv: list[str] | None = None) -> int:
    """Create exactly one approved admin when no admin account exists."""
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True, help="new admin username")
    parser.add_argument("--display-name", default="PizzaPulse Admin")
    parser.add_argument("--database", required=True, help="Must match POSTGRES_DB")
    args = parser.parse_args(argv)

    username = normalise_username(args.username)
    if not USERNAME_RE.fullmatch(username):
        logger.error(
            "username must be 3-30 lowercase letters, numbers, dots, dashes or underscores"
        )
        return 2
    if os.getenv("POSTGRES_DB") != args.database:
        logger.error("refusing to run: POSTGRES_DB must match --database")
        return 2
    if not 2 <= len(args.display_name.strip()) <= 60:
        logger.error("display name must be 2-60 characters")
        return 2

    try:
        password = _prompt_password(username)
        password_hash = generate_password_hash(password)
        del password
        with psycopg.connect(admin_conninfo_from_env()) as conn, conn.transaction():
            # Serialize first-admin bootstraps and refuse to affect any existing account.
            conn.execute("LOCK TABLE app.managers IN SHARE ROW EXCLUSIVE MODE")
            if conn.execute(
                "SELECT 1 FROM app.managers WHERE manager_role = 'admin' LIMIT 1"
            ).fetchone():
                raise ValueError("an admin account already exists; no changes made")
            if conn.execute(
                "SELECT 1 FROM app.managers WHERE lower(username) = lower(%s)", (username,)
            ).fetchone():
                raise ValueError("that username already exists; no changes made")
            conn.execute(
                "INSERT INTO app.managers "
                "(username, display_name, password_hash, manager_role, approval_status) "
                "VALUES (%s, %s, %s, 'admin', 'approved')",
                (username, args.display_name.strip(), password_hash),
            )
        logger.info("Created the first admin account. It has no store assignments.")
        return 0
    except (ValueError, psycopg.Error) as exc:
        # Do not print connection strings, environment values, or password input.
        safe_error = str(exc) if isinstance(exc, ValueError) else f"database error {exc.sqlstate}"
        logger.error("Admin bootstrap stopped: %s", safe_error)
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
