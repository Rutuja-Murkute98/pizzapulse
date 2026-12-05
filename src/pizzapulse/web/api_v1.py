"""Versioned JSON API for programs and agents: ``/api/v1`` (personal API tokens).

Authentication is **only** ``Authorization: Bearer ppat_…``: session cookies are ignored here,
so these endpoints need no CSRF token and can't be driven by another website. Every request
runs with the token owner's store scope, read from the database, and goes through the same
agent, validator, read-only executor, row-level security and rate limit as the chat page.

* ``GET  /api/v1/me``            - who the token belongs to and which stores it can see
* ``POST /api/v1/ask``           - ask a question (same answer body as ``/api/chat``)
* ``GET  /api/v1/openapi.json``  - this API as OpenAPI 3.1 (no token needed)
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from functools import wraps
from typing import Any

from flask import Blueprint, Response, g, jsonify, request
from flask.typing import ResponseReturnValue

from pizzapulse.db import StoreScope
from pizzapulse.web.api import (
    HISTORY_TURNS,
    MAX_QUESTION_CHARS,
    _ChatRequest,
    _finish,
)
from pizzapulse.web.context import services
from pizzapulse.web.openapi import openapi_spec

logger = logging.getLogger(__name__)
bp = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _error(code: str, message: str, status: int) -> tuple[Response, int]:
    return jsonify(error=code, message=message, request_id=g.get("request_id")), status


def token_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Resolve ``Authorization: Bearer <token>`` to an active manager, or answer 401/429."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        svc = services()
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if svc.tokens is None:
            return _error("unavailable", "API tokens aren't available right now.", 503)
        manager_id = svc.tokens.manager_for(token.strip()) if scheme.lower() == "bearer" else None
        if manager_id is None:
            # Count failures like sign-in attempts, so tokens can't be guessed at speed.
            if not svc.login_limiter.allow(f"api:{request.remote_addr or 'unknown'}"):
                return _error("rate_limited", "Too many failed attempts. Try again later.", 429)
            response = _error(
                "unauthorized", "Send a valid API token: Authorization: Bearer ppat_…", 401
            )
            response[0].headers["WWW-Authenticate"] = 'Bearer realm="pizzapulse"'
            return response
        manager = svc.repository.get_manager(manager_id)
        if manager is None or not manager.can_sign_in or manager.is_admin:
            return _error("unauthorized", "This token's account can't use the API.", 401)
        g.api_manager = manager
        return view(*args, **kwargs)

    return wrapper


@bp.get("/openapi.json")
def openapi() -> ResponseReturnValue:
    """The API description (public; it contains no data)."""
    return jsonify(openapi_spec(request.host_url.rstrip("/")))


@bp.get("/me")
@token_required
def me() -> ResponseReturnValue:
    """The token's owner and the stores it can see."""
    manager = g.api_manager
    svc = services()
    store_ids = svc.repository.store_ids(manager.manager_id)
    stores = svc.backend.store_names(StoreScope.of(store_ids)) if store_ids else []
    return jsonify(
        username=manager.username,
        display_name=manager.display_name,
        role=manager.manager_role,
        stores=stores,
    )


@bp.post("/ask")
@token_required
def ask() -> ResponseReturnValue:
    """Answer one question for the token owner's stores."""
    manager = g.api_manager
    svc = services()
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        return _error("bad_request", "Send a JSON body with a 'question'.", 400)
    if len(question) > MAX_QUESTION_CHARS:
        return _error("too_long", "Please keep questions under 1000 characters.", 400)
    raw_cid = body.get("conversation_id")
    if raw_cid is None:
        cid = str(uuid.uuid4())
    else:
        try:
            cid = str(uuid.UUID(str(raw_cid)))
        except ValueError:
            return _error("bad_request", "conversation_id must be a UUID.", 400)

    key = f"manager:{manager.manager_id}"  # the same budget as the chat page
    if not svc.chat_limiter.allow(key):
        wait = svc.chat_limiter.retry_after(key)
        response = _error("rate_limited", f"Too many questions. Try again in {wait}s.", 429)
        response[0].headers["Retry-After"] = str(wait)
        return response

    store_ids = svc.repository.store_ids(manager.manager_id)
    if not store_ids:
        return _error("no_stores", "This account isn't linked to any store yet.", 403)
    prepared = _ChatRequest(
        manager_id=manager.manager_id,
        question=question.strip(),
        scope=StoreScope.of(store_ids),
        conversation_id=cid,
        history=svc.repository.recent_turns(manager.manager_id, cid, HISTORY_TURNS),
    )
    result = svc.backend.ask(prepared.question, prepared.scope, prepared.history, g.request_id)
    body_out = _finish(prepared, result)
    body_out["conversation_id"] = cid
    logger.info("api v1 ask manager_id=%s status=%s", manager.manager_id, result.status)
    return jsonify(body_out)
