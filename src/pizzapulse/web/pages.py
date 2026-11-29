"""HTML pages."""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, current_app, redirect, render_template, url_for
from flask.typing import ResponseReturnValue

from pizzapulse.db import StoreScope
from pizzapulse.web.context import current_manager, page_login_required, services
from pizzapulse.web.security import csrf_token

bp = Blueprint("pages", __name__)

EXAMPLE_QUESTIONS = (
    "How many pizzas did we sell last week?",
    "How has revenue trended month by month this year?",
    "What are my busiest hours?",
    "What were the top 5 pizzas last month?",
)


HERO_PHOTO = Path("img") / "photos" / "hero.jpg"


@bp.app_context_processor
def _photo_flags() -> dict[str, bool]:
    """Tell templates whether an optional real pizza photo has been installed."""
    static = current_app.static_folder
    return {"hero_photo": static is not None and (Path(static) / HERO_PHOTO).is_file()}


@bp.get("/")
def index() -> ResponseReturnValue:
    """Send people to the right home page."""
    manager = current_manager()
    if manager is None:
        return redirect(url_for("auth.login"))
    return redirect(url_for("admin.approvals" if manager.is_admin else "pages.chat"))


@bp.get("/chat")
@page_login_required
def chat() -> ResponseReturnValue:
    """The chat page."""
    manager = current_manager()
    assert manager is not None
    if manager.is_admin:  # admins manage accounts and see no store data
        return redirect(url_for("admin.approvals"))
    store_ids = services().repository.store_ids(manager.manager_id)
    store_names = services().backend.store_names(StoreScope.of(store_ids)) if store_ids else []
    return render_template(
        "chat.html",
        csrf=csrf_token(),
        manager=manager,
        store_names=store_names,
        examples=EXAMPLE_QUESTIONS,
        demo_mode=services().backend.demo_mode,
    )
