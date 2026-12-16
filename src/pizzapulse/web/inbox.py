"""The in-app inbox (the bell in the chat header): ``GET /api/inbox``,
``POST /api/inbox/<id>/read`` and ``POST /api/inbox/read-all``.

Items are written by the scheduler (scheduled reports, triggered alerts, problems) and only
ever shown to their owner. They hold text, never result rows.
"""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request
from flask.typing import ResponseReturnValue

from pizzapulse.reports.store import Notification, ScheduleStore
from pizzapulse.web.context import api_login_required, current_manager, services
from pizzapulse.web.security import CSRF_HEADER, csrf_valid

bp = Blueprint("inbox", __name__)


def _error(code: str, message: str, status: int) -> ResponseReturnValue:
    return jsonify(error=code, message=message, request_id=g.get("request_id")), status


def _store() -> ScheduleStore | None:
    return services().schedules


def _item(n: Notification) -> dict[str, object]:
    return {
        "id": n.notification_id,
        "kind": n.kind,
        "title": n.title,
        "body": n.body,
        "sql": n.sql,
        "created_at": n.created_at.isoformat(),
        "read": n.read_at is not None,
    }


@bp.get("/api/inbox")
@api_login_required
def inbox() -> ResponseReturnValue:
    """Newest inbox items and the unread count (``?count=1`` for the count only)."""
    manager = current_manager()
    assert manager is not None
    store = _store()
    if store is None or manager.is_admin:
        return jsonify(unread=0, items=[], available=False)
    unread = store.unread_count(manager.manager_id)
    if request.args.get("count") == "1":
        return jsonify(unread=unread, available=True)
    items = [_item(n) for n in store.inbox(manager.manager_id)]
    return jsonify(unread=unread, items=items, available=True)


@bp.post("/api/inbox/<int:notification_id>/read")
@api_login_required
def mark_read(notification_id: int) -> ResponseReturnValue:
    """Mark one of the manager's items read."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    manager = current_manager()
    assert manager is not None
    store = _store()
    if store is None:
        return _error("not_found", "The inbox isn't available.", 404)
    store.mark_read(manager.manager_id, notification_id)
    return jsonify(ok=True, unread=store.unread_count(manager.manager_id))


@bp.post("/api/inbox/read-all")
@api_login_required
def mark_all_read() -> ResponseReturnValue:
    """Mark every item read."""
    if not csrf_valid(request.headers.get(CSRF_HEADER)):
        return _error("csrf", "Your session expired. Please reload the page.", 403)
    manager = current_manager()
    assert manager is not None
    store = _store()
    if store is None:
        return _error("not_found", "The inbox isn't available.", 404)
    changed = store.mark_all_read(manager.manager_id)
    return jsonify(ok=True, changed=changed, unread=0)
