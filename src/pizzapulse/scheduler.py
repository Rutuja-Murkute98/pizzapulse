"""The scheduler worker: ``python -m pizzapulse.scheduler [--once]``.

Every ``SCHEDULER_POLL_SECONDS`` (default 60) it runs the scheduled reports and alerts that
are due and delivers them to the in-app inbox. It uses the same roles as the web app: the app
role for schedules and notifications, the read-only role (with row-level security) for data.
Several copies can run at once: due schedules are claimed with ``FOR UPDATE SKIP LOCKED``.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from collections.abc import Mapping, Sequence

from psycopg_pool import ConnectionPool

from pizzapulse.config import ConfigError, Settings, load_settings
from pizzapulse.db import SafeExecutor, create_readonly_pool
from pizzapulse.learning import create_selector
from pizzapulse.logging_setup import configure_logging
from pizzapulse.monitoring import configure_monitoring
from pizzapulse.reports import PgScheduleStore, ScheduleRunner, ScheduleStore
from pizzapulse.reports.runner import ALERT_MAX_ROWS
from pizzapulse.semantic import load_catalog

logger = logging.getLogger("pizzapulse.scheduler")

DEFAULT_POLL_SECONDS = 60
PRUNE_EVERY_SECONDS = 24 * 3600


def poll_seconds(env: Mapping[str, str] | None = None) -> int:
    """``SCHEDULER_POLL_SECONDS`` (10 to 3600, default 60)."""
    raw = (env if env is not None else os.environ).get("SCHEDULER_POLL_SECONDS", "")
    if not raw.strip():
        return DEFAULT_POLL_SECONDS
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not 10 <= value <= 3600:
        raise ConfigError("SCHEDULER_POLL_SECONDS must be a whole number from 10 to 3600")
    return value


def build(settings: Settings) -> tuple[ScheduleRunner, ScheduleStore, list[ConnectionPool]]:
    """The runner and store on real pools (closed by the caller)."""
    from pizzapulse.web.aliases import CachedAliases, PgAliasStore
    from pizzapulse.web.backend import AgentBackend
    from pizzapulse.web.repository import PgRepository

    app_pool = ConnectionPool(
        conninfo=settings.database.app_conninfo(),
        min_size=1,
        max_size=2,
        timeout=settings.database.pool_timeout_s,
        check=ConnectionPool.check_connection,
        name="pizzapulse-scheduler-app",
        kwargs={"autocommit": True},
    )
    readonly_pool = create_readonly_pool(settings.database)
    catalog = load_catalog()
    aliases = CachedAliases(catalog.stores, PgAliasStore(app_pool))
    agent = AgentBackend(
        settings,
        readonly_pool,
        examples=create_selector(catalog, app_pool, settings.embeddings),
        store_aliases=aliases,
    )
    executor = SafeExecutor(
        readonly_pool,
        max_rows=ALERT_MAX_ROWS,
        statement_timeout_ms=settings.safety.statement_timeout_ms,
    )
    store = PgScheduleStore(app_pool)
    runner = ScheduleRunner(store, PgRepository(app_pool), agent, executor, catalog)
    return runner, store, [app_pool, readonly_pool]


def serve(
    runner: ScheduleRunner,
    store: ScheduleStore,
    *,
    poll: float,
    stop: threading.Event,
    once: bool = False,
) -> int:
    """Run due schedules every ``poll`` seconds until ``stop`` is set (or once)."""
    last_prune = float("-inf")
    while True:
        try:
            ran = runner.run_due()
            if ran:
                logger.info("ran %d schedule(s)", ran)
            if time.monotonic() - last_prune >= PRUNE_EVERY_SECONDS:
                pruned = store.prune()
                last_prune = time.monotonic()
                if pruned:
                    logger.info("deleted %d old notification(s)", pruned)
        except Exception:  # noqa: BLE001 - e.g. the database restarting; try again next poll
            logger.exception("scheduler poll failed")
            if once:
                return 1
        if once or stop.wait(poll):
            return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        prog="python -m pizzapulse.scheduler", description=__doc__.splitlines()[0]
    )
    parser.add_argument("--once", action="store_true", help="run what is due now, then exit")
    args = parser.parse_args(argv)

    # Scheduler runtime uses app/read-only roles; never retain the schema-owner credential.
    for admin_key in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "PGUSER",
        "PGPASSWORD",
        "PGDATABASE",
    ):
        os.environ.pop(admin_key, None)
    settings = load_settings()
    configure_logging(settings.log_level, settings.log_format)
    configure_monitoring()
    poll = poll_seconds()
    runner, store, pools = build(settings)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    logger.info("scheduler started (poll every %ds, LLM mode %s)", poll, settings.llm.mode)
    try:
        return serve(runner, store, poll=poll, stop=stop, once=args.once)
    finally:
        for pool in pools:
            pool.close()
        logger.info("scheduler stopped")


if __name__ == "__main__":
    raise SystemExit(main())
