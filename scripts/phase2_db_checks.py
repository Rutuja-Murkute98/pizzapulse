"""Create isolated PostgreSQL fixtures and run Phase 2 database verification.

Secrets are read from .env or generated at runtime. Test-only connection URLs are stored in the
Git-ignored .env.phase2-test file so pytest can inherit them without printing credentials.
This script never drops databases or roles and refuses name collisions before creating anything.
"""

from __future__ import annotations

import logging
import os
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import psycopg
from dotenv import dotenv_values
from psycopg import sql

logger = logging.getLogger("phase2_db_checks")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
PG_BIN = Path(r"C:\Program Files\PostgreSQL\16\bin")
PSQL = PG_BIN / "psql.exe"
PG_DUMP = PG_BIN / "pg_dump.exe"
PG_RESTORE = PG_BIN / "pg_restore.exe"


def _run(args: list[str], env: dict[str, str], label: str) -> str:
    result = subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    if result.returncode:
        # Driver and CLI diagnostics do not echo passwords; redact any accidental occurrence.
        safe = result.stderr
        for secret in (env.get("PGPASSWORD", ""), env.get("PP_TEST_SECRET", "")):
            if secret:
                safe = safe.replace(secret, "<redacted>")
        raise RuntimeError(f"{label} failed (exit {result.returncode}): {safe[-2000:]}")
    return result.stdout


def _psql(db: str, file: Path, env: dict[str, str], *variables: str) -> None:
    _run(
        [
            str(PSQL),
            "--no-psqlrc",
            "--set=ON_ERROR_STOP=1",
            "--host=localhost",
            "--port=5432",
            f"--username={env['PGUSER']}",
            f"--dbname={db}",
            *variables,
            f"--file={file}",
        ],
        env,
        f"psql {file.name} on {db}",
    )


def _roles(
    db: str,
    app_role: str,
    ro_role: str,
    app_pw: str,
    ro_pw: str,
    env: dict[str, str],
) -> None:
    _psql(
        db,
        ROOT / "db" / "roles.sql",
        env,
        f"--set=app_user={app_role}",
        f"--set=app_password={app_pw}",
        f"--set=readonly_user={ro_role}",
        f"--set=readonly_password={ro_pw}",
        "--set=statement_timeout_ms=5000",
    )


def _conninfo(db: str, role: str, password: str) -> str:
    return f"postgresql://{quote(role)}:{quote(password)}@localhost:5432/{quote(db)}"


def _count_tables(conn: psycopg.Connection) -> dict[str, int]:
    tables = conn.execute(
        "SELECT schemaname, tablename FROM pg_tables "
        "WHERE schemaname IN ('analytics','app','pii') ORDER BY 1,2"
    ).fetchall()
    return {
        f"{schema}.{table}": int(
            conn.execute(
                sql.SQL("SELECT count(*) FROM {}.{}").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            ).fetchone()[0]
        )
        for schema, table in tables
    }


def _resume_existing_run() -> int:
    """Continue a previously created test setup without altering any existing roles."""
    values = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    saved = {k: v for k, v in dotenv_values(ROOT / ".env.phase2-test").items() if v is not None}
    admin, admin_password = values.get("POSTGRES_USER", ""), values.get("POSTGRES_PASSWORD", "")
    tag = saved.get("PHASE2_TAG", "")
    if not admin or not admin_password or not tag or len(tag) != 6:
        raise RuntimeError("Saved test setup or PostgreSQL admin credentials are incomplete")
    names = {
        key: saved.get(f"PHASE2_{key.upper()}_DB", "")
        for key in ("integration", "scratch", "migration", "restore")
    }
    roles = {
        "app": saved.get("PHASE2_TEST_APP_ROLE", ""),
        "ro": saved.get("PHASE2_TEST_READONLY_ROLE", ""),
        "migration_app": saved.get("PHASE2_MIGRATION_APP_ROLE", ""),
        "migration_ro": saved.get("PHASE2_MIGRATION_READONLY_ROLE", ""),
    }
    passwords = {
        "app": saved.get("PHASE2_TEST_APP_PASSWORD", ""),
        "ro": saved.get("PHASE2_TEST_READONLY_PASSWORD", ""),
        "migration_app": saved.get("PHASE2_MIGRATION_APP_PASSWORD", ""),
        "migration_ro": saved.get("PHASE2_MIGRATION_READONLY_PASSWORD", ""),
    }
    required_urls = (
        "TEST_DATABASE_URL",
        "TEST_APP_DATABASE_URL",
        "TEST_READONLY_DATABASE_URL",
        "TEST_SCRATCH_DATABASE_URL",
    )
    if any(not names[k] for k in names) or any(not role for role in roles.values()):
        raise RuntimeError("Saved test database names or role names are incomplete")
    if any(not saved.get(k) for k in required_urls) or any(not pw for pw in passwords.values()):
        raise RuntimeError("Saved test URLs or credentials are incomplete")

    pg_env = os.environ.copy()
    pg_env.update(
        PGHOST="localhost",
        PGPORT="5432",
        PGUSER=admin,
        PGPASSWORD=admin_password,
        PGDATABASE="postgres",
    )
    pg_env["ANTHROPIC_API_KEY"] = ""
    with psycopg.connect(
        host="localhost",
        port=5432,
        dbname="postgres",
        user=admin,
        password=admin_password,
        connect_timeout=5,
    ) as conn:
        existing_dbs = {row[0] for row in conn.execute("SELECT datname FROM pg_database")}
        existing_roles = {row[0] for row in conn.execute("SELECT rolname FROM pg_roles")}
        if not set(names.values()).issubset(existing_dbs):
            raise RuntimeError(
                "A previously created test database is missing; no resources changed"
            )
        if not set(roles.values()).issubset(existing_roles):
            raise RuntimeError("A previously created test role is missing; no resources changed")

    fixture_dir = ROOT / f"phase2-fixtures-{tag}"
    dump_path = ROOT / f"phase2-backup-{tag}.dump"
    if not fixture_dir.is_dir():
        raise RuntimeError("Generated synthetic fixture directory is missing")

    # Check the already-applied migrations and grants read-only; do not rerun roles.sql here.
    with psycopg.connect(
        host="localhost",
        port=5432,
        dbname=names["migration"],
        user=admin,
        password=admin_password,
    ) as conn:
        run_at = conn.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema='app' "
            "AND table_name='notifications' AND column_name='run_at'"
        ).fetchone()[0]
        index = conn.execute(
            "SELECT count(*) FROM pg_indexes WHERE schemaname='app' "
            "AND indexname='notifications_schedule_run_kind_uidx'"
        ).fetchone()[0]
        grants = conn.execute(
            "SELECT has_table_privilege(%s,'app.schedules','SELECT,INSERT,DELETE'), "
            "has_column_privilege(%s,'app.schedules','claimed_at','UPDATE'), "
            "has_table_privilege(%s,'app.notifications','SELECT,INSERT,DELETE')",
            (roles["migration_app"],) * 3,
        ).fetchone()
        if run_at != 1 or index != 1 or grants != (True, True, True):
            raise RuntimeError("Migration or role grant verification failed; no roles were changed")
    logger.info("Migration 008/009 state and test-only role grants reverified (read-only).")

    # Add local runtime config for restart/health checks to the ignored test credential file.
    if not all(saved.get(k) for k in ("POSTGRES_PORT", "DB_APP_PASSWORD", "FLASK_SECRET_KEY")):
        runtime_values = {
            "POSTGRES_HOST": "localhost",
            "POSTGRES_PORT": "5432",
            "POSTGRES_DB": names["integration"],
            "DB_APP_USER": roles["app"],
            "DB_APP_PASSWORD": passwords["app"],
            "DB_READONLY_USER": roles["ro"],
            "DB_READONLY_PASSWORD": passwords["ro"],
            "FLASK_SECRET_KEY": secrets.token_urlsafe(48),
            "FLASK_PORT": "5199",
            "LLM_MODE": "demo",
            "LOG_FORMAT": "json",
            "SCHEDULER_POLL_SECONDS": "10",
        }
        with (ROOT / ".env.phase2-test").open("a", encoding="utf-8") as handle:
            for key, value in runtime_values.items():
                handle.write(f"{key}={value}\n")
        saved.update(runtime_values)

    # Load the synthetic dataset only if this new test database is still empty.
    from data.load import load

    with psycopg.connect(saved["TEST_DATABASE_URL"], autocommit=True) as conn:
        stores = conn.execute("SELECT count(*) FROM analytics.stores").fetchone()[0]
        if stores == 0:
            loaded = load(conn, fixture_dir)
            logger.info(
                "Loaded synthetic data: %s rows across %s tables.",
                sum(loaded.values()),
                len(loaded),
            )
        else:
            logger.info("Synthetic dataset already present (%s stores); not reloading it.", stores)

    if not dump_path.exists():
        test_env = os.environ.copy()
        test_env.update(saved)
        test_env["ANTHROPIC_API_KEY"] = ""
        test_env["VOYAGE_API_KEY"] = ""
        test_env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + str(ROOT)
        base = ROOT / "test-tmp-phase2-20261216" / f"db-suite-{secrets.token_hex(3)}"
        if base.exists():
            raise RuntimeError("Pytest basetemp collision; refusing to reuse it")
        suite = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-rs",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(base),
            ],
            cwd=ROOT,
            env=test_env,
            text=True,
            check=False,
        )
        if suite.returncode:
            raise RuntimeError(f"Full pytest suite failed with exit code {suite.returncode}")

        with psycopg.connect(
            host="localhost",
            port=5432,
            dbname=names["restore"],
            user=admin,
            password=admin_password,
        ) as conn:
            if conn.execute(
                "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN "
                "('pg_catalog','information_schema')"
            ).fetchone()[0]:
                raise RuntimeError("Restore database is not empty; refusing to restore into it")
        _run(
            [
                str(PG_DUMP),
                "--format=custom",
                "--no-owner",
                f"--file={dump_path}",
                f"--dbname={saved['TEST_DATABASE_URL']}",
            ],
            pg_env,
            "pg_dump",
        )
        _run(
            [
                str(PG_RESTORE),
                "--exit-on-error",
                "--no-owner",
                f"--dbname={_conninfo(names['restore'], admin, admin_password)}",
                str(dump_path),
            ],
            pg_env,
            "pg_restore",
        )
    else:
        logger.info(
            "Existing dump found; checking its restored row counts without rerunning pytest."
        )
    with (
        psycopg.connect(saved["TEST_DATABASE_URL"]) as source,
        psycopg.connect(_conninfo(names["restore"], admin, admin_password)) as restored,
    ):
        source_counts, restored_counts = _count_tables(source), _count_tables(restored)
    if source_counts != restored_counts:
        raise RuntimeError("Restored table row counts differ from the source test DB")
    logger.info("pg_dump/pg_restore row-count comparison passed for %s tables.", len(source_counts))
    logger.info("Test DBs: %s", ", ".join(f"{k}={v}" for k, v in names.items()))
    logger.info("Test-only credentials remain in Git-ignored .env.phase2-test.")

    # Verify the actual app health endpoint against the dedicated integration database.
    health_env = os.environ.copy()
    health_env.update(saved)
    health_env.update(
        POSTGRES_USER=admin,
        POSTGRES_PASSWORD=admin_password,
        ANTHROPIC_API_KEY="",
    )
    old_env = os.environ.copy()
    try:
        os.environ.update(health_env)
        from pizzapulse.config import load_settings
        from pizzapulse.web import create_app

        app = create_app(load_settings())
        response = app.test_client().get("/health")
        if response.status_code != 200 or response.get_json() != {"status": "ok", "database": "ok"}:
            raise RuntimeError(f"Test app health failed: HTTP {response.status_code}")
        logger.info("App /health passed against isolated test PostgreSQL database.")
    finally:
        os.environ.clear()
        os.environ.update(old_env)
    return 0


def main() -> int:
    if not (PSQL.exists() and PG_DUMP.exists() and PG_RESTORE.exists()):
        raise RuntimeError(f"PostgreSQL 16 client tools were not found under {PG_BIN}")
    if (ROOT / ".env.phase2-test").exists():
        return _resume_existing_run()
    env_values = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    admin = env_values.get("POSTGRES_USER", "")
    admin_password = env_values.get("POSTGRES_PASSWORD", "")
    if not admin or not admin_password:
        raise RuntimeError(".env must contain the local PostgreSQL admin username and password")

    tag = secrets.token_hex(3)
    names = {
        "integration": f"ppit_{tag}",
        "scratch": f"ppscratch_{tag}",
        "migration": f"ppmigration_{tag}",
        "restore": f"pprestore_{tag}",
    }
    roles = {
        "app": f"ppapp_{tag}",
        "ro": f"ppro_{tag}",
        "migration_app": f"ppmapp_{tag}",
        "migration_ro": f"ppmro_{tag}",
    }
    passwords = {key: secrets.token_urlsafe(32) for key in roles}
    credential_file = ROOT / ".env.phase2-test"
    fixture_dir = ROOT / f"phase2-fixtures-{tag}"
    dump_path = ROOT / f"phase2-backup-{tag}.dump"
    if credential_file.exists() or fixture_dir.exists() or dump_path.exists():
        raise RuntimeError(
            "A generated Phase 2 artifact name already exists; refusing to overwrite"
        )

    pg_env = os.environ.copy()
    pg_env.update(
        PGHOST="localhost",
        PGPORT="5432",
        PGUSER=admin,
        PGPASSWORD=admin_password,
        PGDATABASE="postgres",
    )
    pg_env["ANTHROPIC_API_KEY"] = ""  # ensure this verification cannot make paid model calls

    with psycopg.connect(
        host="localhost",
        port=5432,
        dbname="postgres",
        user=admin,
        password=admin_password,
        connect_timeout=5,
    ) as conn:
        existing_dbs = {row[0] for row in conn.execute("SELECT datname FROM pg_database")}
        existing_roles = {row[0] for row in conn.execute("SELECT rolname FROM pg_roles")}
        collision_dbs = set(names.values()) & existing_dbs
        collision_roles = set(roles.values()) & existing_roles
        if collision_dbs or collision_roles:
            raise RuntimeError(
                "Preflight name collision; no database or role was changed "
                f"(databases={sorted(collision_dbs)}, roles={sorted(collision_roles)})"
            )
        protected = {env_values.get("POSTGRES_DB", "")}
        if protected.intersection(names.values()):
            raise RuntimeError("A proposed test DB name matches POSTGRES_DB; refusing to proceed")

    credential_values = {
        "PHASE2_TAG": tag,
        "PHASE2_INTEGRATION_DB": names["integration"],
        "PHASE2_SCRATCH_DB": names["scratch"],
        "PHASE2_MIGRATION_DB": names["migration"],
        "PHASE2_RESTORE_DB": names["restore"],
        "PHASE2_TEST_APP_ROLE": roles["app"],
        "PHASE2_TEST_READONLY_ROLE": roles["ro"],
        "PHASE2_MIGRATION_APP_ROLE": roles["migration_app"],
        "PHASE2_MIGRATION_READONLY_ROLE": roles["migration_ro"],
        "TEST_DATABASE_URL": _conninfo(names["integration"], admin, admin_password),
        "TEST_APP_DATABASE_URL": _conninfo(names["integration"], roles["app"], passwords["app"]),
        "TEST_READONLY_DATABASE_URL": _conninfo(names["integration"], roles["ro"], passwords["ro"]),
        "TEST_SCRATCH_DATABASE_URL": _conninfo(names["scratch"], admin, admin_password),
    }
    for key, role in (
        ("PHASE2_TEST_APP_PASSWORD", "app"),
        ("PHASE2_TEST_READONLY_PASSWORD", "ro"),
        ("PHASE2_MIGRATION_APP_PASSWORD", "migration_app"),
        ("PHASE2_MIGRATION_READONLY_PASSWORD", "migration_ro"),
    ):
        credential_values[key] = passwords[role]
    credential_file.write_text(
        "\n".join(f"{key}={value}" for key, value in credential_values.items()) + "\n",
        encoding="utf-8",
    )

    # Create only names proven absent above. Never change any configured production role.
    with psycopg.connect(
        host="localhost",
        port=5432,
        dbname="postgres",
        user=admin,
        password=admin_password,
        autocommit=True,
    ) as conn:
        for db in names.values():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))

    for db in (names["integration"], names["scratch"], names["migration"]):
        _psql(db, ROOT / "db" / "schema.sql", pg_env)
    _roles(
        names["integration"],
        roles["app"],
        roles["ro"],
        passwords["app"],
        passwords["ro"],
        pg_env,
    )
    # Start the migration fixture in a pre-008 table state, then run both upgrades twice.
    with psycopg.connect(
        host="localhost",
        port=5432,
        dbname=names["migration"],
        user=admin,
        password=admin_password,
        autocommit=True,
    ) as conn:
        conn.execute("DROP TABLE app.notifications, app.schedules")
    m008 = ROOT / "db" / "migrations" / "008_schedules_notifications.sql"
    m009 = ROOT / "db" / "migrations" / "009_notification_run_dedup.sql"
    _psql(names["migration"], m008, pg_env)
    _psql(names["migration"], m008, pg_env)
    _psql(names["migration"], m009, pg_env)
    _psql(names["migration"], m009, pg_env)
    # These migration-only role names were absent in preflight and have not been touched before.
    _roles(
        names["migration"],
        roles["migration_app"],
        roles["migration_ro"],
        passwords["migration_app"],
        passwords["migration_ro"],
        pg_env,
    )
    with psycopg.connect(
        host="localhost",
        port=5432,
        dbname=names["migration"],
        user=admin,
        password=admin_password,
    ) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema='app' "
                "AND table_name='notifications' AND column_name='run_at'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM pg_indexes WHERE schemaname='app' "
                "AND indexname='notifications_schedule_run_kind_uidx'"
            ).fetchone()[0]
            == 1
        )
        assert conn.execute(
            "SELECT has_table_privilege(%s,'app.schedules','SELECT,INSERT,DELETE'), "
            "has_column_privilege(%s,'app.schedules','claimed_at','UPDATE'), "
            "has_table_privilege(%s,'app.notifications','SELECT,INSERT,DELETE')",
            (roles["migration_app"],) * 3,
        ).fetchone() == (True, True, True)
        logger.info("Migration 008/009 apply and rerun passed; test-role grants verified.")

    # Generate deterministic synthetic coverage for the database-backed integration suite.
    subprocess.run(
        [
            sys.executable,
            "-m",
            "data.generate",
            "--days",
            "365",
            "--scale",
            "0.15",
            "--out",
            str(fixture_dir),
        ],
        cwd=ROOT,
        env=pg_env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    with psycopg.connect(credential_values["TEST_DATABASE_URL"], autocommit=True) as conn:
        from data.load import load

        loaded = load(conn, fixture_dir)
    logger.info(
        "Loaded synthetic integration data: %s rows across %s tables.",
        sum(loaded.values()),
        len(loaded),
    )

    test_env = os.environ.copy()
    test_env.update(credential_values)
    test_env["ANTHROPIC_API_KEY"] = ""
    test_env["VOYAGE_API_KEY"] = ""
    test_env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + str(ROOT)
    base = ROOT / "test-tmp-phase2-20261216" / f"db-suite-{tag}"
    if base.exists():
        raise RuntimeError("Pytest basetemp collision; refusing to reuse it")
    suite = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-rs",
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(base),
        ],
        cwd=ROOT,
        env=test_env,
        text=True,
        check=False,
    )
    if suite.returncode:
        raise RuntimeError(f"Full pytest suite failed with exit code {suite.returncode}")

    # Dump the loaded integration database and restore into the newly created empty DB.
    _run(
        [
            str(PG_DUMP),
            "--format=custom",
            "--no-owner",
            f"--file={dump_path}",
            f"--dbname={credential_values['TEST_DATABASE_URL']}",
        ],
        pg_env,
        "pg_dump",
    )
    _run(
        [
            str(PG_RESTORE),
            "--exit-on-error",
            "--no-owner",
            f"--dbname={_conninfo(names['restore'], admin, admin_password)}",
            str(dump_path),
        ],
        pg_env,
        "pg_restore",
    )
    with (
        psycopg.connect(credential_values["TEST_DATABASE_URL"]) as source,
        psycopg.connect(_conninfo(names["restore"], admin, admin_password)) as restored,
    ):
        source_counts, restored_counts = _count_tables(source), _count_tables(restored)
    if source_counts != restored_counts:
        raise RuntimeError(
            f"Restored table row counts differ: {source_counts} != {restored_counts}"
        )
    logger.info("pg_dump/pg_restore row-count comparison passed for %s tables.", len(source_counts))
    logger.info("Test databases: %s", ", ".join(f"{key}={value}" for key, value in names.items()))
    logger.info("Test credentials saved in Git-ignored .env.phase2-test; secrets were not printed.")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.error("Phase 2 DB verification stopped safely: %s", exc)
        raise SystemExit(1) from None
