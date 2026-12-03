"""Load the generated CSV files into PostgreSQL with COPY.

Runs as the admin/owner role (``POSTGRES_*`` env vars, read from ``.env`` if present), after
``db/schema.sql`` and ``db/roles.sql``. Everything happens in one transaction: either the
whole dataset loads or nothing does.

    python -m data.load                 # refuses if data already exists
    python -m data.load --replace       # truncates analytics + pii tables first

Accounts live in the ``app`` schema and are never touched. Emptying ``analytics.stores``
cascades to the account tables that point at stores (``app.manager_stores`` and
``app.access_requests``), so ``--replace`` saves those rows by ``store_code`` first and puts
them back once the new stores are loaded. Rows for a store that is not in the new data can't
be kept; they are reported in the log.
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import make_conninfo

from data.generate import DEFAULT_OUT_DIR, LOAD_ORDER, TABLES

logger = logging.getLogger(__name__)

# Tables whose identity sequence must be moved past the explicitly loaded ids.
IDENTITY_COLUMNS: dict[str, str] = {
    "analytics.stores": "store_id",
    "analytics.menu_items": "menu_item_id",
    "analytics.promotions": "promotion_id",
    "analytics.special_days": "special_day_id",
    "analytics.customers": "customer_id",
    "analytics.staff": "staff_id",
    "analytics.orders": "order_id",
    "analytics.order_items": "order_item_id",
}

_COPY_CHUNK = 1 << 20


class LoadError(RuntimeError):
    """Raised when the dataset can't be loaded safely."""


def admin_conninfo_from_env() -> str:
    """Build a libpq connection string for the admin role from POSTGRES_* env vars."""
    missing = [v for v in ("POSTGRES_DB", "POSTGRES_USER") if not os.getenv(v)]
    if missing:
        raise LoadError(f"missing environment variables: {', '.join(missing)}")
    return make_conninfo(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.getenv("POSTGRES_PASSWORD") or None,
    )


def _qualified(table: str) -> sql.Identifier:
    schema, name = table.split(".")
    return sql.Identifier(schema, name)


def _check_header(path: Path, expected: tuple[str, ...]) -> None:
    with path.open(newline="", encoding="utf-8") as handle:
        header = tuple(next(csv.reader(handle)))
    if header != expected:
        raise LoadError(f"{path.name}: header {header} does not match expected {expected}")


# Account tables with a store_id that TRUNCATE ... CASCADE on analytics.stores would empty,
# and the extra columns to carry over besides manager_id.
STORE_LINK_TABLES: dict[str, tuple[str, ...]] = {
    "app.manager_stores": (),
    "app.access_requests": ("requested_at",),
}


def _save_store_links(cur: psycopg.Cursor) -> None:
    """Copy account-to-store rows, keyed by store_code, into temp tables dropped at commit."""
    for table, extra in STORE_LINK_TABLES.items():
        keep = sql.Identifier("keep_" + table.split(".")[1])
        cols = sql.SQL("").join(sql.SQL(", l.{}").format(sql.Identifier(c)) for c in extra)
        cur.execute(sql.SQL("DROP TABLE IF EXISTS pg_temp.{}").format(keep))
        cur.execute(
            sql.SQL(
                "CREATE TEMP TABLE {keep} ON COMMIT DROP AS "
                "SELECT l.manager_id, s.store_code{cols} "
                "FROM {tbl} l JOIN analytics.stores s USING (store_id)"
            ).format(keep=keep, cols=cols, tbl=_qualified(table))
        )


def _restore_store_links(cur: psycopg.Cursor) -> dict[str, tuple[int, int]]:
    """Put saved rows back against the new stores. Returns {table: (restored, dropped)}."""
    result: dict[str, tuple[int, int]] = {}
    for table, extra in STORE_LINK_TABLES.items():
        keep = sql.Identifier("keep_" + table.split(".")[1])
        names = sql.SQL("").join(sql.SQL(", {}").format(sql.Identifier(c)) for c in extra)
        picked = sql.SQL("").join(sql.SQL(", k.{}").format(sql.Identifier(c)) for c in extra)
        cur.execute(
            sql.SQL(
                "INSERT INTO {tbl} (manager_id, store_id{names}) "
                "SELECT k.manager_id, s.store_id{picked} "
                "FROM {keep} k JOIN analytics.stores s USING (store_code) "
                "ON CONFLICT DO NOTHING"
            ).format(tbl=_qualified(table), names=names, picked=picked, keep=keep)
        )
        restored = cur.rowcount
        cur.execute(
            sql.SQL(
                "SELECT k.store_code, count(*) FROM {keep} k "
                "LEFT JOIN analytics.stores s USING (store_code) WHERE s.store_id IS NULL "
                "GROUP BY k.store_code ORDER BY k.store_code"
            ).format(keep=keep)
        )
        missing = cur.fetchall()
        dropped = sum(n for _, n in missing)
        if missing:
            logger.warning(
                "%s: %d row(s) dropped; these stores are not in the new data: %s",
                table,
                dropped,
                ", ".join(code for code, _ in missing),
            )
        logger.info("kept %-30s %10d rows", table, restored)
        result[table] = (restored, dropped)
    return result


def _truncate(cur: psycopg.Cursor) -> None:
    tables = sql.SQL(", ").join(_qualified(TABLES[name][0]) for name in LOAD_ORDER)
    cur.execute(sql.SQL("TRUNCATE {} CASCADE").format(tables))


def load(conn: psycopg.Connection, csv_dir: Path, *, replace: bool = False) -> dict[str, int]:
    """Load every CSV in ``csv_dir`` into its table. Returns rows loaded per table."""
    paths = {name: csv_dir / f"{name}.csv" for name in LOAD_ORDER}
    absent = [p.name for p in paths.values() if not p.exists()]
    if absent:
        raise LoadError(f"missing CSV files in {csv_dir}: {', '.join(absent)}")
    for name, path in paths.items():
        _check_header(path, TABLES[name][1])

    loaded: dict[str, int] = {}
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM analytics.stores")
        row = cur.fetchone()
        if row and row[0]:
            if not replace:
                raise LoadError("analytics.stores is not empty; use --replace to reload")
            _save_store_links(cur)
            _truncate(cur)
            reloading = True
        else:
            reloading = False

        for name in LOAD_ORDER:
            table, columns = TABLES[name]
            copy_stmt = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, HEADER true)").format(
                _qualified(table), sql.SQL(", ").join(map(sql.Identifier, columns))
            )
            with paths[name].open("rb") as handle, cur.copy(copy_stmt) as copy:
                while chunk := handle.read(_COPY_CHUNK):
                    copy.write(chunk)
            loaded[table] = cur.rowcount
            logger.info("loaded %-28s %10d rows", table, cur.rowcount)

        if reloading:
            for table, (restored, _dropped) in _restore_store_links(cur).items():
                loaded[table] = restored

        for table, column in IDENTITY_COLUMNS.items():
            cur.execute(
                sql.SQL(
                    "SELECT setval(pg_get_serial_sequence(%s, %s), "
                    "coalesce(max({col}), 1), max({col}) IS NOT NULL) FROM {tbl}"
                ).format(col=sql.Identifier(column), tbl=_qualified(table)),
                (table, column),
            )

        # Summary tables are derived from the facts: rebuild them in the same transaction.
        cur.execute("SELECT analytics.refresh_rollups(NULL, NULL)")
        row = cur.fetchone()
        logger.info("refreshed summary tables: %s store-days", row[0] if row else 0)

    conn.execute("ANALYZE")
    return loaded


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns a process exit code."""
    load_dotenv()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Load generated CSVs into PostgreSQL.")
    parser.add_argument("--dir", type=Path, default=DEFAULT_OUT_DIR, help="CSV directory")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="truncate analytics + pii tables before loading (account store links are kept)",
    )
    args = parser.parse_args(argv)
    try:
        with psycopg.connect(admin_conninfo_from_env()) as conn:
            load(conn, args.dir, replace=args.replace)
    except (LoadError, psycopg.Error) as exc:
        logger.error("load failed: %s", exc)
        return 1
    logger.info("load complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
