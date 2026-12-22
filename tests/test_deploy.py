"""Native deployment controls, live-drill boundaries and quota persistence."""

import os
import runpy
import secrets
import sys
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
import yaml
from test_production import ENV
from test_web import FakeBackend, FakeRepository
from werkzeug.test import Client

from evals.fallback import BlockGroq
from pizzapulse import monitoring
from pizzapulse.agent import free
from pizzapulse.agent.quota import PostgresBudget
from pizzapulse.config import ConfigError, FreeProvider, load_settings
from pizzapulse.web import create_app

PUBLIC = {
    **ENV,
    "PUBLIC_HOST": "store.example.org",
    "TRUST_PROXY_HOPS": "1",
    "SESSION_COOKIE_SECURE": "true",
    "FLASK_SECRET_KEY": secrets.token_urlsafe(48),
}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PUBLIC_HOST", "http://bad"),
        ("SESSION_COOKIE_SECURE", "false"),
        ("TRUST_PROXY_HOPS", "0"),
        ("FLASK_SECRET_KEY", "a" * 48),
    ],
)
def test_public_requires_secure_settings(key, value):
    with pytest.raises(ConfigError):
        load_settings({**PUBLIC, key: value})


def test_public_requires_persistent_cap():
    env = {**PUBLIC, "LLM_MODE": "free", "GROQ_API_KEY": "fixture"}
    with pytest.raises(ConfigError, match="LLM_POSTGRES_BUDGET"):
        load_settings(env)
    assert load_settings({**env, "LLM_POSTGRES_BUDGET": "true"}).free_llm.persistent


def test_public_service(monkeypatch):
    monkeypatch.setenv("FLASK_DEBUG", "1")
    app = create_app(load_settings(PUBLIC), repository=FakeRepository(), backend=FakeBackend())
    client = app.test_client()
    base = "http://store.example.org"
    assert not app.debug and app.config["SESSION_COOKIE_HTTPONLY"]
    assert app.config["SESSION_COOKIE_SECURE"] and app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert client.get("/live", base_url=base).status_code == 200
    assert client.get("/health", base_url=base).location == "https://store.example.org/health"
    assert client.post("/api/v1/ask", base_url=base).status_code == 400
    assert client.get("/health", base_url="https://other.example.org").status_code == 400
    resp = client.get("/health", base_url=base, headers={"X-Forwarded-Proto": "https"})
    assert resp.status_code == 200 and "Strict-Transport-Security" in resp.headers


@pytest.mark.parametrize("path", ["/live", "/login", "/health", "/api/saved"])
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_untrusted_host_never_needs_a_template(path, scheme):
    app = create_app(load_settings(PUBLIC), repository=FakeRepository(), backend=FakeBackend())
    response = app.test_client().get(path, base_url=f"{scheme}://invalid.example")
    assert response.status_code == 400
    assert response.json["error"] == "bad_request"
    assert b"invalid.example" not in response.data
    assert response.headers["X-Request-ID"]


def test_preloaded_wsgi_builds_pools_only_in_serving_process(monkeypatch):
    settings = load_settings(PUBLIC)
    factory = Mock(
        side_effect=lambda s: create_app(s, repository=FakeRepository(), backend=FakeBackend())
    )
    monkeypatch.setattr("pizzapulse.config.load_settings", lambda: settings)
    monkeypatch.setattr("pizzapulse.web.create_app", factory)
    monkeypatch.setattr("pizzapulse.logging_setup.configure_logging", Mock())
    monkeypatch.setattr(monitoring, "configure_monitoring", Mock())
    monkeypatch.setenv("PUBLIC_HOST", PUBLIC["PUBLIC_HOST"])
    for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "PGUSER", "PGPASSWORD", "PGDATABASE"):
        monkeypatch.delenv(key, raising=False)
    entry = runpy.run_module("pizzapulse.wsgi")["app"]
    factory.assert_not_called()
    client = Client(entry)
    for pid, calls in [(101, 1), (101, 1), (102, 2)]:
        monkeypatch.setattr(os, "getpid", lambda pid=pid: pid)
        response = client.get("/health", base_url="https://store.example.org")
        assert response.status_code == 200
        assert factory.call_count == calls


def test_optional_monitoring(monkeypatch):
    sdk = Mock()
    monkeypatch.setitem(sys.modules, "sentry_sdk", sdk)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monitoring.configure_monitoring()
    sdk.init.assert_not_called()
    monkeypatch.setenv("SENTRY_DSN", "example")
    monitoring.configure_monitoring()
    options = sdk.init.call_args.kwargs
    assert not options["data_collection"]["stack_frame_variables"]
    assert not options["data_collection"]["http_bodies"]
    scrub = options["before_send"]
    assert scrub({"message": "secret"}, {}) is None
    clean = scrub(
        {"request": {"body": "secret"}}, {"exc_info": (ValueError, ValueError("secret"), None)}
    )
    assert "secret" not in repr(clean) and "ValueError" in repr(clean)


def test_drill_never_sends_to_groq(tmp_path):
    budget = BlockGroq(1, tmp_path / "drill")
    assert budget.reserve("groq", "test") == (None, "model_cap")
    assert budget.reserve("gemini", "test")[0]
    assert budget.reserve("openrouter", "test") == (None, "daily_cap")


def test_degraded_nvidia(monkeypatch):
    conn = Mock()
    conn.getresponse.return_value = Mock(
        status=400,
        read=Mock(return_value=b"DEGRADED function cannot be invoked"),
        getheader=Mock(return_value=""),
    )
    monkeypatch.setattr(free, "HTTPSConnection", Mock(return_value=conn))
    p = FreeProvider("openrouter", (), "fixture")
    assert free.send(p, "model", "system", "user", 1).degraded
    conn.getresponse.return_value.read.return_value = b"bad request"
    assert not free.send(p, "model", "system", "user", 1).degraded
    conn.getresponse.return_value.status = 200
    conn.getresponse.return_value.read.return_value = (
        b'{"error":{"code":400,' b'"message":"DEGRADED function cannot be invoked"}}'
    )
    assert free.send(p, "model", "system", "user", 1).degraded


@pytest.mark.integration
def test_persistent_worker_budget():
    url = os.getenv("TEST_APP_DATABASE_URL")
    if not url:
        pytest.skip("requires the integration fixture")
    model = "test-" + secrets.token_hex(8)
    with psycopg.connect(url, autocommit=True) as db:
        count = db.execute("SELECT count(*) FROM app.llm_attempts").fetchone()[0]
        first = PostgresBudget(count + 1, url)
        second = PostgresBudget(count + 1, url)
        try:
            ticket, _ = first.reserve("groq", model, 3800)
            assert ticket
            assert second.reserve("groq", model)[1] == "daily_cap"
            first.finish(ticket, model, "429", 2, 60)
            assert second.reserve("groq", model)[1] == "cooldown"
        finally:
            db.execute("DELETE FROM app.llm_attempts WHERE model=%s", (model,))


def test_native_ci():
    jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]
    assert set(jobs) == {"lint", "test"}
    assert "services" not in jobs["test"]
    assert "postgresql-16-pgvector" in str(jobs)
