"""Account pages: personal API tokens (``/account/tokens``) for ``/api/v1`` and the MCP server."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from pizzapulse.web.context import current_manager, page_login_required, services
from pizzapulse.web.security import csrf_token, csrf_valid
from pizzapulse.web.tokens import EXPIRY_DAYS, MAX_ACTIVE

logger = logging.getLogger(__name__)
bp = Blueprint("account", __name__)


def _render(new_token: str | None = None, error: str | None = None) -> ResponseReturnValue:
    manager = current_manager()
    assert manager is not None
    store = services().tokens
    tokens = store.list_tokens(manager.manager_id) if store is not None else []
    return render_template(
        "tokens.html",
        csrf=csrf_token(),
        manager=manager,
        tokens=tokens,
        now=datetime.now(UTC),
        expiry_days=EXPIRY_DAYS,
        max_active=MAX_ACTIVE,
        new_token=new_token,
        error=error,
        available=store is not None,
        api_base=request.host_url.rstrip("/"),
    ), (400 if error else 200)


@bp.get("/account/tokens")
@page_login_required
def tokens() -> ResponseReturnValue:
    """The manager's API tokens."""
    manager = current_manager()
    assert manager is not None
    if manager.is_admin:
        flash("Admin accounts see no store data, so they can't create API tokens.", "error")
        return redirect(url_for("admin.approvals"))
    return _render()


@bp.post("/account/tokens")
@page_login_required
def create_token() -> ResponseReturnValue:
    """Create a token and show it once (it is never shown again or stored readable)."""
    manager = current_manager()
    assert manager is not None
    store = services().tokens
    if manager.is_admin or store is None:
        return redirect(url_for("account.tokens"))
    if not csrf_valid(request.form.get("csrf")):
        return _render(error="Your session expired. Please try again.")
    name = " ".join(request.form.get("name", "").split())
    try:
        days = int(request.form.get("days", "90"))
    except ValueError:
        days = 0
    if not 1 <= len(name) <= 60:
        return _render(error="Give the token a name of 1 to 60 characters, e.g. 'Claude Desktop'.")
    if days not in EXPIRY_DAYS:
        return _render(error="Choose how long the token should last.")
    created = store.create(manager.manager_id, name, days)
    if created is None:
        return _render(error=f"You already have {MAX_ACTIVE} active tokens. Revoke one first.")
    token, secret = created
    logger.info("api token %s created by manager_id=%s", token.token_id, manager.manager_id)
    return _render(new_token=secret)  # rendered directly: the secret never goes in a cookie


@bp.post("/account/tokens/<int:token_id>/revoke")
@page_login_required
def revoke_token(token_id: int) -> ResponseReturnValue:
    """Revoke one of the manager's tokens (it stops working immediately)."""
    manager = current_manager()
    assert manager is not None
    store = services().tokens
    if not csrf_valid(request.form.get("csrf")):
        flash("Your session expired. Please try again.", "error")
    elif store is None or not store.revoke(manager.manager_id, token_id):
        flash("That token was already revoked.", "error")
    else:
        logger.info("api token %s revoked by manager_id=%s", token_id, manager.manager_id)
        flash("Token revoked. Anything using it will stop working.")
    return redirect(url_for("account.tokens"))
