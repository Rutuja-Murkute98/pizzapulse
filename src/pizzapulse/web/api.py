"""JSON API: ``POST /api/chat``, ``POST /api/conversation/reset``, ``GET /health``."""

from __future__ import annotations

import logging
import uuid

from flask import Blueprint, Response, g, jsonify, request, session
from flask.typing import ResponseReturnValue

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


def _error(code: str, message: str, status: int, **extra: object) -> tuple[Response, int]:
    return jsonify(error=code, message=message, request_id=g.get("request_id"), **extra), status


@bp.post("/api/chat")
@api_login_required
def chat() -> ResponseReturnValue:
    """Answer one question for the logged-in manager's stores."""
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
    scope = StoreScope.of(store_ids)
    cid = conversation_id()
    history = svc.repository.recent_turns(manager.manager_id, cid, HISTORY_TURNS)

    result = svc.backend.ask(question.strip(), scope, history, g.request_id)
    svc.repository.save_turn(
        manager.manager_id,
        cid,
        question.strip(),
        result.status,
        result.sql,
        result.answer[:ANSWER_SUMMARY_CHARS],
    )
    logger.info(
        "chat manager_id=%s status=%s rows=%d llm_calls=%d",
        manager.manager_id,
        result.status,
        len(result.rows),
        len(result.usage),
    )
    return jsonify(chat_response(result, demo_mode=svc.backend.demo_mode))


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
