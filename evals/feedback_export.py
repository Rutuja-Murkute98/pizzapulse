"""Export thumbs-down answers as candidate eval cases.

    python -m evals.feedback_export                    # last 30 days -> evals/cases/candidates/
    python -m evals.feedback_export --days 90 --out my.yaml

Runs as the admin/owner role (``POSTGRES_*`` env vars, read from ``.env`` if present). The file
is a starting point for a human: it is NOT loaded by the eval runner. For each case worth
keeping, write a reference ``sql``, restate relative dates for the fixed eval clock and move it
into ``cases/accuracy.yaml``. It holds questions, the agent's SQL and the manager's note only:
no result rows and nothing from the ``pii`` schema.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import yaml
from dotenv import load_dotenv

from data.load import admin_conninfo_from_env
from pizzapulse.db.masking import redact_text

logger = logging.getLogger(__name__)
DEFAULT_DIR = Path(__file__).resolve().parent / "cases" / "candidates"

_QUERY = """
SELECT t.turn_id, t.created_at, t.question, t.standalone_question, t.status, t.generated_sql,
       t.assumptions, f.comment,
       coalesce((SELECT array_agg(s.store_id ORDER BY s.store_id)
                 FROM app.manager_stores s WHERE s.manager_id = t.manager_id), '{}')
FROM app.answer_feedback f
JOIN app.chat_turns t ON t.turn_id = f.turn_id
WHERE f.rating = -1 AND f.created_at >= %s
ORDER BY f.created_at
"""


@dataclass(frozen=True)
class Downvote:
    """One thumbs-down answer."""

    turn_id: int
    asked_at: datetime
    question: str
    standalone_question: str | None
    status: str
    sql: str | None
    assumptions: Sequence[str]
    comment: str | None
    scope: Sequence[int]


def fetch_downvotes(conn: psycopg.Connection, since: datetime) -> list[Downvote]:
    """Thumbs-down answers rated since ``since``, oldest first."""
    rows = conn.execute(_QUERY, (since,)).fetchall()
    return [
        Downvote(int(r[0]), r[1], r[2], r[3], r[4], r[5], list(r[6] or []), r[7], list(r[8]))
        for r in rows
    ]


def _clean(text: str | None) -> str:
    return redact_text(" ".join((text or "").split()))[0]


def candidates(downvotes: Iterable[Downvote]) -> dict[str, Any]:
    """The YAML document for a list of thumbs-down answers (duplicates by question dropped)."""
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in downvotes:
        question = _clean(d.standalone_question or d.question)
        if not question or question.lower() in seen:
            continue
        seen.add(question.lower())
        case: dict[str, Any] = {
            "id": f"feedback_{d.turn_id}",
            "question": question,
            "asked_at": d.asked_at.isoformat(timespec="minutes"),
            "scope": [int(s) for s in d.scope],
            "agent_status": d.status,
            "agent_sql": d.sql or "",
            "agent_assumptions": [_clean(a) for a in d.assumptions],
            "manager_note": _clean(d.comment),
            "sql": "TODO: reference SQL for the eval clock",
        }
        if d.question.strip() != question:
            case["asked_as"] = _clean(d.question)
        cases.append(case)
    return {"source": "thumbs-down feedback (python -m evals.feedback_export)", "cases": cases}


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30, help="look back this many days (30)")
    parser.add_argument("--out", type=Path, help="output file (default: cases/candidates/...)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    load_dotenv()

    since = datetime.now(UTC) - timedelta(days=args.days)
    with psycopg.connect(admin_conninfo_from_env()) as conn:
        downvotes = fetch_downvotes(conn, since)
    doc = candidates(downvotes)
    out = args.out or DEFAULT_DIR / f"feedback-{datetime.now(UTC):%Y%m%d}.yaml"
    out.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Candidate eval cases from thumbs-down answers. NOT loaded by the eval runner.\n"
        "# For each case worth keeping: write a reference `sql`, restate relative dates for the\n"
        "# fixed eval clock, and move it into cases/accuracy.yaml (see evals/README.md).\n"
    )
    out.write_text(header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), "utf-8")
    logger.info("wrote %d candidate cases to %s", len(doc["cases"]), out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
