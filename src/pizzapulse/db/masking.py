"""Backstop PII masking for query results (ADR-0006).

The read-only role cannot read the ``pii`` schema, so results should never contain personal
data. This module is the last line of defence before rows reach the LLM: it drops columns whose
names look like personal data and redacts phone numbers and e-mail addresses inside text values.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

REDACTED = "[redacted]"

# Column-name tokens that indicate personal data. Business names such as store_name,
# product_name or promo_name are deliberately NOT matched.
_PII_TOKENS = frozenset({"phone", "mobile", "email", "mail", "pincode", "password", "address"})
_PII_NAMES = frozenset(
    {
        "full_name",
        "first_name",
        "last_name",
        "customer_name",
        "staff_name",
        "rider_name",
        "display_name",
        "manager_name",
        "person_name",
        "contact_name",
        "password_hash",
        "address_line",
        "street",
        "postal_code",
        "zip",
        "zipcode",
    }
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Indian mobile numbers: optional +91/91/0 prefix, 10 digits starting 6-9, optional separators.
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")


@dataclass(frozen=True)
class MaskedResult:
    """Rows that are safe to send to the LLM, plus what was removed."""

    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]
    dropped_columns: tuple[str, ...]
    redacted_cells: int


def is_pii_column(name: str) -> bool:
    """True if a result column name looks like personal data."""
    lowered = name.lower()
    if lowered in _PII_NAMES:
        return True
    return any(token in _PII_TOKENS for token in re.split(r"[^a-z0-9]+|_", lowered) if token)


def redact_text(value: str) -> tuple[str, bool]:
    """Replace e-mail addresses and phone numbers in a string."""
    redacted = _PHONE.sub(REDACTED, _EMAIL.sub(REDACTED, value))
    return redacted, redacted != value


def mask_result(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> MaskedResult:
    """Drop PII-looking columns and redact PII patterns in text cells."""
    keep = [i for i, name in enumerate(columns) if not is_pii_column(name)]
    kept = set(keep)
    dropped = tuple(name for i, name in enumerate(columns) if i not in kept)
    redacted_cells = 0
    masked_rows: list[tuple[Any, ...]] = []
    for row in rows:
        out: list[Any] = []
        for i in keep:
            value = row[i]
            if isinstance(value, str):
                value, changed = redact_text(value)
                redacted_cells += changed
            out.append(value)
        masked_rows.append(tuple(out))
    return MaskedResult(
        columns=tuple(columns[i] for i in keep),
        rows=masked_rows,
        dropped_columns=dropped,
        redacted_cells=redacted_cells,
    )


# Contextual history protection. Avoid treating store names and sales amounts as people.
_HISTORY = (
    re.compile(
        r"(?i:\b(?:my name is|named|(?:customer|employee|rider|manager) name"
        r"|contact person|name\s*[:=]|mr\.?|mrs\.?|ms\.?|dr\.?)\s*[:=]?\s+)"
        r"[^\W\d_][^\W\d_'-]*(?:[-'][^\W\d_]+)*"
        r"(?:\s+[A-Z][^\W\d_'-]*(?:[-'][^\W\d_]+)*){0,3}"
    ),
    re.compile(r"(?i:\b(?:customer|employee|rider|manager)\s+)[A-Z][a-z]+(?: +[A-Z][a-z]+){1,3}\b"),
    re.compile(
        r"(?i)\b(?:(?:home|street|shipping|delivery)\s+)?address\s*(?:is\b|[:=])\s*[^;\n]{1,180}"
    ),
    re.compile(r"(?i)\b(?:flat|apt|house|plot|unit)\s*(?:no\.?\s*)?#?\d[\w/-]*\b[^;\n]{0,100}"),
    re.compile(
        r"(?i)\b\d{1,5}[A-Z]?\s+(?:[a-z]+\s+){1,5}(?:street|road|lane|avenue|blvd|drive|st|rd)\b"
    ),
    re.compile(
        r"(?i)\b(?:customer|employee|staff|account|order|rider|passport|tax|national)[ _-]*"
        r"(?:id|number|no\.?|#)\s*[:=#-]?\s*(?:[a-z]{1,8}-?)?\d{3,}[\w-]*\b"
    ),
    re.compile(r"(?i)\b(?:[a-z]{5}\d{4}[a-z]|\d{4}[ -]?\d{4}[ -]?\d{4}(?:[ -]?\d{4})?)\b"),
)


def history_text(value: str) -> str:
    """Mask likely identifiers before saving and when reading legacy history."""
    for pattern in _HISTORY:
        value = pattern.sub(REDACTED, value)
    return redact_text(value)[0]
