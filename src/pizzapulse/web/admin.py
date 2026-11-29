"""Admin pages: sign-up requests and learned examples (admins never see store data)."""

from __future__ import annotations

import logging

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from pizzapulse.db import SQLValidationError, validate_sql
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


# ----------------------------------------------------------------------- learned examples
EXAMPLE_TABS = ("pending", "approved", "rejected", "retired")
# action -> (new status, statuses it may come from)
EXAMPLE_ACTIONS = {
    "approve": ("approved", ("pending", "rejected", "retired")),
    "reject": ("rejected", ("pending",)),
    "retire": ("retired", ("approved",)),
}


@bp.get("/admin/examples")
@admin_required
def examples() -> ResponseReturnValue:
    """Examples learned from liked answers, by status (pending first)."""
    learning = services().learning
    tab = request.args.get("status", "pending")
    if tab not in EXAMPLE_TABS:
        tab = "pending"
    return render_template(
        "examples.html",
        csrf=csrf_token(),
        manager=current_manager(),
        tab=tab,
        tabs=EXAMPLE_TABS,
        items=learning.examples(tab) if learning is not None else [],
        available=learning is not None,
    )


@bp.post("/admin/examples/<int:example_id>")
@admin_required
def decide_example(example_id: int) -> ResponseReturnValue:
    """Approve, reject or retire one learned example."""
    admin = current_manager()
    assert admin is not None
    back = redirect(url_for("admin.examples", status=request.form.get("tab", "pending")))
    if not csrf_valid(request.form.get("csrf")):
        flash("Your session expired. Please try again.", "error")
        return back
    learning = services().learning
    action = request.form.get("action", "")
    if learning is None or action not in EXAMPLE_ACTIONS:
        flash("Unknown action.", "error")
        return back
    example = learning.get_example(example_id)
    if example is None:
        flash("That example no longer exists.", "error")
        return back
    if action == "approve":
        # Approved examples are shown to the SQL writer: they must pass the same safety checks.
        try:
            validate_sql(example.sql, max_rows=10000)
        except SQLValidationError as exc:
            flash(f"Can't approve: the SQL fails the safety check ({exc.reason}).", "error")
            return back
    status, from_statuses = EXAMPLE_ACTIONS[action]
    if not learning.set_example_status(
        example_id, status, admin.manager_id, from_statuses=from_statuses
    ):
        flash("That example was already handled.", "error")
        return back
    logger.info("learned example %s: %s by admin %s", example_id, status, admin.manager_id)
    flash(f"Example {status}.")
    return back
