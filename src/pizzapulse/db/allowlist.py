"""What LLM-generated SQL is allowed to touch (ADR-0004).

This is a security boundary, so it lives in code and is reviewed like code. The semantic layer
(Phase 5) describes these same tables for the LLM; a test keeps the two in sync, and an
integration test checks this list against what the read-only role can actually SELECT.
"""

from __future__ import annotations

ALLOWED_SCHEMA = "analytics"

# Tables in the analytics schema. None of them contain PII (that lives in the `pii` schema).
ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "stores",
        "menu_items",
        "promotions",
        "special_days",
        "customers",
        "staff",
        "orders",
        "order_items",
        "deliveries",
        # summary tables (migration 004), store-scoped by RLS like the facts
        "daily_store_sales",
        "hourly_store_orders",
        "daily_item_sales",
    }
)

# PostgreSQL function names (lower case) that generated SQL may call. Anything else is
# rejected — including set_config/current_setting (RLS scope), pg_sleep (DoS),
# pg_read_file/lo_* (filesystem), dblink, query_to_xml (runs arbitrary SQL), nextval/setval.
ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {
        # aggregates
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "string_agg",
        "array_agg",
        "bool_and",
        "bool_or",
        "every",
        "percentile_cont",
        "percentile_disc",
        "mode",
        "stddev",
        "stddev_samp",
        "stddev_pop",
        "variance",
        "var_samp",
        "var_pop",
        "corr",
        "covar_pop",
        "covar_samp",
        "regr_slope",
        "regr_intercept",
        # window functions
        "row_number",
        "rank",
        "dense_rank",
        "ntile",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "nth_value",
        "percent_rank",
        "cume_dist",
        # conditionals and comparison
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "exists",
        "any",
        "all",
        # maths
        "abs",
        "round",
        "ceil",
        "ceiling",
        "floor",
        "trunc",
        "mod",
        "power",
        "pow",
        "sqrt",
        "cbrt",
        "ln",
        "log",
        "log10",
        "exp",
        "sign",
        "div",
        "width_bucket",
        # text
        "lower",
        "upper",
        "initcap",
        "length",
        "char_length",
        "character_length",
        "concat",
        "concat_ws",
        "substring",
        "substr",
        "left",
        "right",
        "trim",
        "ltrim",
        "rtrim",
        "btrim",
        "replace",
        "split_part",
        "position",
        "strpos",
        "lpad",
        "rpad",
        "reverse",
        "starts_with",
        "regexp_replace",
        "translate",
        # formatting and casts
        "cast",
        "try_cast",
        "to_char",
        "to_date",
        "to_timestamp",
        "to_number",
        # dates and times
        "date_trunc",
        "date_part",
        "extract",
        "age",
        "make_date",
        "make_time",
        "make_timestamp",
        "make_timestamptz",
        "make_interval",
        "date_bin",
        "justify_days",
        "justify_hours",
        "justify_interval",
        "isfinite",
        "timezone",
        "now",
        # sets and arrays
        "generate_series",
        "unnest",
        "array_length",
        "cardinality",
        "array_position",
    }
)
