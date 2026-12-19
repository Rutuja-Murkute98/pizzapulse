"""Maintenance checks never delete data in the application database."""

import pytest

from scripts.prune_chat import main, prune


def test_maintenance_requires_explicit_connection(monkeypatch):
    monkeypatch.delenv("CHAT_MAINTENANCE_DATABASE_URL", raising=False)
    assert main(["--apply"]) == 2


@pytest.mark.integration
def test_retention_preview_cutoff_and_dependencies(scratch_db_conn):
    conn = scratch_db_conn
    with conn.transaction(force_rollback=True):
        manager = conn.execute(
            "INSERT INTO app.managers (username,display_name,password_hash,manager_role) "
            "VALUES ('retention','Retention','unused','store_manager') RETURNING manager_id"
        ).fetchone()[0]
        old, boundary, recent = [
            conn.execute(
                "INSERT INTO app.chat_turns "
                "(conversation_id,manager_id,question,status,created_at) "
                "VALUES (gen_random_uuid(),%s,'sales','answered',now() - %s * interval '1 day') "
                "RETURNING turn_id",
                (manager, days),
            ).fetchone()[0]
            for days in (91, 90, 1)
        ]
        conn.execute(
            "INSERT INTO app.answer_feedback (turn_id,manager_id,rating) VALUES (%s,%s,1)",
            (old, manager),
        )
        example = conn.execute(
            "INSERT INTO app.learned_examples (question_key,question,sql,source_turn_id) "
            "VALUES ('retention','sales','SELECT 1',%s) RETURNING example_id",
            (old,),
        ).fetchone()[0]
        assert prune(conn) == 1
        assert conn.execute("SELECT count(*) FROM app.chat_turns").fetchone() == (3,)
        assert prune(conn, apply=True) == 1
        assert prune(conn, apply=True) == 0
        assert conn.execute("SELECT turn_id FROM app.chat_turns ORDER BY turn_id").fetchall() == [
            (boundary,),
            (recent,),
        ]
        assert conn.execute(
            "SELECT count(*) FROM app.answer_feedback WHERE turn_id=%s", (old,)
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT source_turn_id FROM app.learned_examples WHERE example_id=%s", (example,)
        ).fetchone() == (None,)
