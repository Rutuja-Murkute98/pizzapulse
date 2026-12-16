"""The Schedules page (``/account/schedules``): scheduled reports and metric alerts.

The page only stores schedules; ``python -m pizzapulse.scheduler`` runs them and puts the
results in the manager's inbox. "Run now" just makes a schedule due, so no LLM call or query
ever runs inside a web request here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from pizzapulse.reports import (
    COMPARATORS,
    FREQUENCIES,
    MAX_SCHEDULES,
    PERIODS,
    WEEKDAYS,
    NewSchedule,
    alert_metrics,
    describe,
    format_value,
    next_run,
)
from pizzapulse.semantic import load_catalog
from pizzapulse.semantic.catalog import Metric
from pizzapulse.semantic.dates import DEFAULT_TZ
from pizzapulse.web.context import current_manager, page_login_required, services
from pizzapulse.web.security import csrf_token, csrf_valid

logger = logging.getLogger(__name__)
bp = Blueprint("schedules", __name__)

MAX_TITLE = 80
MAX_QUESTION = 500
MAX_THRESHOLD = Decimal("1000000000000")


def _metrics() -> dict[str, Metric]:
    return {m.key: m for m in alert_metrics(load_catalog())}


def _int(raw: str | None, low: int, high: int) -> int | None:
    try:
        value = int(raw or "")
    except ValueError:
        return None
    return value if low <= value <= high else None


def parse_schedule_form(
    form: Mapping[str, str], metrics: Mapping[str, Metric]
) -> NewSchedule | str:
    """A ``NewSchedule`` from the submitted form, or a message saying what to fix."""
    kind = form.get("kind", "")
    title = " ".join(form.get("title", "").split())
    frequency = form.get("frequency", "")
    hour = _int(form.get("hour"), 0, 23)
    weekday = _int(form.get("weekday"), 0, 6) if frequency == "weekly" else None
    if kind not in ("report", "alert"):
        return "Choose a scheduled report or an alert."
    if not 1 <= len(title) <= MAX_TITLE:
        return f"Give it a name of 1 to {MAX_TITLE} characters."
    if frequency not in FREQUENCIES or hour is None:
        return "Choose how often and at what time it should run."
    if frequency == "weekly" and weekday is None:
        return "Choose the day of the week."
    if kind == "report":
        question = " ".join(form.get("question", "").split())
        if not 3 <= len(question) <= MAX_QUESTION:
            return f"Type the question to ask (3 to {MAX_QUESTION} characters)."
        return NewSchedule(
            kind="report",
            title=title,
            frequency=frequency,
            hour=hour,
            weekday=weekday,
            question=question,
        )

    metric = metrics.get(form.get("metric_key", ""))
    period, comparator = form.get("period", ""), form.get("comparator", "")
    if metric is None:
        return "Choose the metric to watch."
    if period not in PERIODS or comparator not in COMPARATORS:
        return "Choose the period and whether to alert above or below the limit."
    try:
        threshold = Decimal(form.get("threshold", "").strip().replace(",", ""))
    except InvalidOperation:
        return "Type the limit as a number, e.g. 15 or 25000."
    if not threshold.is_finite() or abs(threshold) > MAX_THRESHOLD:
        return "Type the limit as a number, e.g. 15 or 25000."
    if metric.unit == "percent" and not 0 <= threshold <= 100:
        return "A percentage limit must be between 0 and 100."
    return NewSchedule(
        kind="alert",
        title=title,
        metric_key=metric.key,
        period=period,
        comparator=comparator,
        threshold=threshold,
        frequency=frequency,
        hour=hour,
        weekday=weekday,
    )


def _render(error: str | None = None, form: Mapping[str, str] | None = None) -> ResponseReturnValue:
    manager = current_manager()
    assert manager is not None
    store = services().schedules
    items = store.list_schedules(manager.manager_id) if store is not None else []
    metrics = _metrics()
    form = dict(form or {})
    if "question" in request.args and not form:
        form = {"kind": "report", "question": request.args.get("question", "")[:MAX_QUESTION]}
    return render_template(
        "schedules.html",
        csrf=csrf_token(),
        manager=manager,
        schedules=items,
        metrics=metrics,
        periods=PERIODS,
        comparators=COMPARATORS,
        weekdays=WEEKDAYS,
        max_schedules=MAX_SCHEDULES,
        describe=describe,
        format_value=format_value,
        form=form,
        ist=DEFAULT_TZ,
        error=error,
        available=store is not None,
    ), (400 if error else 200)


@bp.get("/account/schedules")
@page_login_required
def schedules() -> ResponseReturnValue:
    """The manager's scheduled reports and alerts."""
    manager = current_manager()
    assert manager is not None
    if manager.is_admin:
        flash("Admin accounts see no store data, so they can't schedule reports.", "error")
        return redirect(url_for("admin.approvals"))
    return _render()


@bp.post("/account/schedules")
@page_login_required
def create_schedule() -> ResponseReturnValue:
    """Add a scheduled report or alert."""
    manager = current_manager()
    assert manager is not None
    store = services().schedules
    if manager.is_admin or store is None:
        return redirect(url_for("schedules.schedules"))
    if not csrf_valid(request.form.get("csrf")):
        return _render(error="Your session expired. Please try again.")
    parsed = parse_schedule_form(request.form, _metrics())
    if isinstance(parsed, str):
        return _render(error=parsed, form=request.form)
    first = next_run(parsed.frequency, parsed.hour, parsed.weekday, datetime.now(UTC))
    created = store.create_schedule(manager.manager_id, parsed, first)
    if created is None:
        return _render(
            error=f"You already have {MAX_SCHEDULES} schedules. Delete one first.",
            form=request.form,
        )
    logger.info(
        "schedule %s (%s) created by manager_id=%s",
        created.schedule_id,
        created.kind,
        manager.manager_id,
    )
    flash(f"Scheduled. {describe(parsed.frequency, parsed.hour, parsed.weekday)}.")
    return redirect(url_for("schedules.schedules"))


def _action(schedule_id: int, action: str) -> ResponseReturnValue:
    manager = current_manager()
    assert manager is not None
    store = services().schedules
    if not csrf_valid(request.form.get("csrf")):
        flash("Your session expired. Please try again.", "error")
        return redirect(url_for("schedules.schedules"))
    if store is None or manager.is_admin:
        return redirect(url_for("schedules.schedules"))
    now = datetime.now(UTC)
    ok = False
    if action == "delete":
        ok, message = store.delete_schedule(manager.manager_id, schedule_id), "Schedule deleted."
    elif action == "pause":
        ok, message = store.set_paused(manager.manager_id, schedule_id, True, None), "Paused."
    elif action == "resume":
        found = next(
            (s for s in store.list_schedules(manager.manager_id) if s.schedule_id == schedule_id),
            None,
        )
        if found is not None:
            first = next_run(found.frequency, found.hour, found.weekday, now)
            ok = store.set_paused(manager.manager_id, schedule_id, False, first)
        message = "Resumed."
    else:  # run
        ok = store.run_soon(manager.manager_id, schedule_id, now)
        message = "It will run within a minute. The result will appear in your inbox (the bell)."
    if ok:
        logger.info("schedule %s %s by manager_id=%s", schedule_id, action, manager.manager_id)
        flash(message)
    else:
        flash("That schedule wasn't found (or is paused).", "error")
    return redirect(url_for("schedules.schedules"))


@bp.post("/account/schedules/<int:schedule_id>/<any(delete, pause, resume, run):action>")
@page_login_required
def schedule_action(schedule_id: int, action: str) -> ResponseReturnValue:
    """Delete, pause, resume or run one of the manager's schedules now."""
    return _action(schedule_id, action)
