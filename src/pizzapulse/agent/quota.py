"""Local, cross-process reservations for the native web, scheduler and eval workers."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

import psycopg

DEFAULT_DB = Path(__file__).resolve().parents[3] / "instance" / "llm-budget.sqlite3"


class Budget:
    """Reserve before a call, including failed calls. Never persist prompts or credentials."""

    def __init__(self, cap: int | None, path: Path = DEFAULT_DB):
        self.path = path
        self.cap = cap if cap is not None else 350
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS calls (
              id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL, provider TEXT, model TEXT,
              tokens INTEGER DEFAULT 0, status TEXT DEFAULT 'pending');
            CREATE TABLE IF NOT EXISTS cooldown (model TEXT PRIMARY KEY, until REAL);
            """)

    def reserve(self, provider: str, model: str, estimate: int = 0) -> tuple[int | None, str]:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("DELETE FROM calls WHERE started <= ?", (now - 86400,))
            if db.execute(
                "SELECT 1 FROM cooldown WHERE model=? AND until>?", (model, now)
            ).fetchone():
                return None, "cooldown"
            total, router, count, tokens = db.execute(
                "SELECT count(*),count(*) FILTER (WHERE provider='openrouter'),"
                "count(*) FILTER (WHERE model=?),"
                "coalesce(sum(tokens) FILTER (WHERE model=?),0) FROM calls",
                (model, model),
            ).fetchone()
            if total >= self.cap or (provider == "openrouter" and router >= 40):
                return None, "daily_cap"
            if provider == "groq" and (count >= 85 or tokens >= 170000):
                return None, "model_cap"
            if provider == "groq" and estimate:
                recent, used = db.execute(
                    "SELECT count(*),coalesce(sum(tokens),0) FROM calls "
                    "WHERE model=? AND started>?",
                    (model, now - 61),
                ).fetchone()
                if recent >= 8 or used + estimate > 7600:
                    return None, "minute_cap"
            cur = db.execute(
                "INSERT INTO calls(started,provider,model,tokens) VALUES(?,?,?,?)",
                (now, provider, model, estimate),
            )
            return cur.lastrowid, ""

    def finish(self, ticket: int, model: str, status: str, tokens: int, delay: float) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE calls SET status=?,tokens=? WHERE id=?", (status, tokens, ticket))
            if delay:
                db.execute(
                    "INSERT INTO cooldown VALUES (?,?) ON CONFLICT(model) DO UPDATE "
                    "SET until=max(until,excluded.until)",
                    (model, time.time() + delay),
                )


class PostgresBudget(Budget):
    """Persistent shared reservations across ephemeral web and scheduler workers."""

    def __init__(self, cap: int | None, conninfo: str):
        self.cap = cap if cap is not None else 350
        self._conninfo = conninfo

    def reserve(self, provider: str, model: str, estimate: int = 0) -> tuple[int | None, str]:
        with psycopg.connect(self._conninfo, connect_timeout=10) as db:
            db.execute("SELECT pg_advisory_xact_lock(38177521)")
            db.execute(
                "DELETE FROM app.llm_attempts WHERE started <= now()-interval '24 hours' "
                "AND (retry_at IS NULL OR retry_at <= now())"
            )
            stats = db.execute(
                """
                SELECT count(*),count(*) FILTER (WHERE provider='openrouter'),
                       count(*) FILTER (WHERE model=%(model)s),
                       coalesce(sum(tokens) FILTER (WHERE model=%(model)s),0),
                       count(*) FILTER (WHERE model=%(model)s
                           AND started>now()-interval '61 seconds'),
                       coalesce(sum(tokens) FILTER (WHERE model=%(model)s
                           AND started>now()-interval '61 seconds'),0),
                       bool_or(model=%(model)s AND retry_at>now())
                FROM app.llm_attempts
            """,
                {"model": model},
            ).fetchone()
            assert stats is not None
            total, router, count, tokens, recent, used, cooling = stats
            if cooling:
                return None, "cooldown"
            if total >= self.cap or (provider == "openrouter" and router >= 40):
                return None, "daily_cap"
            if provider == "groq":
                if count >= 85 or tokens >= 170000:
                    return None, "model_cap"
                if estimate and (recent >= 8 or used + estimate > 7600):
                    return None, "minute_cap"
            row = db.execute(
                "INSERT INTO app.llm_attempts(provider,model,tokens) "
                "VALUES(%s,%s,%s) RETURNING ticket",
                (provider, model, estimate),
            ).fetchone()
            assert row is not None
            return int(row[0]), ""

    def finish(self, ticket: int, model: str, status: str, tokens: int, delay: float) -> None:
        with psycopg.connect(self._conninfo, connect_timeout=10) as db:
            db.execute(
                "UPDATE app.llm_attempts SET tokens=%s,status=%s, "
                "retry_at=clock_timestamp()+%s*interval '1 second' WHERE ticket=%s AND model=%s",
                (tokens, status, delay, ticket, model),
            )
