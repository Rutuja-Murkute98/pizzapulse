"""Production WSGI entry point: ``gunicorn pizzapulse.wsgi:app``.

Settings come only from the environment (no .env file is read here: in containers the
orchestrator injects variables). Logging is configured before the app is built so start-up
problems are logged in the production format too.
"""

from __future__ import annotations

from pizzapulse.config import load_settings
from pizzapulse.logging_setup import configure_logging
from pizzapulse.web import create_app

settings = load_settings()
configure_logging(settings.log_level, settings.log_format)
app = create_app(settings)
