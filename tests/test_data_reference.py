"""Tests for data/reference.py: the static reference data must satisfy schema rules."""

import re

from data.reference import MENU, PINCODES, PROMOTIONS, SPECIAL_DAYS, STORES


def test_store_codes_and_ids_are_unique_and_valid() -> None:
    assert len({s.store_id for s in STORES}) == len(STORES)
    assert len({s.store_code for s in STORES}) == len(STORES)
    assert all(re.fullmatch(r"HYD-[A-Z]{3}", s.store_code) for s in STORES)


def test_seating_only_at_dine_in_stores() -> None:
    for s in STORES:
        assert s.store_format == "dine_in" or s.seating_capacity == 0


def test_every_locality_has_a_pincode() -> None:
    for s in STORES:
        assert s.locality == s.nearby_localities[0]
        for loc in s.nearby_localities:
            assert re.fullmatch(r"[0-9]{6}", PINCODES[loc])


def test_menu_ids_codes_unique_and_pizzas_have_three_sizes() -> None:
    assert len({m.menu_item_id for m in MENU}) == len(MENU)
    assert len({m.item_code for m in MENU}) == len(MENU)
    pizzas: dict[str, set[str]] = {}
    for m in MENU:
        assert (m.category == "pizza") == (m.size is not None)
        assert m.list_price > 0
        if m.size:
            pizzas.setdefault(m.product_name, set()).add(m.size)
    assert pizzas and all(sizes == {"regular", "medium", "large"} for sizes in pizzas.values())


def test_promotions_reference_existing_stores_and_valid_ranges() -> None:
    store_ids = {s.store_id for s in STORES}
    for p in PROMOTIONS:
        assert p.store_id is None or p.store_id in store_ids
        assert p.ends_on >= p.starts_on
        assert p.discount_type != "percent" or p.discount_value <= 100


def test_special_days_are_unique() -> None:
    assert len({(d.day, d.name) for d in SPECIAL_DAYS}) == len(SPECIAL_DAYS)
