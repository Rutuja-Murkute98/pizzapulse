"""Admin pages: approve or reject sign-up requests (admins never see store data)."""

from __future__ import annotations

import logging

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from pizzapulse.web.context import admin_required, current_manager, services
from pizzapulse.web.forms import MAX_STORES, parse_store_ids
from pizzapulse.web.security import csrf_token, csrf_valid

logger = logging.getLogger(__name__)
bp = Blueprint("admin", __name__)


@bp.get("/admin/approvals")
@admin_required
def approvals() -> ResponseReturnValue:
    """Pending sign-ups with the stores each one asked for."""
    repo = services().repository
    return render_template(
        "approvals.html",
        csrf=csrf_token(),
        manager=current_manager(),
        pending=repo.pending_requests(),
        stores=repo.store_directory(),
    )


@bp.post("/admin/approvals/<int:manager_id>")
@admin_required
def decide(manager_id: int) -> ResponseReturnValue:
    """Approve (with the ticked stores) or reject one request."""
    admin = current_manager()
    assert admin is not None
    if not csrf_valid(request.form.get("csrf")):
        flash("Your session expired. Please try again.", "error")
        return redirect(url_for("admin.approvals"))
    action = request.form.get("action")
    repo = services().repository
    store_ids = parse_store_ids(
        request.form.getlist("stores"), [s.store_id for s in repo.store_directory()]
    )
    if action == "approve" and not 1 <= len(store_ids) <= MAX_STORES:
        flash(f"Tick between 1 and {MAX_STORES} stores to approve a request.", "error")
        return redirect(url_for("admin.approvals"))
    if action not in ("approve", "reject"):
        flash("Unknown action.", "error")
        return redirect(url_for("admin.approvals"))

    decided = repo.decide(
        manager_id, approve=action == "approve", store_ids=store_ids, decided_by=admin.manager_id
    )
    if not decided:
        flash("That request was already handled.", "error")
    else:
        logger.info(
            "sign-up %s: manager_id=%s by admin %s stores=%s",
            action + "d",
            manager_id,
            admin.manager_id,
            store_ids if action == "approve" else [],
        )
        flash("Request approved." if action == "approve" else "Request rejected.")
    return redirect(url_for("admin.approvals"))
