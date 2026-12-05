"""Safe database layer: validate LLM-written SQL, run it read-only and store-scoped, mask PII.

Typical use::

    validated = validate_sql(sql, max_rows=settings.safety.max_rows)
    result = executor.run(validated, StoreScope.of([3]))
    masked = mask_result(result.columns, result.rows)
"""

from pizzapulse.db.cache import CachingExecutor
from pizzapulse.db.executor import (
    DatabaseUnavailableError,
    QueryExecutionError,
    QueryRejectedError,
    QueryResult,
    QueryTimeoutError,
    SafeExecutor,
    StoreScope,
)
from pizzapulse.db.masking import MaskedResult, mask_result
from pizzapulse.db.pool import create_readonly_pool
from pizzapulse.db.validator import SQLValidationError, ValidatedQuery, validate_sql

__all__ = [
    "CachingExecutor",
    "DatabaseUnavailableError",
    "MaskedResult",
    "QueryExecutionError",
    "QueryRejectedError",
    "QueryResult",
    "QueryTimeoutError",
    "SQLValidationError",
    "SafeExecutor",
    "StoreScope",
    "ValidatedQuery",
    "create_readonly_pool",
    "mask_result",
    "validate_sql",
]
