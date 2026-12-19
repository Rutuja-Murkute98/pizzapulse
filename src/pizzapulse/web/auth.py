"""Sign in, sign out, sign up (pending admin approval) and change password.

Passwords are only ever stored as salted hashes (werkzeug, scrypt). Every form carries a CSRF
token, and sign-in and sign-up share a per-IP rate limit.
"""

from __future__ import annotations

import logging

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue
from werkzeug.security import check_password_hash, generate_password_hash

from pizzapulse.web.context import current_manager, page_login_required, services
from pizzapulse.web.forms import (
    FormErrors,
    check_password,
    normalise_username,
    parse_store_ids,
    validate_signup,
)
from pizzapulse.web.repository import UsernameTakenError
from pizzapulse.web.security import csrf_token, csrf_valid

logger = logging.getLogger(__name__)
bp = Blueprint("auth", __name__)

INVALID_LOGIN = "That username and password don't match. Please try again."
PENDING_LOGIN = "Your account is waiting for an admin to approve it. Please try again later."
REJECTED_LOGIN = "Your sign-up request was not approved. Please contact your area manager."
SESSION_EXPIRED = "Your session expired. Please try again."
TOO_MANY = "Too many attempts. Please wait a minute and try again."
# Used when the username doesn't exist, so both cases take the same time.
_DUMMY_HASH = "scrypt:32768:8:1$0000000000000000$" + "0" * 128


def _home_for(manager_is_admin: bool) -> str:
    return url_for("admin.approvals" if manager_is_admin else "pages.chat")


def _start_session(manager_id: int, revision: str) -> None:
    session.clear()  # fresh session contents: prevents session fixation
    session.permanent = True
    session["manager_id"] = manager_id
    session["password_revision"] = revision
    csrf_token()


def _rate_limited() -> bool:
    return not services().login_limiter.allow(request.remote_addr or "unknown")


# --------------------------------------------------------------------------- sign in
@bp.get("/login")
def login() -> ResponseReturnValue:
    """Show the sign-in form."""
    manager = current_manager()
    if manager is not None:
        return redirect(_home_for(manager.is_admin))
    return render_template("login.html", csrf=csrf_token(), error=None)


@bp.post("/login")
def login_submit() -> ResponseReturnValue:
    """Check credentials and start a fresh session."""

    def fail(message: str, status: int, username: str = "") -> tuple[str, int]:
        return (
            render_template("login.html", csrf=csrf_token(), error=message, username=username),
            status,
        )

    if not csrf_valid(request.form.get("csrf")):
        return fail(SESSION_EXPIRED, 400)
    if _rate_limited():
        return fail(TOO_MANY, 429)

    username = normalise_username(request.form.get("username") or "")[:100]
    password = request.form.get("password") or ""
    found = services().repository.find_by_username(username) if username else None
    password_ok = check_password_hash(found[1] if found else _DUMMY_HASH, password)
    if found is None or not password_ok or not found[0].is_active:
        logger.info("failed sign-in for %r", username)
        return fail(INVALID_LOGIN, 401, username)

    manager = found[0]
    # Only after the password is proven do we say why an account can't sign in yet.
    if manager.approval_status == "pending":
        return fail(PENDING_LOGIN, 403, username)
    if manager.approval_status != "approved":
        return fail(REJECTED_LOGIN, 403, username)

    _start_session(manager.manager_id, manager.password_revision)
    services().repository.record_login(manager.manager_id)
    logger.info("sign-in ok: manager_id=%s", manager.manager_id)
    return redirect(_home_for(manager.is_admin))


@bp.post("/logout")
def logout() -> ResponseReturnValue:
    """End the session."""
    if csrf_valid(request.form.get("csrf")):
        session.clear()
        flash("You have signed out.")
    return redirect(url_for("auth.login"))


# --------------------------------------------------------------------------- sign up
def _render_signup(
    errors: FormErrors | None = None, status: int = 200, **values: object
) -> tuple[str, int]:
    stores = services().repository.store_directory()
    return (
        render_template(
            "signup.html",
            csrf=csrf_token(),
            stores=stores,
            errors=(errors.errors if errors else {}),
            values=values,
        ),
        status,
    )


@bp.get("/signup")
def signup() -> ResponseReturnValue:
    """Show the sign-up form."""
    if current_manager() is not None:
        return redirect(url_for("pages.index"))
    return _render_signup()


@bp.post("/signup")
def signup_submit() -> ResponseReturnValue:
    """Create a PENDING account; an admin must approve it before it can see any data."""
    if not csrf_valid(request.form.get("csrf")):
        return _render_signup(FormErrors({"form": SESSION_EXPIRED}), 400)
    if _rate_limited():
        return _render_signup(FormErrors({"form": TOO_MANY}), 429)

    form = request.form
    username = normalise_username(form.get("username") or "")
    display_name = (form.get("display_name") or "").strip()
    password, confirm = form.get("password") or "", form.get("confirm") or ""
    allowed = [s.store_id for s in services().repository.store_directory()]
    store_ids = parse_store_ids(form.getlist("stores"), allowed)
    keep = {"username": username, "display_name": display_name, "selected": store_ids}

    errors = validate_signup(username, display_name, password, confirm, store_ids)
    if errors:
        return _render_signup(errors, 400, **keep)
    role = "area_manager" if len(store_ids) > 1 else "store_manager"
    try:
        manager_id = services().repository.create_signup(
            username, display_name, generate_password_hash(password), role, store_ids
        )
    except UsernameTakenError:
        return _render_signup(
            FormErrors({"username": "That username is already taken."}), 400, **keep
        )
    logger.info("sign-up request: manager_id=%s stores=%s", manager_id, store_ids)
    return render_template("signup_done.html", csrf=csrf_token(), display_name=display_name)


# ----------------------------------------------------------------- change password
@bp.get("/account/password")
@page_login_required
def change_password() -> ResponseReturnValue:
    """Show the change-password form."""
    return render_template(
        "change_password.html", csrf=csrf_token(), errors={}, manager=current_manager()
    )


@bp.post("/account/password")
@page_login_required
def change_password_submit() -> ResponseReturnValue:
    """Check the current password, store the new one and rotate the session."""
    manager = current_manager()
    assert manager is not None

    def fail(errors: dict[str, str], status: int = 400) -> tuple[str, int]:
        return (
            render_template(
                "change_password.html", csrf=csrf_token(), errors=errors, manager=manager
            ),
            status,
        )

    if not csrf_valid(request.form.get("csrf")):
        return fail({"form": SESSION_EXPIRED})
    if _rate_limited():
        return fail({"form": TOO_MANY}, 429)
    current = request.form.get("current") or ""
    new, confirm = request.form.get("password") or "", request.form.get("confirm") or ""
    stored = services().repository.get_password_hash(manager.manager_id)
    if not stored or not check_password_hash(stored, current):
        return fail({"current": "That isn't your current password."}, 401)
    errors = FormErrors()
    check_password(new, confirm, manager.username, errors)
    if new and new == current:
        errors.add("password", "Choose a password you haven't been using.")
    if errors:
        return fail(errors.errors)

    revision = services().repository.update_password(
        manager.manager_id, generate_password_hash(new)
    )
    _start_session(manager.manager_id, revision)  # new session after a credential change
    logger.info("password changed: manager_id=%s", manager.manager_id)
    flash("Your password has been changed.")
    return redirect(_home_for(manager.is_admin))
