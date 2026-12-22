"""Manager accounts, sign-up approvals, store access and chat history, via the app role.

All SQL here is hand-written and parameterised. The app role can read accounts, sign up
*pending* users, approve or reject them, change passwords and write chat history. It cannot
change roles, delete accounts, create admins, or read business data or PII (``db/roles.sql``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from psycopg import errors as pg_errors
from psycopg_pool import ConnectionPool

from pizzapulse.agent import Turn
from pizzapulse.db.masking import history_text


@dataclass(frozen=True)
class Manager:
    """A user of the app."""

    manager_id: int
    username: str
    display_name: str
    manager_role: str  # store_manager | area_manager | admin
    is_active: bool
    approval_status: str = "approved"  # pending | approved | rejected

    password_revision: str = "initial"

    @property
    def is_admin(self) -> bool:
        """Admins approve sign-ups; they see no store data."""
        return self.manager_role == "admin"

    @property
    def can_sign_in(self) -> bool:
        """Active and approved."""
        return self.is_active and self.approval_status == "approved"


@dataclass(frozen=True)
class StoreEntry:
    """A store as listed on the sign-up and approval pages."""

    store_id: int
    store_code: str
    store_name: str


@dataclass(frozen=True)
class PendingRequest:
    """A sign-up waiting for an admin."""

    manager: Manager
    requested_store_ids: tuple[int, ...]
    created_at: datetime


@dataclass(frozen=True)
class SavedQuestion:
    """A question a manager saved for one-click reuse."""

    saved_id: int
    question: str
    created_at: datetime


@dataclass(frozen=True)
class ConversationSummary:
    """One past conversation in the history panel."""

    conversation_id: str
    title: str  # the first question asked
    last_at: datetime
    turns: int


@dataclass(frozen=True)
class PastTurn:
    """One exchange of a past conversation (never any result rows)."""

    question: str
    status: str
    answer_summary: str
    created_at: datetime


MAX_SAVED_QUESTIONS = 20


def question_key(question: str) -> str:
    """Normalised question for de-duplicating saved questions."""
    return " ".join(question.lower().split())


class UsernameTakenError(ValueError):
    """The username is already in use (case-insensitive)."""


class Repository(Protocol):
    """What the web layer needs from the app schema (a fake is used in tests)."""

    def find_by_username(self, username: str) -> tuple[Manager, str] | None:
        """Manager and password hash, or None."""
        ...

    def get_manager(self, manager_id: int) -> Manager | None:
        """Manager by id, or None."""
        ...

    def get_password_hash(self, manager_id: int) -> str | None:
        """Current password hash, or None."""
        ...

    def store_ids(self, manager_id: int) -> list[int]:
        """Store ids the manager may see (the source of the RLS scope)."""
        ...

    def record_login(self, manager_id: int) -> None:
        """Update last_login_at."""
        ...

    def update_password(self, manager_id: int, password_hash: str) -> str:
        """Store a new hash and return its session revision."""
        ...

    def store_directory(self) -> list[StoreEntry]:
        """Every store (id, code, name) for the sign-up and approval pages."""
        ...

    def create_signup(
        self,
        username: str,
        display_name: str,
        password_hash: str,
        manager_role: str,
        store_ids: Sequence[int],
    ) -> int:
        """Create a pending account with requested stores. Raises UsernameTakenError."""
        ...

    def pending_requests(self) -> list[PendingRequest]:
        """Sign-ups waiting for a decision, oldest first."""
        ...

    def decide(
        self, manager_id: int, *, approve: bool, store_ids: Sequence[int], decided_by: int
    ) -> bool:
        """Approve (granting ``store_ids``) or reject a pending sign-up. False if not pending."""
        ...

    def recent_turns(self, manager_id: int, conversation_id: str, limit: int) -> list[Turn]:
        """Last turns of a conversation, oldest first."""
        ...

    def save_turn(
        self,
        manager_id: int,
        conversation_id: str,
        question: str,
        status: str,
        sql: str | None,
        answer_summary: str,
        *,
        standalone_question: str = "",
        assumptions: Sequence[str] = (),
    ) -> int | None:
        """Store one exchange (never any result rows). Returns its turn id."""
        ...

    def saved_questions(self, manager_id: int) -> list[SavedQuestion]:
        """The manager's saved questions, newest first."""
        ...

    def save_question(self, manager_id: int, question: str) -> SavedQuestion | None:
        """Save a question (or return the existing one); None when the limit is reached."""
        ...

    def delete_saved_question(self, manager_id: int, saved_id: int) -> bool:
        """Remove one of the manager's saved questions."""
        ...

    def conversations(self, manager_id: int, limit: int) -> list[ConversationSummary]:
        """The manager's most recent conversations, newest first."""
        ...

    def conversation_turns(
        self, manager_id: int, conversation_id: str, limit: int
    ) -> list[PastTurn]:
        """The turns of one of the manager's conversations, oldest first (empty if not theirs)."""
        ...

    def ping(self) -> bool:
        """True if the database answers."""
        ...


_REVISION = "COALESCE(EXTRACT(EPOCH FROM password_changed_at)::text, 'initial')"
_MANAGER_COLS = "manager_id, username, display_name, manager_role, is_active, approval_status"


class PgRepository:
    """``Repository`` backed by PostgreSQL through a pool of the app role (autocommit)."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def find_by_username(self, username: str) -> tuple[Manager, str] | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                f"SELECT {_MANAGER_COLS}, {_REVISION}, password_hash FROM app.managers "
                "WHERE lower(username) = lower(%s)",
                (username,),
            ).fetchone()
        return (Manager(*row[:-1]), row[-1]) if row else None

    def get_manager(self, manager_id: int) -> Manager | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                f"SELECT {_MANAGER_COLS}, {_REVISION} FROM app.managers WHERE manager_id = %s",
                (manager_id,),
            ).fetchone()
        return Manager(*row) if row else None

    def get_password_hash(self, manager_id: int) -> str | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT password_hash FROM app.managers WHERE manager_id = %s", (manager_id,)
            ).fetchone()
        return row[0] if row else None

    def store_ids(self, manager_id: int) -> list[int]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT store_id FROM app.manager_stores WHERE manager_id = %s ORDER BY store_id",
                (manager_id,),
            ).fetchall()
        return [int(r[0]) for r in rows]

    def record_login(self, manager_id: int) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "UPDATE app.managers SET last_login_at = now() WHERE manager_id = %s", (manager_id,)
            )

    def update_password(self, manager_id: int, password_hash: str) -> str:
        with self._pool.connection() as conn:
            row = conn.execute(
                "UPDATE app.managers SET password_hash = %s, "
                "password_changed_at = clock_timestamp() "
                f"WHERE manager_id = %s RETURNING {_REVISION}",
                (password_hash, manager_id),
            ).fetchone()
            if row is None:
                raise LookupError("Account no longer exists")
            return str(row[0])

    def store_directory(self) -> list[StoreEntry]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT store_id, store_code, store_name FROM analytics.stores "
                "ORDER BY store_name"
            ).fetchall()
        return [StoreEntry(int(i), str(c), str(n)) for i, c, n in rows]

    def create_signup(
        self,
        username: str,
        display_name: str,
        password_hash: str,
        manager_role: str,
        store_ids: Sequence[int],
    ) -> int:
        try:
            with self._pool.connection() as conn, conn.transaction():
                row = conn.execute(
                    "INSERT INTO app.managers "
                    "(username, display_name, password_hash, manager_role, approval_status) "
                    "VALUES (%s, %s, %s, %s, 'pending') RETURNING manager_id",
                    (username, display_name, password_hash, manager_role),
                ).fetchone()
                assert row is not None
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO app.access_requests (manager_id, store_id) VALUES (%s, %s)",
                        [(row[0], sid) for sid in store_ids],
                    )
        except pg_errors.UniqueViolation as exc:
            raise UsernameTakenError(username) from exc
        return int(row[0])

    def pending_requests(self) -> list[PendingRequest]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT {_MANAGER_COLS}, m.created_at, "
                "       coalesce((SELECT array_agg(r.store_id ORDER BY r.store_id) "
                "                 FROM app.access_requests r "
                "                 WHERE r.manager_id = m.manager_id), '{}') "
                "FROM app.managers m WHERE m.approval_status = 'pending' "
                "ORDER BY m.created_at, m.manager_id"
            ).fetchall()
        return [PendingRequest(Manager(*r[:6]), tuple(int(s) for s in r[7]), r[6]) for r in rows]

    def decide(
        self, manager_id: int, *, approve: bool, store_ids: Sequence[int], decided_by: int
    ) -> bool:
        with self._pool.connection() as conn, conn.transaction():
            row = conn.execute(
                "UPDATE app.managers SET approval_status = %s, decided_by = %s, decided_at = now() "
                "WHERE manager_id = %s AND approval_status = 'pending' RETURNING manager_id",
                ("approved" if approve else "rejected", decided_by, manager_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM app.access_requests WHERE manager_id = %s", (manager_id,))
            if approve:
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO app.manager_stores (manager_id, store_id) VALUES (%s, %s) "
                        "ON CONFLICT DO NOTHING",
                        [(manager_id, sid) for sid in store_ids],
                    )
        return True

    def recent_turns(self, manager_id: int, conversation_id: str, limit: int) -> list[Turn]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT question, generated_sql, coalesce(answer_summary, '') "
                "FROM app.chat_turns WHERE manager_id = %s AND conversation_id = %s "
                "ORDER BY created_at DESC, turn_id DESC LIMIT %s",
                (manager_id, conversation_id, limit),
            ).fetchall()
        return [
            Turn(history_text(q), history_text(sql) if sql else sql, history_text(a))
            for q, sql, a in reversed(rows)
        ]

    def save_turn(
        self,
        manager_id: int,
        conversation_id: str,
        question: str,
        status: str,
        sql: str | None,
        answer_summary: str,
        *,
        standalone_question: str = "",
        assumptions: Sequence[str] = (),
    ) -> int | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO app.chat_turns (conversation_id, manager_id, question, status, "
                "generated_sql, answer_summary, standalone_question, assumptions) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb) RETURNING turn_id",
                (
                    conversation_id,
                    manager_id,
                    question,
                    status,
                    sql,
                    answer_summary,
                    standalone_question or None,
                    json.dumps([str(a) for a in assumptions]),
                ),
            ).fetchone()
        return int(row[0]) if row else None

    def saved_questions(self, manager_id: int) -> list[SavedQuestion]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT saved_id, question, created_at FROM app.saved_questions "
                "WHERE manager_id = %s ORDER BY created_at DESC, saved_id DESC",
                (manager_id,),
            ).fetchall()
        return [SavedQuestion(int(i), str(q), c) for i, q, c in rows]

    def save_question(self, manager_id: int, question: str) -> SavedQuestion | None:
        text = " ".join(question.split())[:1000]
        key = question_key(text)
        with self._pool.connection() as conn, conn.transaction():
            existing = conn.execute(
                "SELECT saved_id, question, created_at FROM app.saved_questions "
                "WHERE manager_id = %s AND question_key = %s",
                (manager_id, key),
            ).fetchone()
            if existing:
                return SavedQuestion(int(existing[0]), str(existing[1]), existing[2])
            row = conn.execute(
                "INSERT INTO app.saved_questions (manager_id, question, question_key) "
                "SELECT %s, %s, %s WHERE (SELECT count(*) FROM app.saved_questions "
                "                         WHERE manager_id = %s) < %s "
                "ON CONFLICT (manager_id, question_key) DO NOTHING "
                "RETURNING saved_id, question, created_at",
                (manager_id, text, key, manager_id, MAX_SAVED_QUESTIONS),
            ).fetchone()
        return SavedQuestion(int(row[0]), str(row[1]), row[2]) if row else None

    def delete_saved_question(self, manager_id: int, saved_id: int) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute(
                "DELETE FROM app.saved_questions WHERE saved_id = %s AND manager_id = %s "
                "RETURNING saved_id",
                (saved_id, manager_id),
            ).fetchone()
        return row is not None

    def conversations(self, manager_id: int, limit: int) -> list[ConversationSummary]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT conversation_id::text, "
                "       (array_agg(question ORDER BY created_at, turn_id))[1], "
                "       max(created_at), count(*) "
                "FROM app.chat_turns WHERE manager_id = %s "
                "GROUP BY conversation_id ORDER BY max(created_at) DESC LIMIT %s",
                (manager_id, limit),
            ).fetchall()
        return [
            ConversationSummary(str(c), history_text(str(t)), last, int(n))
            for c, t, last, n in rows
        ]

    def conversation_turns(
        self, manager_id: int, conversation_id: str, limit: int
    ) -> list[PastTurn]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT question, status, coalesce(answer_summary, ''), created_at "
                "FROM app.chat_turns WHERE manager_id = %s AND conversation_id = %s "
                "ORDER BY created_at, turn_id LIMIT %s",
                (manager_id, conversation_id, limit),
            ).fetchall()
        return [
            PastTurn(history_text(str(q)), str(st), history_text(str(a)), c) for q, st, a, c in rows
        ]

    def ping(self) -> bool:
        try:
            with self._pool.connection() as conn:
                conn.execute("SELECT 1")
        except Exception:  # noqa: BLE001 - any failure means "not healthy"
            return False
        return True
