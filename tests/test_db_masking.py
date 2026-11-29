"""Tests for pizzapulse.db.masking (backstop PII removal)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from pizzapulse.db.masking import REDACTED, is_pii_column, mask_result, redact_text


@pytest.mark.parametrize(
    "name",
    [
        "phone",
        "customer_phone",
        "Email",
        "email_address",
        "full_name",
        "first_name",
        "address",
        "address_line",
        "pincode",
        "password_hash",
        "display_name",
        "rider_name",
        "mobile_no",
    ],
)
def test_pii_columns_detected(name: str) -> None:
    assert is_pii_column(name)


@pytest.mark.parametrize(
    "name",
    [
        "store_name",
        "product_name",
        "promo_name",
        "name",
        "store_id",
        "customer_id",
        "delivery_locality",
        "home_locality",
        "revenue",
        "order_count",
        "staff_code",
    ],
)
def test_business_columns_kept(name: str) -> None:
    assert not is_pii_column(name)


@pytest.mark.parametrize(
    "text",
    ["call +919876543210", "9876543210", "+91 98765 43210", "98765-43210", "a.b@example.com"],
)
def test_text_redaction(text: str) -> None:
    redacted, changed = redact_text(text)
    assert changed and REDACTED in redacted


@pytest.mark.parametrize("text", ["HYD-BJH", "2026-11-15", "Order 123456", "Banjara Hills"])
def test_ordinary_text_untouched(text: str) -> None:
    assert redact_text(text) == (text, False)


def test_mask_result_drops_columns_and_redacts_cells() -> None:
    columns = ("store_name", "phone", "note", "revenue")
    rows = [
        ("Banjara Hills", "+919876543210", "mail x@y.com", Decimal("10.50")),
        ("Kukatpally", "+919123456789", "fine", Decimal("2")),
    ]
    masked = mask_result(columns, rows)
    assert masked.columns == ("store_name", "note", "revenue")
    assert masked.dropped_columns == ("phone",)
    assert masked.rows[0] == ("Banjara Hills", f"mail {REDACTED}", Decimal("10.50"))
    assert masked.rows[1] == ("Kukatpally", "fine", Decimal("2"))
    assert masked.redacted_cells == 1


def test_numbers_are_never_redacted() -> None:
    masked = mask_result(("revenue",), [(9876543210,)])
    assert masked.rows == [(9876543210,)]
