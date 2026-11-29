"""Tests for the learning store (pizzapulse.learning.store); the database tests need PostgreSQL."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from pizzapulse.learning.store import PgLearningStore, question_key, vector_literal


def test_question_key_normalises() -> None:
    assert question_key("  How MANY pizzas, last week?? ") == "how many pizzas last week"


def test_vector_literal() -> None:
    assert vector_literal([1, 0.5, -2]) == "[1.0,0.5,-2.0]"


# ------------------------------------------------------------------------- PostgreSQL
@pytest.fixture
def store_env() -> Iterator[dict[str, Any]]:
    """A pending test manager with two chat turns; everything is removed afterwards."""
    app_url, admin_url = os.getenv("TEST_APP_DATABASE_URL"), os.getenv("TEST_DATABASE_URL")
    if not (app_url and admin_url):
        pytest.skip("TEST_APP_DATABASE_URL and TEST_DATABASE_URL not set")
    import psycopg
    from psycopg_pool import ConnectionPool

    from pizzapulse.web.repository import PgRepository

    tag = uuid.uuid4().hex[:8]
    with ConnectionPool(app_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
        repo = PgRepository(pool)
        manager_id = repo.create_signup(f"it_learn_{tag}", "IT Learn", "x", "store_manager", [])
        other_id = repo.create_signup(f"it_other_{tag}", "IT Other", "x", "store_manager", [])
        sql = "SELECT COUNT(*) FROM orders o WHERE o.status = 'completed'"
        answered = repo.save_turn(
            manager_id,
            str(uuid.uuid4()),
            "and last week? call 9876543210",
            "answered",
            sql,
            "42 orders",
            standalone_question=f"How many orders last week {tag}? call 9876543210",
            assumptions=["'last week' = Mon 9 Nov - Sun 15 Nov 2026 (IST)"],
        )
        refused = repo.save_turn(manager_id, str(uuid.uuid4()), "delete it", "refused", None, "no")
        try:
            yield {
                "store": PgLearningStore(pool),
                "manager": manager_id,
                "other": other_id,
                "answered": answered,
                "refused": refused,
                "tag": tag,
            }
        finally:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(
                    "DELETE FROM app.learned_examples WHERE question_key LIKE %s", (f"%{tag}%",)
                )
                conn.execute("DELETE FROM app.example_embeddings WHERE model = %s", (f"it-{tag}",))
                conn.execute(
                    "DELETE FROM app.managers WHERE manager_id = ANY(%s)", ([manager_id, other_id],)
                )


@pytest.mark.integration
def test_feedback_only_on_own_answers(store_env) -> None:  # type: ignore[no-untyped-def]
    store, me, other, turn = (store_env[k] for k in ("store", "manager", "other", "answered"))
    assert not store.record_feedback(other, turn, 1, None)
    assert store.record_feedback(me, turn, -1, "wrong week, call 9876543210")
    assert store.record_feedback(me, turn, 1, None)  # changing your mind updates the row
    with pytest.raises(ValueError):
        store.record_feedback(me, turn, 5, None)


@pytest.mark.integration
def test_liked_answer_becomes_a_pending_example(store_env) -> None:  # type: ignore[no-untyped-def]
    store, me, tag = store_env["store"], store_env["manager"], store_env["tag"]
    assert not store.propose_example(me, store_env["refused"])  # no SQL: not eligible
    assert not store.propose_example(store_env["other"], store_env["answered"])  # not theirs
    assert store.propose_example(me, store_env["answered"])
    assert not store.propose_example(me, store_env["answered"])  # duplicate question

    pending = [e for e in store.examples("pending") if tag in e.question]
    assert len(pending) == 1
    ex = pending[0]
    assert ex.question.startswith("How many orders last week")  # standalone, not the follow-up
    assert "9876543210" not in ex.question and "[redacted]" in ex.question
    assert ex.context.startswith("Assumptions: 'last week'") and ex.proposed_by == "IT Learn"

    assert not store.set_example_status(ex.example_id, "retired", me, from_statuses=["approved"])
    assert store.set_example_status(ex.example_id, "approved", me, from_statuses=["pending"])
    assert store.get_example(ex.example_id).status == "approved"  # type: ignore[union-attr]
    assert ex.example_id in [e.example_id for e in store.examples("approved")]


@pytest.mark.integration
def test_embeddings_are_cached_and_ranked_by_cosine(store_env) -> None:  # type: ignore[no-untyped-def]
    store, model = store_env["store"], f"it-{store_env['tag']}"
    store.put_embeddings(model, {"a": [1.0, 0.0, 0.0], "b": [0.0, 1.0, 0.0], "c": [0.7, 0.7, 0]})
    store.put_embeddings(model, {"a": [0.0, 0.0, 1.0]})  # existing hash: ignored
    assert store.embedded_hashes(model, ["a", "b", "zzz"]) == {"a", "b"}
    assert store.nearest(model, [1.0, 0.1, 0.0], ["a", "b", "c"], 3) == ["a", "c", "b"]
    assert store.nearest(model, [1.0, 0.1, 0.0], ["b", "c"], 1) == ["c"]
