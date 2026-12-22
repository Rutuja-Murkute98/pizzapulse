"""Tests for pizzapulse.config."""

from __future__ import annotations

import pytest

from pizzapulse.config import ConfigError, load_settings

BASE = {
    "POSTGRES_HOST": "db",
    "POSTGRES_PORT": "5433",
    "POSTGRES_DB": "pizzapulse",
    "DB_READONLY_USER": "pp_ro",
    "DB_READONLY_PASSWORD": "secret-ro",
    "DB_APP_USER": "pp_app",
    "DB_APP_PASSWORD": "secret-app",
}


def test_defaults_and_values() -> None:
    s = load_settings(BASE)
    assert s.database.port == 5433
    assert s.safety.statement_timeout_ms == 5000 and s.safety.max_rows == 500
    assert s.timezone == "Asia/Kolkata"
    info = s.database.readonly_conninfo()
    assert "user=pp_ro" in info and "host=db" in info and "application_name" in info


def test_overrides() -> None:
    s = load_settings(
        {**BASE, "SQL_STATEMENT_TIMEOUT_MS": "2500", "SQL_MAX_ROWS": "50", "LOG_LEVEL": "debug"}
    )
    assert s.safety.statement_timeout_ms == 2500 and s.safety.max_rows == 50
    assert s.log_level == "DEBUG"


def test_all_errors_reported_together() -> None:
    env = {k: v for k, v in BASE.items() if k not in ("POSTGRES_DB", "DB_READONLY_USER")}
    env["SQL_MAX_ROWS"] = "lots"
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    message = str(info.value)
    assert "POSTGRES_DB" in message and "DB_READONLY_USER" in message and "SQL_MAX_ROWS" in message


@pytest.mark.parametrize(
    ("key", "value"),
    [("SQL_STATEMENT_TIMEOUT_MS", "10"), ("SQL_MAX_ROWS", "0"), ("POSTGRES_PORT", "70000")],
)
def test_out_of_range_rejected(key: str, value: str) -> None:
    with pytest.raises(ConfigError, match=key):
        load_settings({**BASE, key: value})


def test_roles_must_differ() -> None:
    with pytest.raises(ConfigError, match="different roles"):
        load_settings({**BASE, "DB_APP_USER": "pp_ro"})


def test_secrets_not_in_repr() -> None:
    s = load_settings({**BASE, "FLASK_SECRET_KEY": "flask-secret-value-123"})
    for text in (repr(s.database), repr(s.web), repr(s)):
        for value in ("secret-ro", "secret-app", "flask-secret-value-123"):
            assert value not in text


def test_fast_model_routing() -> None:
    s = load_settings({**BASE, "CLAUDE_MODEL_FAST": "claude-haiku-5-5"})
    assert s.llm.model_for("understand") == "claude-haiku-5-5"
    assert s.llm.model_for("explain") == "claude-haiku-5-5"
    assert s.llm.model_for("generate_sql") == s.llm.model
    assert s.llm.models() == {s.llm.model, "claude-haiku-5-5"}


def test_fast_model_defaults_to_main_model() -> None:
    s = load_settings(BASE)
    assert s.llm.fast_model == "" and s.llm.model_for("understand") == s.llm.model
    assert s.llm.models() == {s.llm.model}


def test_embeddings_off_by_default() -> None:
    s = load_settings(BASE)
    assert s.embeddings.provider == "none" and not s.embeddings.enabled
    assert s.embeddings.model == "voyage-4"


def test_voyage_needs_a_key_and_hides_it() -> None:
    with pytest.raises(ConfigError, match="VOYAGE_API_KEY"):
        load_settings({**BASE, "EMBEDDINGS_PROVIDER": "voyage"})
    s = load_settings(
        {**BASE, "EMBEDDINGS_PROVIDER": "voyage", "VOYAGE_API_KEY": "pa-secret-key-1"}
    )
    assert s.embeddings.enabled and "pa-secret-key-1" not in repr(s)


def test_unknown_embedding_provider_rejected() -> None:
    with pytest.raises(ConfigError, match="EMBEDDINGS_PROVIDER"):
        load_settings({**BASE, "EMBEDDINGS_PROVIDER": "openai"})


@pytest.mark.parametrize("root", ["system", "", "/custom CA/root.pem"])
def test_neon_verifies_certificate_and_hostname_for_both_roles(root: str) -> None:
    import certifi
    from psycopg.conninfo import conninfo_to_dict

    env = {**BASE, "POSTGRES_HOST": "example.aws.neon.tech", "PGSSLMODE": "require"}
    if root:
        env["PGSSLROOTCERT"] = root
    db = load_settings(env).database
    for dsn in (db.app_conninfo(), db.readonly_conninfo()):
        options = conninfo_to_dict(dsn)
        assert options["sslmode"] == "verify-full"
        assert options["sslrootcert"] == (root if root.startswith("/") else certifi.where())


def test_non_neon_connections_keep_libpq_defaults() -> None:
    db = load_settings(BASE).database
    for dsn in (db.app_conninfo(), db.readonly_conninfo()):
        assert "sslmode=" not in dsn
        assert "sslrootcert=" not in dsn
