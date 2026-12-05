"""Personal API tokens for ``/api/v1`` and the MCP server (``app.api_tokens``).

* A token is ``ppat_`` + 43 random URL-safe characters (256 bits). It is shown once, when it is
  created; only its SHA-256 hash is stored (random tokens need no slow password hash).
* Tokens expire (30, 90 or 365 days), can be revoked, and at most ``MAX_ACTIVE`` are active per
  manager. A token only works while its owner can sign in (active, approved, not an admin).
* A token acts with its owner's store scope, looked up on every request, exactly like a session.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from psycopg_pool import ConnectionPool

TOKEN_PREFIX = "ppat_"
MAX_ACTIVE = 5
EXPIRY_DAYS = (30, 90, 365)


def new_token() -> str:
    """A fresh random token."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """What is stored and looked up (never the token itself)."""
    return hashlib.sha256(token.encode()).hexdigest()


def display_prefix(token: str) -> str:
    """The first characters, shown in the token list so people can tell tokens apart."""
    return token[: len(TOKEN_PREFIX) + 6]


@dataclass(frozen=True)
class ApiToken:
    """One token as listed on the account page (never the secret)."""

    token_id: int
    name: str
    token_prefix: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None

    def active(self, now: datetime) -> bool:
        """Not revoked and not expired."""
        return self.revoked_at is None and self.expires_at > now


class TokenStore(Protocol):
    """What the web layer needs (a fake is used in tests)."""

    def create(self, manager_id: int, name: str, days: int) -> tuple[ApiToken, str] | None:
        """Create a token; returns it and the secret, or None if the active limit is reached."""
        ...

    def list_tokens(self, manager_id: int) -> list[ApiToken]:
        """The manager's tokens, newest first."""
        ...

    def revoke(self, manager_id: int, token_id: int) -> bool:
        """Revoke one of the manager's active tokens."""
        ...

    def manager_for(self, token: str) -> int | None:
        """The manager id for a valid token (marks it used), or None."""
        ...


_COLS = "token_id, name, token_prefix, created_at, expires_at, last_used_at, revoked_at"


class PgTokenStore:
    """``TokenStore`` backed by the app role's pool (autocommit)."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def create(self, manager_id: int, name: str, days: int) -> tuple[ApiToken, str] | None:
        if days not in EXPIRY_DAYS:
            raise ValueError(f"expiry must be one of {EXPIRY_DAYS} days")
        token = new_token()
        with self._pool.connection() as conn, conn.transaction():
            conn.execute(  # serialise creations per manager so the limit can't be raced
                "SELECT 1 FROM app.managers WHERE manager_id = %s FOR UPDATE", (manager_id,)
            )
            row = conn.execute(
                "SELECT count(*) FROM app.api_tokens WHERE manager_id = %s "
                "AND revoked_at IS NULL AND expires_at > now()",
                (manager_id,),
            ).fetchone()
            if row is not None and row[0] >= MAX_ACTIVE:
                return None
            created = conn.execute(
                "INSERT INTO app.api_tokens "
                "(manager_id, name, token_prefix, token_hash, expires_at) "
                "VALUES (%s, %s, %s, %s, now() + %s) "
                f"RETURNING {_COLS}",
                (manager_id, name, display_prefix(token), hash_token(token), timedelta(days=days)),
            ).fetchone()
        assert created is not None
        return ApiToken(*created), token

    def list_tokens(self, manager_id: int) -> list[ApiToken]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT {_COLS} FROM app.api_tokens WHERE manager_id = %s "
                "ORDER BY created_at DESC, token_id DESC",
                (manager_id,),
            ).fetchall()
        return [ApiToken(*r) for r in rows]

    def revoke(self, manager_id: int, token_id: int) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute(
                "UPDATE app.api_tokens SET revoked_at = now() "
                "WHERE token_id = %s AND manager_id = %s AND revoked_at IS NULL "
                "RETURNING token_id",
                (token_id, manager_id),
            ).fetchone()
        return row is not None

    def manager_for(self, token: str) -> int | None:
        if not token.startswith(TOKEN_PREFIX) or len(token) > 100:
            return None
        with self._pool.connection() as conn:
            row = conn.execute(
                "UPDATE app.api_tokens t SET last_used_at = now() "
                "FROM app.managers m "
                "WHERE t.token_hash = %s AND t.revoked_at IS NULL AND t.expires_at > now() "
                "AND m.manager_id = t.manager_id AND m.is_active "
                "AND m.approval_status = 'approved' AND m.manager_role <> 'admin' "
                "RETURNING t.manager_id",
                (hash_token(token),),
            ).fetchone()
        return int(row[0]) if row else None
