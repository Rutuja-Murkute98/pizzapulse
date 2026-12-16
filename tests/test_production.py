"""Tests for production wiring: settings, JSON logging, proxy headers, deployment files."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml

from pizzapulse.config import ConfigError, load_settings
from pizzapulse.logging_setup import JsonFormatter, configure_logging
from pizzapulse.web import create_app

ROOT = Path(__file__).resolve().parents[1]
ENV = {
    "POSTGRES_DB": "pp",
    "DB_READONLY_USER": "ro",
    "DB_APP_USER": "app",
    "FLASK_SECRET_KEY": "x" * 48,
}


def test_production_settings() -> None:
    s = load_settings(
        {**ENV, "LOG_FORMAT": "JSON", "TRUST_PROXY_HOPS": "1", "SESSION_COOKIE_SECURE": "true"}
    )
    assert s.log_format == "json" and s.web.trust_proxy_hops == 1 and s.web.secure_cookies
    with pytest.raises(ConfigError, match="LOG_FORMAT"):
        load_settings({**ENV, "LOG_FORMAT": "xml"})
    with pytest.raises(ConfigError, match="TRUST_PROXY_HOPS"):
        load_settings({**ENV, "TRUST_PROXY_HOPS": "9"})


def test_json_formatter_one_line_with_extras() -> None:
    record = logging.makeLogRecord(
        {
            "name": "pizzapulse.web",
            "levelname": "INFO",
            "msg": "chat %s",
            "args": ("ok",),
            "request_id": "r1",
        }
    )
    line = JsonFormatter().format(record)
    data = json.loads(line)
    assert "\n" not in line
    assert data["message"] == "chat ok" and data["request_id"] == "r1"
    assert data["level"] == "INFO" and data["logger"] == "pizzapulse.web"


def test_configure_logging_replaces_handlers() -> None:
    configure_logging("WARNING", "json")
    configure_logging("INFO", "json")
    root = logging.getLogger()
    assert len(root.handlers) == 1 and isinstance(root.handlers[0].formatter, JsonFormatter)
    assert logging.getLogger("anthropic").level >= logging.WARNING
    configure_logging("INFO", "text")


def _app(hops: int):  # type: ignore[no-untyped-def]
    from test_web import FakeBackend, FakeRepository

    settings = load_settings({**ENV, "TRUST_PROXY_HOPS": str(hops)})
    app = create_app(settings, repository=FakeRepository(), backend=FakeBackend())

    @app.get("/_whoami")
    def whoami():  # type: ignore[no-untyped-def]
        from flask import request

        return {"ip": request.remote_addr, "scheme": request.scheme}

    return app.test_client()


def test_proxy_headers_trusted_only_when_configured() -> None:
    headers = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}
    behind_proxy = _app(1).get("/_whoami", headers=headers).get_json()
    assert behind_proxy == {"ip": "203.0.113.9", "scheme": "https"}
    direct = _app(0).get("/_whoami", headers=headers).get_json()
    assert direct["ip"] != "203.0.113.9" and direct["scheme"] == "http"  # spoofing ignored


# ------------------------------------------------------------------- deployment files
def test_compose_file_structure() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert {"db", "web", "seed", "proxy"} <= set(services)
    db, web = services["db"], services["web"]
    assert "ports" not in db  # the database is never published
    assert web["depends_on"]["db"]["condition"] == "service_healthy"
    assert web["read_only"] is True and "no-new-privileges:true" in web["security_opt"]
    assert web["environment"]["POSTGRES_HOST"] == "db"
    scheduler = services["scheduler"]
    for service in (web, scheduler):
        assert "POSTGRES_PASSWORD" not in service["environment"]
        assert "POSTGRES_USER" not in service["environment"]
        assert "POSTGRES_PASSWORD" not in service.get("env_file", [])
    for path in ("./db/schema.sql", "./db/roles.sql", "./db/init/02-roles.sh"):
        assert any(v.startswith(path + ":") for v in db["volumes"]), path
        assert (ROOT / path).exists()


def test_dockerignore_keeps_secrets_out() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for entry in (".env", ".venv", "data/generated", "evals/results", ".git"):
        assert entry in ignored


def test_dockerfile_runs_as_non_root_with_gunicorn() -> None:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER app" in text and "pizzapulse.wsgi:app" in text and "HEALTHCHECK" in text
    assert "COPY .env" not in text
