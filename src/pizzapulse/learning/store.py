"""Feedback, learned examples and the embedding cache, in the ``app`` schema (app role only).

All SQL is hand-written and parameterised. The app role may record feedback, propose examples,
change an example's *status* (not its SQL) and cache embeddings (``db/roles.sql``). The read-only
role that runs generated SQL cannot see any of these tables.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from psycopg_pool import ConnectionPool

from pizzapulse.db.masking import redact_text

MAX_COMMENT = 500
EXAMPLE_STATUSES = ("pending", "approved", "rejected", "retired")


@dataclass(frozen=True)
class LearnedExample:
    """A question -> SQL pair learned from a liked answer."""

    example_id: int
    question: str
    sql: str
    context: str
    status: str
    created_at: datetime
    proposed_by: str = ""  # display name, for the admin page
    upvotes: int = 0


def question_key(question: str) -> str:
    """Normalised question used to avoid proposing the same example twice."""
    return " ".join(re.findall(r"[a-z0-9]+", question.lower()))


def vector_literal(vector: Sequence[float]) -> str:
    """A pgvector text literal, e.g. ``[0.1,0.2]``."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


class LearningStore(Protocol):
    """What the web layer and the example selector need (a fake is used in tests)."""

    def record_feedback(
        self, manager_id: int, turn_id: int, rating: int, comment: str | None
    ) -> bool:
        """Save (or change) a manager's rating of one of their own answers. False if not theirs."""
        ...

    def propose_example(self, manager_id: int, turn_id: int) -> bool:
        """Queue a liked, answered turn as a pending example. False if ineligible or a duplicate."""
        ...

    def examples(self, status: str) -> list[LearnedExample]:
        """Learned examples with one status, newest first."""
        ...

    def get_example(self, example_id: int) -> LearnedExample | None:
        """One learned example, or None."""
        ...

    def set_example_status(
        self, example_id: int, status: str, decided_by: int, *, from_statuses: Iterable[str]
    ) -> bool:
        """Change an example's status if it currently has one of ``from_statuses``."""
        ...


class ExampleBank(Protocol):
    """What the hybrid example selector needs."""

    def examples(self, status: str) -> list[LearnedExample]:
        """Learned examples with one status."""
        ...

    def embedded_hashes(self, model: str, hashes: Sequence[str]) -> set[str]:
        """Which of ``hashes`` already have an embedding for ``model``."""
        ...

    def put_embeddings(self, model: str, vectors: dict[str, Sequence[float]]) -> None:
        """Cache embeddings by content hash."""
        ...

    def nearest(
        self, model: str, query: Sequence[float], hashes: Sequence[str], limit: int
    ) -> list[str]:
        """Content hashes ordered by cosine distance to ``query`` (closest first)."""
        ...


_EXAMPLE_COLS = (
    "e.example_id, e.question, e.sql, e.context, e.status, e.created_at, "
    "coalesce(m.display_name, ''), "
    "(SELECT count(*) FROM app.answer_feedback f "
    " JOIN app.chat_turns t ON t.turn_id = f.turn_id "
    " WHERE f.rating = 1 AND lower(coalesce(t.standalone_question, t.question)) = "
    "       lower(e.question))"
)


class PgLearningStore:
    """``LearningStore`` and ``ExampleBank`` backed by the app role's pool (autocommit)."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    # ------------------------------------------------------------------ feedback
    def record_feedback(
        self, manager_id: int, turn_id: int, rating: int, comment: str | None
    ) -> bool:
        if rating not in (-1, 1):
            raise ValueError("rating must be 1 or -1")
        text = (comment or "").strip()[:MAX_COMMENT] or None
        if text:
            text, _ = redact_text(text)
        with self._pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO app.answer_feedback (turn_id, manager_id, rating, comment) "
                "SELECT t.turn_id, t.manager_id, %s, %s FROM app.chat_turns t "
                "WHERE t.turn_id = %s AND t.manager_id = %s "
                "ON CONFLICT (turn_id) DO UPDATE "
                "SET rating = EXCLUDED.rating, comment = EXCLUDED.comment, updated_at = now() "
                "RETURNING turn_id",
                (rating, text, turn_id, manager_id),
            ).fetchone()
        return row is not None

    def propose_example(self, manager_id: int, turn_id: int) -> bool:
        with self._pool.connection() as conn:
            turn = conn.execute(
                "SELECT coalesce(standalone_question, question), generated_sql, assumptions "
                "FROM app.chat_turns WHERE turn_id = %s AND manager_id = %s "
                "AND status = 'answered' AND generated_sql IS NOT NULL",
                (turn_id, manager_id),
            ).fetchone()
            if turn is None:
                return False
            question, _ = redact_text(" ".join(str(turn[0]).split())[:1000])
            assumptions = [str(a) for a in (turn[2] or [])]
            context = ("Assumptions: " + "; ".join(assumptions)) if assumptions else ""
            row = conn.execute(
                "INSERT INTO app.learned_examples "
                "(question_key, question, sql, context, source_turn_id, proposed_by) "
                "VALUES (%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (question_key) DO NOTHING RETURNING example_id",
                (question_key(question), question, turn[1], context[:2000], turn_id, manager_id),
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------ examples
    def examples(self, status: str) -> list[LearnedExample]:
        if status not in EXAMPLE_STATUSES:
            raise ValueError(f"unknown status {status!r}")
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT {_EXAMPLE_COLS} FROM app.learned_examples e "
                "LEFT JOIN app.managers m ON m.manager_id = e.proposed_by "
                "WHERE e.status = %s ORDER BY e.created_at DESC, e.example_id DESC LIMIT 500",
                (status,),
            ).fetchall()
        return [LearnedExample(*r) for r in rows]

    def get_example(self, example_id: int) -> LearnedExample | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                f"SELECT {_EXAMPLE_COLS} FROM app.learned_examples e "
                "LEFT JOIN app.managers m ON m.manager_id = e.proposed_by "
                "WHERE e.example_id = %s",
                (example_id,),
            ).fetchone()
        return LearnedExample(*row) if row else None

    def set_example_status(
        self, example_id: int, status: str, decided_by: int, *, from_statuses: Iterable[str]
    ) -> bool:
        if status not in EXAMPLE_STATUSES:
            raise ValueError(f"unknown status {status!r}")
        with self._pool.connection() as conn:
            row = conn.execute(
                "UPDATE app.learned_examples "
                "SET status = %s, decided_by = %s, decided_at = now() "
                "WHERE example_id = %s AND status = ANY(%s) RETURNING example_id",
                (status, decided_by, example_id, list(from_statuses)),
            ).fetchone()
        return row is not None

    # ---------------------------------------------------------------- embeddings
    def embedded_hashes(self, model: str, hashes: Sequence[str]) -> set[str]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT content_hash FROM app.example_embeddings "
                "WHERE model = %s AND content_hash = ANY(%s)",
                (model, list(hashes)),
            ).fetchall()
        return {str(r[0]) for r in rows}

    def put_embeddings(self, model: str, vectors: dict[str, Sequence[float]]) -> None:
        if not vectors:
            return
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO app.example_embeddings (content_hash, model, embedding) "
                "VALUES (%s, %s, %s::app.vector) ON CONFLICT DO NOTHING",
                [(h, model, vector_literal(v)) for h, v in vectors.items()],
            )

    def nearest(
        self, model: str, query: Sequence[float], hashes: Sequence[str], limit: int
    ) -> list[str]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT content_hash FROM app.example_embeddings "
                "WHERE model = %s AND content_hash = ANY(%s) "
                "ORDER BY embedding OPERATOR(app.<=>) %s::app.vector LIMIT %s",
                (model, list(hashes), vector_literal(query), limit),
            ).fetchall()
        return [str(r[0]) for r in rows]
