"""Tests for data/generate.py on a small dataset: invariants the database will enforce."""

from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from data.generate import END_OF_DAY_SAFETY, TABLES, GeneratorConfig, generate
from data.patterns import IST

NOW = datetime(2026, 6, 20, 15, 0, tzinfo=IST)
# Covers the Kokapet opening (1 June) and its store-only promotion.
CFG_KW = dict(start=date(2026, 5, 25), end=date(2026, 6, 20), now=NOW, seed=7, scale=0.05)


def _rows(directory: Path, name: str) -> list[dict[str, str]]:
    with (directory / f"{name}.csv").open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("gen")
    generate(GeneratorConfig(out_dir=out, **CFG_KW))  # type: ignore[arg-type]
    return out


def test_csv_headers_match_table_columns(dataset: Path) -> None:
    for name, (_, columns) in TABLES.items():
        with (dataset / f"{name}.csv").open(encoding="utf-8") as handle:
            assert tuple(next(csv.reader(handle))) == columns


def test_order_totals_add_up(dataset: Path) -> None:
    orders = _rows(dataset, "orders")
    assert len(orders) > 500
    for o in orders:
        sub, disc, fee, tax, total = (
            Decimal(o[k])
            for k in (
                "items_subtotal",
                "discount_amount",
                "delivery_fee",
                "tax_amount",
                "total_amount",
            )
        )
        assert total == sub - disc + fee + tax
        assert Decimal(0) <= disc <= sub
        assert fee == 0 or o["fulfilment_type"] == "delivery"
        assert (o["status"] == "cancelled") == bool(o["cancel_reason"])
        assert (disc > 0) == bool(o["promotion_id"])


def test_subtotal_equals_sum_of_items(dataset: Path) -> None:
    sums: dict[str, Decimal] = defaultdict(Decimal)
    for i in _rows(dataset, "order_items"):
        sums[i["order_id"]] += Decimal(i["unit_price"]) * int(i["quantity"])
    for o in _rows(dataset, "orders"):
        assert sums[o["order_id"]] == Decimal(o["items_subtotal"])


def test_order_ids_follow_time_and_respect_cutoff(dataset: Path) -> None:
    orders = _rows(dataset, "orders")
    ids = [int(o["order_id"]) for o in orders]
    assert ids == list(range(1, len(ids) + 1))
    times = [datetime.fromisoformat(o["ordered_at"]) for o in orders]
    assert times == sorted(times)
    assert all(t.utcoffset() == IST.utcoffset(None) for t in times)
    assert min(times).date() >= CFG_KW["start"]
    assert max(times) <= NOW - END_OF_DAY_SAFETY


def test_deliveries_match_delivery_orders(dataset: Path) -> None:
    orders = {o["order_id"]: o for o in _rows(dataset, "orders")}
    deliveries = {d["order_id"]: d for d in _rows(dataset, "deliveries")}
    assert set(deliveries) == {k for k, o in orders.items() if o["fulfilment_type"] == "delivery"}
    for oid, d in deliveries.items():
        assert d["store_id"] == orders[oid]["store_id"]
        assert (d["delivery_status"] == "delivered") == bool(d["delivered_at"])
        assert (orders[oid]["status"] == "completed") == (d["delivery_status"] == "delivered")


def test_riders_work_at_the_store_on_the_day(dataset: Path) -> None:
    staff = {s["staff_id"]: s for s in _rows(dataset, "staff")}
    orders = {o["order_id"]: o for o in _rows(dataset, "orders")}
    for d in _rows(dataset, "deliveries"):
        if not d["rider_staff_id"]:
            continue
        rider = staff[d["rider_staff_id"]]
        day = datetime.fromisoformat(orders[d["order_id"]]["ordered_at"]).date()
        assert rider["staff_role"] == "delivery_rider"
        assert rider["store_id"] == d["store_id"]
        assert date.fromisoformat(rider["hired_on"]) <= day
        assert not rider["left_on"] or day <= date.fromisoformat(rider["left_on"])


def test_customers_signed_up_before_ordering(dataset: Path) -> None:
    signup = {
        c["customer_id"]: date.fromisoformat(c["signup_date"]) for c in _rows(dataset, "customers")
    }
    for o in _rows(dataset, "orders"):
        if o["customer_id"]:
            assert signup[o["customer_id"]] <= datetime.fromisoformat(o["ordered_at"]).date()


def test_new_store_has_no_orders_before_opening(dataset: Path) -> None:
    kokapet = [o for o in _rows(dataset, "orders") if o["store_id"] == "10"]
    assert kokapet, "Kokapet should have orders after 1 June"
    assert min(datetime.fromisoformat(o["ordered_at"]).date() for o in kokapet) >= date(2026, 6, 1)


def test_personal_data_only_in_pii_files(dataset: Path) -> None:
    for name in TABLES:
        if name.startswith("pii_"):
            continue
        text = (dataset / f"{name}.csv").read_text(encoding="utf-8")
        assert "+91" not in text and "@" not in text, name
    contacts = _rows(dataset, "pii_customer_contacts")
    assert len({c["phone"] for c in contacts}) == len(contacts)
    assert all(c["email"].endswith("@example.com") for c in contacts if c["email"])


def test_same_seed_is_reproducible_and_seed_matters(tmp_path: Path, dataset: Path) -> None:
    again, other = tmp_path / "again", tmp_path / "other"
    generate(GeneratorConfig(out_dir=again, **CFG_KW))  # type: ignore[arg-type]
    generate(GeneratorConfig(out_dir=other, **{**CFG_KW, "seed": 8}))  # type: ignore[arg-type]
    original = (dataset / "orders.csv").read_bytes()
    assert (again / "orders.csv").read_bytes() == original
    assert (other / "orders.csv").read_bytes() != original


@pytest.mark.parametrize(
    "overrides",
    [{"end": date(2026, 5, 1)}, {"now": datetime(2026, 6, 20, 15, 0)}, {"scale": 0}],
)
def test_config_validation(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        GeneratorConfig(**{**CFG_KW, **overrides})  # type: ignore[arg-type]
