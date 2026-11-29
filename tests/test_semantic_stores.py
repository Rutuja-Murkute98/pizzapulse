"""Tests for pizzapulse.semantic.stores (store mention matching and scope checks)."""

from __future__ import annotations

import pytest

from pizzapulse.semantic.catalog import load_catalog
from pizzapulse.semantic.stores import (
    VisibleStore,
    is_all_stores_phrase,
    match_store,
    normalise,
    resolve_stores,
)

CATALOG_STORES = load_catalog().stores
BANJARA = VisibleStore(1, "HYD-BJH", "Banjara Hills")
JUBILEE = VisibleStore(2, "HYD-JBH", "Jubilee Hills")
VISIBLE = [BANJARA, JUBILEE]  # an area manager with two stores


def _resolve(*mentions: str):  # type: ignore[no-untyped-def]
    return resolve_stores(mentions, VISIBLE, CATALOG_STORES)


@pytest.mark.parametrize(
    ("mention", "code"),
    [
        ("Banjara Hills", "HYD-BJH"),
        ("banjara", "HYD-BJH"),
        ("BJH", "HYD-BJH"),
        ("HYD-BJH", "HYD-BJH"),
        ("the Banjara Hills store", "HYD-BJH"),
        ("Domino's Banjara Hills outlet", "HYD-BJH"),
        ("banjra hills", "HYD-BJH"),  # typo
        ("Jublee Hills", "HYD-JBH"),
        ("jubilee", "HYD-JBH"),
        ("hitec city", "HYD-HTC"),
        ("Hi-Tech City", "HYD-HTC"),
        ("gachibowli", "HYD-GCB"),
        ("gachi bowli", "HYD-GCB"),
        ("Kukatpalli", "HYD-KKP"),
        ("KPHB", "HYD-KKP"),
        ("Sec'bad", "HYD-SEC"),
        ("secundrabad", "HYD-SEC"),
        ("madapur", "HYD-MDP"),
        ("dilsukh nagar", "HYD-DSN"),
        ("Ameerpeth", "HYD-AMP"),
        ("kokapet", "HYD-KKT"),
    ],
)
def test_match_store(mention: str, code: str) -> None:
    matches = match_store(mention, CATALOG_STORES)
    assert matches and matches[0].store_code == code


@pytest.mark.parametrize("mention", ["xyz", "amps", "second", "Mumbai", "Pizza", "store"])
def test_no_false_matches(mention: str) -> None:
    assert match_store(mention, CATALOG_STORES) == []


def test_found_within_scope() -> None:
    r = _resolve("banjara", "Jublee hills")
    assert r.ok and r.found == (BANJARA, JUBILEE)


def test_duplicate_mentions_collapse() -> None:
    assert _resolve("Banjara Hills", "BJH", "banjara").found == (BANJARA,)


def test_store_outside_scope_is_flagged_not_found() -> None:
    r = _resolve("Hitech City", "banjara")
    assert not r.ok
    assert r.found == (BANJARA,)
    assert r.out_of_scope == ("Hitech City",)


def test_ambiguous_mention() -> None:
    r = _resolve("hills")
    assert not r.ok and r.found == ()
    assert r.ambiguous == (("hills", ("Banjara Hills", "Jubilee Hills")),)


def test_unknown_mention() -> None:
    r = _resolve("Mumbai Central")
    assert r.unknown == ("Mumbai Central",) and not r.ok


@pytest.mark.parametrize("mention", ["all my stores", "both", "All stores", "my store", "overall"])
def test_all_stores_phrases(mention: str) -> None:
    assert is_all_stores_phrase(mention)
    r = _resolve(mention)
    assert r.ok and r.all_stores and r.found == (BANJARA, JUBILEE)


def test_no_mentions_means_nothing_found() -> None:
    r = _resolve()
    assert r.ok and r.found == () and not r.all_stores


def test_visible_store_unknown_to_catalog_still_matches() -> None:
    new = VisibleStore(11, "HYD-NEW", "Nallagandla")
    r = resolve_stores(["nallagandla"], [*VISIBLE, new], CATALOG_STORES)
    assert r.found == (new,)


def test_normalise() -> None:
    assert normalise("  Sec'bad  & BJH!! ") == "secbad and bjh"
