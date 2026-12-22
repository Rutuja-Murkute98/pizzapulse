"""Production WSGI entry point: ``gunicorn pizzapulse.wsgi:app``.

Settings come only from the environment (no .env file is read here: in containers the
orchestrator injects variables). Logging is configured before the app is built so start-up
problems are logged in the production format too.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from functools import cache
from threading import Lock
from typing import TYPE_CHECKING, Any

from pizzapulse.config import load_settings
from pizzapulse.logging_setup import configure_logging
from pizzapulse.monitoring import configure_monitoring

if TYPE_CHECKING:
    from flask import Flask

# A WSGI worker never needs the schema-owner credentials.
for admin_key in (
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "PGUSER",
    "PGPASSWORD",
    "PGDATABASE",
):
    os.environ.pop(admin_key, None)
if os.getenv("RENDER") == "true" and not os.getenv("PUBLIC_HOST", "").strip():
    raise RuntimeError("Set PUBLIC_HOST for the HTTPS service")
settings = load_settings()
configure_logging(settings.log_level, settings.log_format)

# Gunicorn may import this module before forking. The pool maintenance threads
# must start in the process serving requests, even with --preload.
_lock = Lock()
_worker: tuple[int, Flask] | None = None


@cache
def _liveness() -> Flask:
    from pizzapulse.web import create_live_app

    return create_live_app(settings)


def app(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
    global _worker
    if environ.get("PATH_INFO") == "/live":
        return _liveness()(environ, start_response)

    pid = os.getpid()
    with _lock:
        if _worker is None or _worker[0] != pid:
            from pizzapulse.web import create_app

            configure_monitoring()
            _worker = pid, create_app(settings)
        application = _worker[1]
    return application(environ, start_response)
