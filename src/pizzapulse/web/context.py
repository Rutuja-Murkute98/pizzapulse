"""Per-app services and the logged-in manager, shared by the blueprints."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from flask import abort, current_app, g, jsonify, redirect, session, url_for

from pizzapulse.learning.store import LearningStore
from pizzapulse.reports.store import ScheduleStore
from pizzapulse.web.aliases import AliasStore, CachedAliases
from pizzapulse.web.backend import ChatBackend
from pizzapulse.web.ratelimit import Limiter
from pizzapulse.web.repository import Manager, Repository
from pizzapulse.web.tokens import TokenStore

EXTENSION_KEY = "pizzapulse"


@dataclass
class AppServices:
    """Everything the views need, stored on the Flask app."""

    repository: Repository
    backend: ChatBackend
    chat_limiter: Limiter
    login_limiter: Limiter
    learning: LearningStore | None = None  # feedback + learned examples (None: feature off)
    aliases: AliasStore | None = None  # admin-managed store nicknames (None: feature off)
    alias_cache: CachedAliases | None = None  # the agent's merged aliases (reloaded on change)
    tokens: TokenStore | None = None  # personal API tokens for /api/v1 (None: feature off)
    schedules: ScheduleStore | None = None  # scheduled reports, alerts, inbox (None: off)


def services() -> AppServices:
    """The services of the current app."""
    return current_app.extensions[EXTENSION_KEY]


def current_manager() -> Manager | None:
    """The logged-in manager, re-checked on every request (active and approved), or None."""
    if "manager" in g:
        return g.manager
    manager = None
    manager_id = session.get("manager_id")
    if isinstance(manager_id, int):
        found = services().repository.get_manager(manager_id)
        if (
            found is not None
            and found.can_sign_in
            and session.get("password_revision") == found.password_revision
        ):
            manager = found
    g.manager = manager
    return manager


def conversation_id() -> str:
    """The current conversation (started on login or by "New chat")."""
    cid = session.get("conversation_id")
    if not cid:
        cid = str(uuid.uuid4())
        session["conversation_id"] = cid
    return cid


def page_login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Redirect to the login page when nobody is logged in."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if current_manager() is None:
            session.clear()
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)

    return wrapper


def admin_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Pages only admins may open: login page if signed out, 403 for everyone else."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        manager = current_manager()
        if manager is None:
            session.clear()
            return redirect(url_for("auth.login"))
        if not manager.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapper


def api_login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Return 401 JSON when nobody is logged in."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if current_manager() is None:
            return jsonify(error="not_logged_in", message="Please log in again."), 401
        return view(*args, **kwargs)

    return wrapper
