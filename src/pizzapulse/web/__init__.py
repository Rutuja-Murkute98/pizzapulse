"""Flask app factory: one app serves the JSON API and the Jinja2 pages (ADR-0001).

app = create_app()                       # production: settings and pools from the env
app = create_app(settings, repository=fake_repo, backend=fake_backend)   # tests
"""

from __future__ import annotations

import atexit
import logging
import time
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from flask import Flask, abort, g, jsonify, redirect, render_template, request
from werkzeug.exceptions import HTTPException, SecurityError
from werkzeug.middleware.proxy_fix import ProxyFix

from pizzapulse.config import ConfigError, Settings, load_settings
from pizzapulse.web.security import RateLimiter, add_security_headers

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

    from pizzapulse.learning import LearningStore
    from pizzapulse.reports import ScheduleStore
    from pizzapulse.web.aliases import AliasStore
    from pizzapulse.web.backend import ChatBackend
    from pizzapulse.web.ratelimit import Limiter
    from pizzapulse.web.repository import Repository
    from pizzapulse.web.tokens import TokenStore

logger = logging.getLogger("pizzapulse.web")

MIN_SECRET_LENGTH = 32
LOGIN_ATTEMPTS_PER_MINUTE = 10


def _check_secret(secret: str, testing: bool) -> None:
    if testing:
        return
    if len(secret) < MIN_SECRET_LENGTH or "change-me" in secret:
        raise ConfigError(
            "FLASK_SECRET_KEY must be a random string of at least 32 characters "
            '(python -c "import secrets; print(secrets.token_urlsafe(48))")'
        )


def _app_pool(settings: Settings) -> ConnectionPool:
    from psycopg_pool import ConnectionPool

    return ConnectionPool(
        conninfo=settings.database.app_conninfo(),
        min_size=min(settings.database.pool_min_size, 1),
        max_size=max(2, settings.database.pool_max_size // 2),
        timeout=settings.database.pool_timeout_s,
        check=ConnectionPool.check_connection,
        name="pizzapulse-app",
        kwargs={"autocommit": True},
    )


def _limiter(pool: ConnectionPool | None, name: str, per_minute: int) -> Limiter:
    """Shared (database) limits in production; per-process limits when fakes are injected."""
    if pool is None:
        return RateLimiter(per_minute)
    from pizzapulse.web.ratelimit import PgRateLimiter

    return PgRateLimiter(pool, name, per_minute)


def create_live_app(settings: Settings, *, testing: bool = False) -> Flask:
    """Shared HTTP security and liveness, independent of application services."""
    _check_secret(settings.web.secret_key, testing)

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=settings.web.secret_key or "test-only-secret",
        TESTING=testing,
        DEBUG=False,
        SESSION_COOKIE_NAME="pizzapulse_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=settings.web.secure_cookies,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=16 * 1024,
        JSON_SORT_KEYS=False,
    )

    hops = settings.web.trust_proxy_hops
    if hops:  # behind a reverse proxy: trust its X-Forwarded-For / -Proto headers
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app, x_for=hops, x_proto=hops, x_host=0
        )

    _register_hooks(app)
    if settings.web.public_host:
        app.config["TRUSTED_HOSTS"] = [settings.web.public_host]

        @app.before_request
        def require_tls():  # type: ignore[no-untyped-def]
            if isinstance(request.routing_exception, SecurityError):
                return None  # Let Flask reject an untrusted host before redirecting.
            if request.path == "/live" or request.is_secure:
                return None
            if request.method not in ("GET", "HEAD"):
                abort(400)
            return redirect(
                "https://" + settings.web.public_host + request.full_path.removesuffix("?"), 308
            )

        @app.after_request
        def hsts(response):  # type: ignore[no-untyped-def]
            if request.is_secure:
                response.headers["Strict-Transport-Security"] = "max-age=31536000"
            return response

    @app.get("/live")
    def liveness() -> dict[str, str]:
        return {"status": "ok"}

    return app


def create_app(
    settings: Settings | None = None,
    *,
    repository: Repository | None = None,
    backend: ChatBackend | None = None,
    learning: LearningStore | None = None,
    aliases: AliasStore | None = None,
    tokens: TokenStore | None = None,
    schedules: ScheduleStore | None = None,
    testing: bool = False,
) -> Flask:
    """Build the Flask app. Pools are created unless fakes are injected."""
    settings = settings or load_settings()
    # Keep the analytics stack and database drivers out of Gunicorn's preload path.
    from pizzapulse.db import create_readonly_pool
    from pizzapulse.learning import PgLearningStore, create_selector
    from pizzapulse.reports import PgScheduleStore
    from pizzapulse.semantic import load_catalog
    from pizzapulse.web import account, admin, api, api_v1, auth, inbox, pages
    from pizzapulse.web import schedules as schedules_bp
    from pizzapulse.web.aliases import CachedAliases, PgAliasStore
    from pizzapulse.web.backend import AgentBackend
    from pizzapulse.web.context import EXTENSION_KEY, AppServices
    from pizzapulse.web.repository import PgRepository
    from pizzapulse.web.tokens import PgTokenStore

    app = create_live_app(settings, testing=testing)
    pools: list[ConnectionPool] = []
    app_pool: ConnectionPool | None = None
    if repository is None:
        app_pool = _app_pool(settings)
        pools.append(app_pool)
        repository = PgRepository(app_pool)
    if learning is None and app_pool is not None:
        learning = PgLearningStore(app_pool)
    if aliases is None and app_pool is not None:
        aliases = PgAliasStore(app_pool)
    if tokens is None and app_pool is not None:
        tokens = PgTokenStore(app_pool)
    if schedules is None and app_pool is not None:
        schedules = PgScheduleStore(app_pool)
    catalog = load_catalog()
    alias_cache = CachedAliases(catalog.stores, aliases) if aliases is not None else None
    if backend is None:
        readonly_pool = create_readonly_pool(settings.database)
        pools.append(readonly_pool)
        examples = create_selector(catalog, app_pool, settings.embeddings) if app_pool else None
        backend = AgentBackend(
            settings, readonly_pool, examples=examples, store_aliases=alias_cache
        )
    for pool in pools:
        atexit.register(pool.close)

    app.extensions[EXTENSION_KEY] = AppServices(
        repository=repository,
        backend=backend,
        chat_limiter=_limiter(app_pool, "chat", settings.web.chat_requests_per_minute),
        login_limiter=_limiter(app_pool, "login", LOGIN_ATTEMPTS_PER_MINUTE),
        learning=learning,
        aliases=aliases,
        alias_cache=alias_cache,
        tokens=tokens,
        schedules=schedules,
    )
    app.register_blueprint(auth.bp)
    app.register_blueprint(pages.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(account.bp)
    app.register_blueprint(api_v1.bp)
    app.register_blueprint(inbox.bp)
    app.register_blueprint(schedules_bp.bp)
    if backend.demo_mode:
        logger.warning("LLM_MODE=demo: answers come from built-in example queries, not Claude")
    logger.info(
        "example retrieval: %s",
        (
            f"keyword + {settings.embeddings.model} embeddings"
            if settings.embeddings.enabled
            else "keyword only (EMBEDDINGS_PROVIDER=none)"
        ),
    )
    return app


def _wants_json() -> bool:
    return request.path.startswith("/api/") or request.path == "/health"


def _register_hooks(app: Flask) -> None:
    @app.before_request
    def start_request() -> None:
        g.request_id = uuid.uuid4().hex
        g.started = time.perf_counter()

    @app.after_request
    def finish_request(response):  # type: ignore[no-untyped-def]
        response.headers["X-Request-ID"] = g.get("request_id", "")
        if not request.path.startswith("/static/"):
            elapsed_ms = round((time.perf_counter() - g.get("started", time.perf_counter())) * 1000)
            fields = {
                "request_id": g.get("request_id"),
                "method": request.method,
                "path": request.path,
                "status": response.status_code,
                "duration_ms": elapsed_ms,
            }
            # Same facts as separate fields, so JSON log collectors can filter on them.
            logger.info(
                "%s %s -> %s in %d ms",
                request.method,
                request.path,
                response.status_code,
                elapsed_ms,
                extra=fields,
            )
        return add_security_headers(response)

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):  # type: ignore[no-untyped-def]
        # Host validation can fail before Flask has a URL adapter for templates.
        if isinstance(exc, SecurityError):
            return jsonify(error="bad_request", request_id=g.get("request_id")), 400
        if _wants_json():
            return (
                jsonify(
                    error=exc.name.lower().replace(" ", "_"),
                    message=exc.description,
                    request_id=g.get("request_id"),
                ),
                exc.code,
            )
        return render_template("error.html", code=exc.code, message=exc.name), exc.code

    @app.errorhandler(Exception)
    def unexpected_error(exc: Exception):  # type: ignore[no-untyped-def]
        logger.exception("unhandled error, request_id=%s", g.get("request_id"))
        if _wants_json():
            return (
                jsonify(
                    error="internal",
                    message="Something went wrong. Please try again.",
                    request_id=g.get("request_id"),
                ),
                500,
            )
        return render_template("error.html", code=500, message="Something went wrong"), 500
