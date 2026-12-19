"""Optional exception counts. Do not forward payloads, stack locals, URLs or logs."""

import logging
import os
from typing import Any


def sanitized_event(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    info = hint.get("exc_info")
    if not info:
        return None
    return {
        "event_id": event.get("event_id"),
        "level": "error",
        "platform": "python",
        "exception": {"values": [{"type": info[0].__name__, "value": "Application error"}]},
    }


def configure_monitoring() -> None:
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=dsn,
            data_collection={
                "user_info": False,
                "http_bodies": [],
                "stack_frame_variables": False,
                "database_query_data": False,
                "frame_context_lines": 0,
                "gen_ai": {"inputs": False, "outputs": False},
            },
            trace_propagation_targets=[],
            send_client_reports=False,
            traces_sample_rate=0.0,
            before_send=sanitized_event,
            max_breadcrumbs=0,
            auto_session_tracking=False,
        )
    except (ImportError, ValueError, TypeError):
        logging.getLogger(__name__).warning("Optional Sentry integration unavailable")
