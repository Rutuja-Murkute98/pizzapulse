"""JSON API: ``POST /api/chat`` (and its streaming twin ``/api/chat/stream``),
``POST /api/feedback``, ``POST /api/conversation/reset``, ``GET /health``."""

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
from pizzapulse.web.context import (
    api_login_required,
    conversation_id,
    current_manager,
    services,
)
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
        req.question,
        result.status,
        result.sql,
        result.answer[:ANSWER_SUMMARY_CHARS],
        standalone_question=result.standalone_question,
        assumptions=result.assumptions,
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
