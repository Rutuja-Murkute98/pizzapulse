"""Application settings, read from environment variables (see ``.env.example``).

Nothing is hard-coded: hosts, credentials and limits all come from the environment.
``load_settings()`` validates everything once at start-up and raises ``ConfigError`` with every
problem listed, so a misconfigured deployment fails fast instead of mid-request.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field


class ConfigError(ValueError):
    """Raised when required settings are missing or invalid."""


@dataclass(frozen=True)
class DatabaseSettings:
    """Connection settings for the two application roles (never the admin role)."""

    host: str
    port: int
    dbname: str
    readonly_user: str
    readonly_password: str
    app_user: str
    app_password: str
    pool_min_size: int
    pool_max_size: int
    pool_timeout_s: float
    sslrootcert: str = ""

    def _tls_options(self) -> dict[str, str]:
        """Verify Neon hosts even when libpq cannot locate the system CA store."""
        if not self.host.lower().endswith(".neon.tech"):
            return {}
        import certifi

        root = certifi.where() if self.sslrootcert in ("", "system") else self.sslrootcert
        return {"sslmode": "verify-full", "sslrootcert": root}

    def readonly_conninfo(self) -> str:
        """libpq connection string for the read-only role that runs generated SQL."""
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.host,
            port=self.port,
            dbname=self.dbname,
            user=self.readonly_user,
            password=self.readonly_password or None,
            application_name="pizzapulse-readonly",
            **self._tls_options(),
        )

    def app_conninfo(self) -> str:
        """libpq connection string for the app role (logins and chat history only)."""
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.host,
            port=self.port,
            dbname=self.dbname,
            user=self.app_user,
            password=self.app_password or None,
            application_name="pizzapulse-app",
            **self._tls_options(),
        )

    def __repr__(self) -> str:  # keep passwords out of logs and tracebacks
        return (
            f"DatabaseSettings(host={self.host!r}, port={self.port}, dbname={self.dbname!r}, "
            f"readonly_user={self.readonly_user!r}, app_user={self.app_user!r}, passwords=***)"
        )


@dataclass(frozen=True)
class SafetySettings:
    """Limits applied to every generated query."""

    statement_timeout_ms: int
    max_rows: int
    max_sql_length: int
    agent_max_retries: int
    result_cache_ttl_s: int = 60  # reuse a result for the same SQL + stores; 0 = off
    result_cache_entries: int = 256


# Agent steps that classify or summarise (no SQL writing): they can run on a cheaper model.
FAST_STEPS = frozenset({"understand", "explain"})


@dataclass(frozen=True)
class LLMSettings:
    """Claude API settings. The API key is read by the Anthropic SDK itself, never stored here."""

    model: str
    timeout_s: float
    max_retries: int
    refusal_fallbacks: bool
    explain_row_limit: int
    mode: str = "claude"  # "claude", or "demo" (no API calls; built-in example queries)
    # Cheaper model for the light steps (understand, explain); "" = use ``model`` everywhere.
    fast_model: str = ""

    def model_for(self, step: str) -> str:
        """Model for one agent step: ``fast_model`` for light steps when set, else ``model``."""
        if step in FAST_STEPS and self.fast_model:
            return self.fast_model
        return self.model

    def models(self) -> frozenset[str]:
        """Every model this configuration can call."""
        return frozenset(m for m in (self.model, self.fast_model) if m)


@dataclass(frozen=True)
class WebSettings:
    """Flask settings."""

    secret_key: str
    secure_cookies: bool
    chat_requests_per_minute: int
    public_host: str = ""
    trust_proxy_hops: int = 0  # reverse proxies in front of the app (X-Forwarded-* headers)

    def __repr__(self) -> str:  # keep the secret key out of logs and tracebacks
        return (
            f"WebSettings(secret_key=***, secure_cookies={self.secure_cookies}, "
            f"chat_requests_per_minute={self.chat_requests_per_minute}, "
            f"trust_proxy_hops={self.trust_proxy_hops})"
        )


@dataclass(frozen=True)
class EmbeddingSettings:
    """Embeddings for example retrieval (Voyage AI). ``provider="none"`` = keyword ranking only."""

    provider: str = "none"  # "none" or "voyage"
    model: str = "voyage-4"
    api_key: str = ""
    timeout_s: float = 5.0

    @property
    def enabled(self) -> bool:
        """True when an embedding provider is configured."""
        return self.provider == "voyage" and bool(self.api_key)

    def __repr__(self) -> str:  # keep the API key out of logs and tracebacks
        return (
            f"EmbeddingSettings(provider={self.provider!r}, model={self.model!r}, "
            f"api_key=***, timeout_s={self.timeout_s})"
        )


PROVIDERS = ("groq", "openrouter", "gemini")
# Checked against the live free catalog before use. Explicit preferences take priority.
OPENROUTER_PREFERRED = (
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "prime-intellect/intellect-4:free",
)
SQL_MODELS = {
    "gemini": ("gemini-3.7-flash", "gemini-flash-latest", "gemma-4-31b-it", "gemini-3.6-flash"),
    "groq": ("qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"),
    "openrouter": OPENROUTER_PREFERRED,
}


@dataclass(frozen=True)
class FreeProvider:
    name: str
    models: tuple[str, ...]
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class FreeLLMSettings:
    providers: tuple[FreeProvider, ...] = ()
    timeout_s: int = 30
    max_retries: int = 2
    cooldown_s: int = 60
    daily_request_cap: int | None = None
    persistent: bool = False

    @property
    def fallback_chain(self) -> tuple[FreeProvider, ...]:
        return tuple(provider for provider in self.providers if provider.api_key)


@dataclass(frozen=True)
class Settings:
    """All application settings."""

    database: DatabaseSettings
    safety: SafetySettings
    llm: LLMSettings
    web: WebSettings
    timezone: str
    log_level: str
    log_format: str = "text"  # "text" for humans, "json" for log collectors
    embeddings: EmbeddingSettings = EmbeddingSettings()
    free_llm: FreeLLMSettings = FreeLLMSettings()


class _Reader:
    """Reads and validates env values, collecting every error before raising."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = env
        self.errors: list[str] = []

    def text(self, key: str, default: str | None = None) -> str:
        value = self.env.get(key, default)
        if value is None or value == "":
            self.errors.append(f"{key} is required")
            return ""
        return value

    def integer(self, key: str, default: int, low: int, high: int) -> int:
        raw = self.env.get(key)
        if raw is None or raw == "":
            return default
        try:
            value = int(raw)
        except ValueError:
            self.errors.append(f"{key} must be an integer, got {raw!r}")
            return default
        if not low <= value <= high:
            self.errors.append(f"{key} must be between {low} and {high}, got {value}")
        return value

    def boolean(self, key: str, default: bool) -> bool:
        raw = self.env.get(key)
        if raw is None or raw == "":
            return default
        if raw.strip().lower() in ("1", "true", "yes", "on"):
            return True
        if raw.strip().lower() in ("0", "false", "no", "off"):
            return False
        self.errors.append(f"{key} must be true or false, got {raw!r}")
        return default


def _free_settings(r: _Reader) -> FreeLLMSettings:
    def csv(key: str) -> tuple[str, ...]:
        return tuple(s.strip() for s in r.env.get(key, "").split(",") if s.strip())

    order = tuple(s.lower() for s in csv("LLM_PROVIDER_ORDER")) or PROVIDERS
    if len(order) != len(PROVIDERS) or set(order) != set(PROVIDERS):
        r.errors.append("LLM_PROVIDER_ORDER must list gemini, groq and openrouter once each")
        order = PROVIDERS
    models = {
        "gemini": csv("GEMINI_MODEL") or SQL_MODELS["gemini"][:1],
        "groq": csv("GROQ_MODEL") or SQL_MODELS["groq"],
        "openrouter": csv("OPENROUTER_MODELS"),
    }
    providers = tuple(
        FreeProvider(name, models[name], r.env.get(f"{name.upper()}_API_KEY", "").strip())
        for name in order
    )
    return FreeLLMSettings(
        providers=providers,
        timeout_s=r.integer("LLM_REQUEST_TIMEOUT_SECONDS", 30, 1, 600),
        max_retries=r.integer("LLM_MAX_RETRIES", 2, 0, 5),
        cooldown_s=r.integer("LLM_COOLDOWN_SECONDS", 60, 0, 86400),
        persistent=r.boolean("LLM_POSTGRES_BUDGET", False),
        daily_request_cap=(
            r.integer("LLM_DAILY_REQUEST_CAP", 0, 1, 2147483647)
            if r.env.get("LLM_DAILY_REQUEST_CAP", "").strip()
            else None
        ),
    )


def load_free_llm_settings(env: Mapping[str, str] | None = None) -> FreeLLMSettings:
    """Read provider settings without requiring a database or a Claude key."""
    reader = _Reader(os.environ if env is None else env)
    settings = _free_settings(reader)
    if reader.errors:
        raise ConfigError("; ".join(reader.errors))
    return settings


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from ``env`` (default: ``os.environ``). Raises ConfigError if invalid."""
    r = _Reader(os.environ if env is None else env)
    database = DatabaseSettings(
        host=r.text("POSTGRES_HOST", "localhost"),
        port=r.integer("POSTGRES_PORT", 5432, 1, 65535),
        dbname=r.text("POSTGRES_DB"),
        readonly_user=r.text("DB_READONLY_USER"),
        readonly_password=r.env.get("DB_READONLY_PASSWORD", ""),
        app_user=r.text("DB_APP_USER"),
        app_password=r.env.get("DB_APP_PASSWORD", ""),
        pool_min_size=r.integer("DB_POOL_MIN_SIZE", 1, 0, 50),
        pool_max_size=r.integer("DB_POOL_MAX_SIZE", 10, 1, 100),
        sslrootcert=r.env.get("PGSSLROOTCERT", "").strip(),
        pool_timeout_s=float(r.integer("DB_POOL_TIMEOUT_S", 10, 1, 120)),
    )
    safety = SafetySettings(
        statement_timeout_ms=r.integer("SQL_STATEMENT_TIMEOUT_MS", 5000, 100, 60000),
        max_rows=r.integer("SQL_MAX_ROWS", 500, 1, 10000),
        max_sql_length=r.integer("SQL_MAX_LENGTH", 10000, 100, 100000),
        agent_max_retries=r.integer("AGENT_MAX_RETRIES", 3, 1, 10),
        result_cache_ttl_s=r.integer("RESULT_CACHE_TTL_S", 60, 0, 3600),
        result_cache_entries=r.integer("RESULT_CACHE_ENTRIES", 256, 1, 10000),
    )
    if database.readonly_user and database.readonly_user == database.app_user:
        r.errors.append("DB_READONLY_USER and DB_APP_USER must be different roles")
    if database.pool_min_size > database.pool_max_size:
        r.errors.append("DB_POOL_MIN_SIZE must not exceed DB_POOL_MAX_SIZE")
    free_llm = _free_settings(r)
    llm = LLMSettings(
        model=r.text("CLAUDE_MODEL", "claude-sonnet-5-5"),
        timeout_s=float(r.integer("LLM_TIMEOUT_S", 60, 5, 600)),
        max_retries=free_llm.max_retries,
        refusal_fallbacks=r.boolean("LLM_REFUSAL_FALLBACKS", True),
        explain_row_limit=r.integer("EXPLAIN_ROW_LIMIT", 50, 1, 500),
        mode=r.env.get("LLM_MODE", "claude").strip().lower() or "claude",
        fast_model=r.env.get("CLAUDE_MODEL_FAST", "").strip(),
    )
    if llm.mode not in ("claude", "demo", "free"):
        r.errors.append(f"LLM_MODE must be 'claude', 'free' or 'demo', got {llm.mode!r}")
    if llm.mode == "free" and not free_llm.fallback_chain:
        r.errors.append("LLM_MODE=free requires at least one provider key")
    web = WebSettings(
        public_host=r.env.get("PUBLIC_HOST", "").strip().lower(),
        secret_key=r.env.get("FLASK_SECRET_KEY", ""),
        secure_cookies=r.boolean("SESSION_COOKIE_SECURE", False),
        chat_requests_per_minute=r.integer("CHAT_REQUESTS_PER_MINUTE", 10, 1, 600),
        trust_proxy_hops=r.integer("TRUST_PROXY_HOPS", 0, 0, 5),
    )
    if web.public_host:
        import re

        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", web.public_host):
            r.errors.append("PUBLIC_HOST must be a DNS name without scheme or path")
        if len(set(web.secret_key)) < 16 or len(web.secret_key) < 32:
            r.errors.append("Generate a random FLASK_SECRET_KEY for public deployment")
        if not web.secure_cookies or web.trust_proxy_hops != 1:
            r.errors.append(
                "PUBLIC_HOST requires SESSION_COOKIE_SECURE=true and TRUST_PROXY_HOPS=1"
            )
        if llm.mode == "free" and not free_llm.persistent:
            r.errors.append("Set LLM_POSTGRES_BUDGET=true for public free mode")
    settings = Settings(
        database=database,
        safety=safety,
        llm=llm,
        free_llm=free_llm,
        web=web,
        timezone=r.text("APP_TIMEZONE", "Asia/Kolkata"),
        log_level=r.text("LOG_LEVEL", "INFO").upper(),
        log_format=r.env.get("LOG_FORMAT", "text").strip().lower() or "text",
        embeddings=EmbeddingSettings(
            provider=r.env.get("EMBEDDINGS_PROVIDER", "none").strip().lower() or "none",
            model=r.env.get("VOYAGE_MODEL", "voyage-4").strip() or "voyage-4",
            api_key=r.env.get("VOYAGE_API_KEY", "").strip(),
            timeout_s=float(r.integer("EMBEDDINGS_TIMEOUT_S", 5, 1, 60)),
        ),
    )
    if settings.embeddings.provider not in ("none", "voyage"):
        r.errors.append(
            f"EMBEDDINGS_PROVIDER must be 'none' or 'voyage', got {settings.embeddings.provider!r}"
        )
    elif settings.embeddings.provider == "voyage" and not settings.embeddings.api_key:
        r.errors.append("VOYAGE_API_KEY is required when EMBEDDINGS_PROVIDER=voyage")
    if settings.log_format not in ("text", "json"):
        r.errors.append(f"LOG_FORMAT must be 'text' or 'json', got {settings.log_format!r}")
    if r.errors:
        raise ConfigError("invalid configuration: " + "; ".join(r.errors))
    return settings
