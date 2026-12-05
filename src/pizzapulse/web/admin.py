"""Admin pages: sign-ups, learned examples and the semantic layer (no store data)."""

from __future__ import annotations

import logging

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from pizzapulse.db import SQLValidationError, validate_sql
from pizzapulse.semantic import load_catalog
from pizzapulse.semantic.drift import compare
from pizzapulse.semantic.stores import check_new_alias, merge_aliases
from pizzapulse.web.aliases import AliasTakenError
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


# ------------------------------------------------------------------------ semantic layer
@bp.get("/admin/semantic")
@admin_required
def semantic() -> ResponseReturnValue:
    """Read-only view of the semantic layer, a live schema check, and store nicknames."""
    svc = services()
    catalog = load_catalog()
    columns = svc.backend.db_columns()
    drift = compare(catalog, columns) if columns is not None else None
    return render_template(
        "semantic.html",
        csrf=csrf_token(),
        manager=current_manager(),
        catalog=catalog,
        drift=drift,
        nicknames=svc.aliases.list_aliases() if svc.aliases is not None else None,
        stores=svc.repository.store_directory(),
    )


@bp.post("/admin/semantic/aliases")
@admin_required
def add_alias() -> ResponseReturnValue:
    """Add a store nickname (checked against every existing name and alias)."""
    admin = current_manager()
    assert admin is not None
    back = redirect(url_for("admin.semantic") + "#nicknames")
    svc = services()
    if not csrf_valid(request.form.get("csrf")):
        flash("Your session expired. Please try again.", "error")
        return back
    if svc.aliases is None:
        flash("Store nicknames aren't available right now.", "error")
        return back
    codes = {s.store_code: s.store_name for s in svc.repository.store_directory()}
    store_code = request.form.get("store_code", "")
    alias = " ".join(request.form.get("alias", "").split())
    if store_code not in codes:
        flash("Choose a store.", "error")
        return back
    known = merge_aliases(
        load_catalog().stores,
        [(a.store_code, a.store_name, a.alias) for a in svc.aliases.list_aliases()],
    )
    problem = check_new_alias(alias, store_code, known)
    if problem:
        flash(problem, "error")
        return back
    try:
        svc.aliases.add_alias(store_code, alias, admin.manager_id)
    except AliasTakenError:
        flash("That nickname already exists.", "error")
        return back
    if svc.alias_cache is not None:
        svc.alias_cache.invalidate()
    logger.info("store nickname added: %r -> %s by admin %s", alias, store_code, admin.manager_id)
    flash(f"'{alias}' now means {codes[store_code]}.")
    return back


@bp.post("/admin/semantic/aliases/<int:alias_id>/delete")
@admin_required
def delete_alias(alias_id: int) -> ResponseReturnValue:
    """Remove an admin-added store nickname."""
    admin = current_manager()
    assert admin is not None
    back = redirect(url_for("admin.semantic") + "#nicknames")
    svc = services()
    if not csrf_valid(request.form.get("csrf")):
        flash("Your session expired. Please try again.", "error")
        return back
    if svc.aliases is None or not svc.aliases.delete_alias(alias_id):
        flash("That nickname was already removed.", "error")
        return back
    if svc.alias_cache is not None:
        svc.alias_cache.invalidate()
    logger.info("store nickname %s removed by admin %s", alias_id, admin.manager_id)
    flash("Nickname removed.")
    return back
