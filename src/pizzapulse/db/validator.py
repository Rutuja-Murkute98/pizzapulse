"""Validate LLM-generated SQL with sqlglot before it can reach the database (ADR-0004).

Rules (all enforced on the parsed syntax tree, never with string matching):

* exactly one statement, and it must be a query: SELECT, WITH … SELECT, or UNION/INTERSECT/EXCEPT;
* no data-modifying or session-changing node anywhere (INSERT/UPDATE/DELETE/MERGE in CTEs,
  SELECT INTO, FOR UPDATE/SHARE, COPY, SET, commands sqlglot can't parse);
* every table is on the allowlist and in the ``analytics`` schema (no ``pii``, ``app``,
  ``pg_catalog``, ``information_schema``); CTE names are allowed;
* every function call is on the allowlist (checked by the name PostgreSQL will execute);
* no bind parameters, no FETCH (use LIMIT);
* the outermost query gets ``LIMIT max_rows`` if it has none, and a larger LIMIT is lowered.

The executor runs the SQL **regenerated from the validated tree** (``ValidatedQuery.sql``),
not the original text, so what runs is exactly what was checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from pizzapulse.db.allowlist import ALLOWED_FUNCTIONS, ALLOWED_SCHEMA, ALLOWED_TABLES

DIALECT = "postgres"
MAX_NODES = 5000

# Node types that must never appear anywhere in a generated query.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    t
    for t in (
        getattr(exp, name, None)
        for name in (
            "Insert",
            "Update",
            "Delete",
            "Merge",
            "Create",
            "Drop",
            "Alter",
            "TruncateTable",
            "Command",
            "Copy",
            "Set",
            "SetItem",
            "Into",
            "Lock",
            "Transaction",
            "Commit",
            "Rollback",
            "Grant",
            "Revoke",
            "Use",
            "Pragma",
            "Describe",
            "LoadData",
            "Refresh",
            "Analyze",
            "Cache",
            "Uncache",
        )
    )
    if isinstance(t, type)
)
_PARAMETER_NODES: tuple[type[exp.Expression], ...] = (exp.Placeholder, exp.Parameter)
_QUERY_ROOTS: tuple[type[exp.Expression], ...] = (exp.Select, exp.SetOperation)
_CALL_NAME = re.compile(r'^"?([A-Za-z_][A-Za-z0-9_$]*)"?\s*\(')

_SEAL = object()  # only this module (and tests that say so) may build a ValidatedQuery


class SQLValidationError(ValueError):
    """The SQL was rejected. ``reason`` is short, safe to log and to show the LLM for repair."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class ValidatedQuery:
    """SQL that passed validation. Construct only through ``validate_sql``."""

    sql: str
    original_sql: str
    tables: frozenset[str]
    limit: int
    limit_applied: bool
    _seal: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _SEAL:
            raise TypeError("ValidatedQuery can only be created by validate_sql()")


def _parse_single(sql: str) -> exp.Expression:
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as exc:
        raise SQLValidationError("parse_error", f"could not parse SQL: {str(exc)[:200]}") from exc
    if len(statements) != 1:
        raise SQLValidationError(
            "multiple_statements", f"expected exactly one statement, got {len(statements)}"
        )
    root = statements[0]
    while isinstance(root, exp.Subquery):  # "(SELECT …)" at top level
        root = root.this
    if not isinstance(root, _QUERY_ROOTS):
        raise SQLValidationError("not_a_query", f"only SELECT queries are allowed, got {root.key}")
    return root


def _cte_names(root: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE) if cte.alias_or_name}


def _check_nodes(root: exp.Expression) -> None:
    for count, node in enumerate(root.walk(), start=1):
        if count > MAX_NODES:
            raise SQLValidationError("too_complex", "query is too large")
        if isinstance(node, _FORBIDDEN_NODES):
            raise SQLValidationError(
                "forbidden_statement", f"{node.key.upper()} is not allowed in a read-only query"
            )
        if isinstance(node, _PARAMETER_NODES):
            raise SQLValidationError("parameters", "bind parameters are not allowed; use literals")
        if isinstance(node, exp.Fetch):
            raise SQLValidationError("fetch", "use LIMIT instead of FETCH")


def _identifier_name(node: exp.Expression | None) -> str:
    """Name as PostgreSQL resolves it: unquoted identifiers fold to lower case."""
    if not isinstance(node, exp.Identifier):
        return ""
    return node.name if node.quoted else node.name.lower()


def _check_tables(root: exp.Expression) -> frozenset[str]:
    ctes = _cte_names(root)
    # A CTE name only shadows a table inside its scope; elsewhere (or inside its own body) the
    # same name resolves to a real relation. Every unqualified relation outside `analytics` is in
    # pg_catalog and named pg_*, so forbidding pg_* names closes that loophole.
    if any(name.startswith("pg_") for name in ctes):
        raise SQLValidationError("forbidden_table", "CTE names may not start with 'pg_'")
    used: set[str] = set()
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # table function such as generate_series(); checked as a function
        name = _identifier_name(table.this)
        schema = _identifier_name(table.args.get("db"))
        if table.args.get("catalog") is not None:
            raise SQLValidationError("forbidden_table", f"cross-database reference: {table.sql()}")
        if name.lower().startswith("pg_"):
            raise SQLValidationError("forbidden_table", f"system relation '{name}' is not allowed")
        if not schema and name in ctes:
            continue
        if schema and schema != ALLOWED_SCHEMA:
            raise SQLValidationError("forbidden_table", f"schema '{schema}' is not allowed")
        if name not in ALLOWED_TABLES:
            raise SQLValidationError("forbidden_table", f"table '{name}' is not allowed")
        used.add(name)
    for column in root.find_all(exp.Column):
        schema = _identifier_name(column.args.get("db"))
        if schema and schema != ALLOWED_SCHEMA:
            raise SQLValidationError("forbidden_table", f"schema '{schema}' is not allowed")
    return frozenset(used)


def _function_name(func: exp.Func) -> str | None:
    """PostgreSQL name of a function call, or None if the node renders as an operator/keyword."""
    if isinstance(func, exp.Anonymous):
        return str(func.name).lower()
    match = _CALL_NAME.match(func.sql(dialect=DIALECT))
    return match.group(1).lower() if match else None


def _check_functions(root: exp.Expression) -> None:
    for node in root.find_all(exp.Dot):
        if isinstance(node.expression, exp.Func):
            raise SQLValidationError(
                "forbidden_function", "schema-qualified function calls are not allowed"
            )
    for func in root.find_all(exp.Func):
        name = _function_name(func)
        if name is not None and name not in ALLOWED_FUNCTIONS:
            raise SQLValidationError("forbidden_function", f"function '{name}' is not allowed")


def _apply_limit(root: exp.Expression, max_rows: int) -> tuple[int, bool]:
    limit_node = root.args.get("limit")
    current: int | None = None
    if isinstance(limit_node, exp.Limit):
        value = limit_node.expression
        if isinstance(value, exp.Literal) and not value.is_string and value.this.isdigit():
            current = int(value.this)
    if current is not None and current <= max_rows:
        return current, False
    root.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
    return max_rows, True


def validate_sql(sql: str, *, max_rows: int, max_length: int = 10000) -> ValidatedQuery:
    """Validate one generated query. Returns the safe, LIMITed SQL or raises SQLValidationError."""
    if max_rows < 1:
        raise ValueError("max_rows must be positive")
    text = (sql or "").strip()
    if not text:
        raise SQLValidationError("empty", "no SQL was provided")
    if len(text) > max_length:
        raise SQLValidationError("too_long", f"SQL is longer than {max_length} characters")
    if "\x00" in text:
        raise SQLValidationError("bad_characters", "SQL contains a NUL byte")

    root = _parse_single(text)
    _check_nodes(root)
    tables = _check_tables(root)
    _check_functions(root)
    limit, applied = _apply_limit(root, max_rows)
    return ValidatedQuery(
        sql=root.sql(dialect=DIALECT, comments=False),
        original_sql=text,
        tables=tables,
        limit=limit,
        limit_applied=applied,
        _seal=_SEAL,
    )
