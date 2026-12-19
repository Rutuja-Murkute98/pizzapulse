"""JSON API: ``POST /api/chat`` (and its streaming twin ``/api/chat/stream``),
``POST /api/feedback``, saved questions (``/api/saved``), conversation history
(``/api/conversations``), ``POST /api/conversation/reset|switch``, ``GET /health``."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from flask import Blueprint, Response, g, jsonify, request, session, stream_with_context
from flask.typing import ResponseReturnValue

from pizzapulse.agent import AgentResponse, Progress, Turn
from pizzapulse.db import StoreScope
from pizzapulse.db.masking import redact_text
from pizzapulse.web.context import (
    api_login_required,
    conversation_id,
    current_manager,
    services,
)
from pizzapulse.web.repository import MAX_SAVED_QUESTIONS
from pizzapulse.web.security import CSRF_HEADER, csrf_valid
from pizzapulse.web.serialize import chat_response

logger = logging.getLogger(__name__)
bp = Blueprint("api", __name__)

MAX_QUESTION_CHARS = 1000
HISTORY_TURNS = 3
ANSWER_SUMMARY_CHARS = 300
MAX_COMMENT_CHARS = 500


def _error(code: str, message: str, status: int, **extra: object) -> tuple[Response, int]:
    return jsonify(error=code, message=message, request_id=g.get("request_id"), **extra), status


@dataclass(frozen=True)
class _ChatRequest:
    """A validated, rate-limited chat request with its server-side store scope."""

    manager_id: int
    question: str
    scope: StoreScope
    conversation_id: str
    history: list[Turn]


def _prepare_chat() -> _ChatRequest | tuple[Response, int]:
    """Checks shared by both chat endpoints; returns an error response or the request."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    body = request.get_json(silent=True)
    question = body.get("question") if isinstance(body, dict) else None
    if not isinstance(question, str) or not question.strip():
        return _error("bad_request", "Please type a question.", 400)
    if len(question) > MAX_QUESTION_CHARS:
        return _error("too_long", "Please keep questions under 1000 characters.", 400)

    manager = current_manager()
    assert manager is not None
    svc = services()
    key = f"manager:{manager.manager_id}"
    if not svc.chat_limiter.allow(key):
        wait = svc.chat_limiter.retry_after(key)
        response = _error(
            "rate_limited",
            f"You're asking very quickly. Try again in {wait}s.",
            429,
            retry_after=wait,
        )
        response[0].headers["Retry-After"] = str(wait)
        return response

    store_ids = svc.repository.store_ids(manager.manager_id)
    if not store_ids:
        return _error("no_stores", "Your account isn't linked to any store yet.", 403)
    cid = conversation_id()
    return _ChatRequest(
        manager_id=manager.manager_id,
        question=question.strip(),
        scope=StoreScope.of(store_ids),
        conversation_id=cid,
        history=svc.repository.recent_turns(manager.manager_id, cid, HISTORY_TURNS),
    )


def _finish(req: _ChatRequest, result: AgentResponse) -> dict[str, Any]:
    """Save the turn (never any rows) and build the response body."""
    svc = services()
    turn_id = svc.repository.save_turn(
        req.manager_id,
        req.conversation_id,
        redact_text(req.question)[0],
        result.status,
        redact_text(result.sql)[0] if result.sql else result.sql,
        redact_text(result.answer)[0][:ANSWER_SUMMARY_CHARS],
        standalone_question=redact_text(result.standalone_question)[0],
        assumptions=[redact_text(item)[0] for item in result.assumptions],
    )
    logger.info(
        "chat manager_id=%s status=%s rows=%d llm_calls=%d",
        req.manager_id,
        result.status,
        len(result.rows),
        len(result.usage),
    )
    return chat_response(result, demo_mode=svc.backend.demo_mode, turn_id=turn_id)


@bp.post("/api/chat")
@api_login_required
def chat() -> ResponseReturnValue:
    """Answer one question for the logged-in manager's stores."""
    prepared = _prepare_chat()
    if isinstance(prepared, tuple):
        return prepared
    result = services().backend.ask(
        prepared.question, prepared.scope, prepared.history, g.request_id
    )
    return jsonify(_finish(prepared, result))


def sse(event: str, payload: dict[str, Any]) -> str:
    """One server-sent event."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"event: {event}\ndata: {data}\n\n"


@bp.post("/api/chat/stream")
@api_login_required
def chat_stream() -> ResponseReturnValue:
    """Like ``/api/chat``, but streams server-sent events while the agent works.

    ``progress`` events name the step that is starting (no data, no SQL); a final ``answer``
    event carries exactly the ``/api/chat`` body, or an ``error`` event if something breaks
    after the stream started. Errors before that (CSRF, validation, rate limit) are ordinary
    JSON responses with their usual status codes.
    """
    prepared = _prepare_chat()
    if isinstance(prepared, tuple):
        return prepared
    backend, rid = services().backend, g.request_id

    def events() -> Iterator[str]:
        try:
            for item in backend.ask_stream(
                prepared.question, prepared.scope, prepared.history, rid
            ):
                if isinstance(item, Progress):
                    payload = {"step": item.step, "label": item.label, "attempt": item.attempt}
                    yield sse("progress", payload)
                else:
                    yield sse("answer", _finish(prepared, item))
        except Exception:
            logger.exception("streamed chat failed, request_id=%s", rid)
            yield sse(
                "error",
                {
                    "error": "internal",
                    "message": "Something went wrong. Please try again.",
                    "request_id": rid,
                },
            )

    return Response(
        stream_with_context(events()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@bp.post("/api/feedback")
@api_login_required
def feedback() -> ResponseReturnValue:
    """Thumbs up/down on one of the manager's own answers (up-votes propose an example)."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    learning = services().learning
    if learning is None:
        return _error("unavailable", "Feedback isn't available right now.", 503)
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    turn_id, rating, comment = body.get("turn_id"), body.get("rating"), body.get("comment")
    if isinstance(turn_id, bool) or not isinstance(turn_id, int) or turn_id < 1:
        return _error("bad_request", "Missing answer id.", 400)
    if isinstance(rating, bool) or rating not in (1, -1):
        return _error("bad_request", "Rating must be 1 or -1.", 400)
    if comment is not None and not isinstance(comment, str):
        return _error("bad_request", "Comment must be text.", 400)
    if comment and len(comment) > MAX_COMMENT_CHARS:
        return _error(
            "too_long", f"Please keep comments under {MAX_COMMENT_CHARS} characters.", 400
        )

    manager = current_manager()
    assert manager is not None
    if not learning.record_feedback(manager.manager_id, turn_id, rating, comment):
        return _error("not_found", "That answer wasn't found.", 404)
    proposed = rating == 1 and learning.propose_example(manager.manager_id, turn_id)
    logger.info(
        "feedback manager_id=%s turn_id=%s rating=%s proposed_example=%s",
        manager.manager_id,
        turn_id,
        rating,
        proposed,
    )
    return jsonify(ok=True, proposed_example=proposed)


@bp.post("/api/conversation/reset")
@api_login_required
def reset_conversation() -> ResponseReturnValue:
    """Start a new conversation (follow-up questions won't see earlier turns)."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    session["conversation_id"] = str(uuid.uuid4())
    return jsonify(ok=True)


@bp.get("/health")
def health() -> ResponseReturnValue:
    """Liveness/readiness check for load balancers (no authentication, no details)."""
    svc = services()
    db_ok = svc.repository.ping() and svc.backend.healthy()
    body = {"status": "ok" if db_ok else "degraded", "database": "ok" if db_ok else "down"}
    return jsonify(body), 200 if db_ok else 503


# ------------------------------------------------------------- saved questions & history
HISTORY_LIMIT = 20
PAST_TURNS_LIMIT = 50


@bp.get("/api/saved")
@api_login_required
def saved_questions() -> ResponseReturnValue:
    """The manager's saved questions."""
    manager = current_manager()
    assert manager is not None
    items = services().repository.saved_questions(manager.manager_id)
    return jsonify(items=[{"id": q.saved_id, "question": q.question} for q in items])


@bp.post("/api/saved")
@api_login_required
def save_question() -> ResponseReturnValue:
    """Save a question for one-click reuse (at most 20 per manager)."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    body = request.get_json(silent=True)
    question = body.get("question") if isinstance(body, dict) else None
    if not isinstance(question, str) or not question.strip():
        return _error("bad_request", "Nothing to save.", 400)
    if len(question) > MAX_QUESTION_CHARS:
        return _error("too_long", "Please keep questions under 1000 characters.", 400)
    manager = current_manager()
    assert manager is not None
    saved = services().repository.save_question(manager.manager_id, question)
    if saved is None:
        return _error(
            "limit", f"You can save up to {MAX_SAVED_QUESTIONS} questions. Remove one first.", 409
        )
    return jsonify(id=saved.saved_id, question=saved.question), 201


@bp.delete("/api/saved/<int:saved_id>")
@api_login_required
def delete_saved_question(saved_id: int) -> ResponseReturnValue:
    """Remove one of the manager's saved questions."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    manager = current_manager()
    assert manager is not None
    if not services().repository.delete_saved_question(manager.manager_id, saved_id):
        return _error("not_found", "That saved question wasn't found.", 404)
    return jsonify(ok=True)


@bp.get("/api/conversations")
@api_login_required
def conversations() -> ResponseReturnValue:
    """The manager's recent conversations (first question, time, number of turns)."""
    manager = current_manager()
    assert manager is not None
    items = services().repository.conversations(manager.manager_id, HISTORY_LIMIT)
    return jsonify(
        current=conversation_id(),
        items=[
            {
                "id": c.conversation_id,
                "title": c.title,
                "last_at": c.last_at.isoformat(),
                "turns": c.turns,
            }
            for c in items
        ],
    )


def _uuid_or_none(value: object) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return None


@bp.get("/api/conversations/<cid>")
@api_login_required
def conversation(cid: str) -> ResponseReturnValue:
    """The turns of one of the manager's conversations (questions and short answers only)."""
    manager = current_manager()
    assert manager is not None
    valid = _uuid_or_none(cid)
    turns = (
        services().repository.conversation_turns(manager.manager_id, valid, PAST_TURNS_LIMIT)
        if valid
        else []
    )
    if not turns:
        return _error("not_found", "That conversation wasn't found.", 404)
    return jsonify(
        id=valid,
        turns=[
            {
                "question": t.question,
                "status": t.status,
                "answer": t.answer_summary,
                "at": t.created_at.isoformat(),
            }
            for t in turns
        ],
    )


@bp.post("/api/conversation/switch")
@api_login_required
def switch_conversation() -> ResponseReturnValue:
    """Continue one of the manager's past conversations (follow-ups will see its turns)."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    body = request.get_json(silent=True)
    valid = _uuid_or_none(body.get("conversation_id") if isinstance(body, dict) else None)
    manager = current_manager()
    assert manager is not None
    if not valid or not services().repository.conversation_turns(manager.manager_id, valid, 1):
        return _error("not_found", "That conversation wasn't found.", 404)
    session["conversation_id"] = valid
    return jsonify(ok=True)
