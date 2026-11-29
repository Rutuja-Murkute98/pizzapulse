"""Tests for data/patterns.py demand shapes."""

from datetime import date

from data import patterns
from data.reference import PROMOTIONS, SPECIAL_DAYS, STORES

START, END = date(2025, 11, 16), date(2026, 11, 15)
BANJARA = STORES[0]
GACHIBOWLI = STORES[2]
KOKAPET = STORES[9]
NYE = next(s for s in SPECIAL_DAYS if s.name == "New Year's Eve")
SANKRANTI = next(s for s in SPECIAL_DAYS if s.name == "Sankranti")


def _factor(store, d, special=None, rain=False):  # type: ignore[no-untyped-def]
    return patterns.daily_demand_factor(
        store, d, start=START, end=END, special=special, promotions=[], rain_day=rain
    )


def test_weekend_busier_than_weekday_for_residential_store() -> None:
    saturday, tuesday = date(2026, 3, 14), date(2026, 3, 10)
    assert _factor(BANJARA, saturday) > 1.3 * _factor(BANJARA, tuesday)


def test_festival_spike_and_sankranti_dip() -> None:
    d = NYE.day
    assert _factor(BANJARA, d, special=NYE) > 2 * _factor(BANJARA, d)
    assert _factor(BANJARA, SANKRANTI.day, special=SANKRANTI) < _factor(BANJARA, SANKRANTI.day)


def test_new_store_closed_before_opening_and_ramps_up() -> None:
    assert patterns.ramp_factor(KOKAPET, date(2026, 5, 31)) == 0.0
    first_day = patterns.ramp_factor(KOKAPET, KOKAPET.opened_on)
    assert 0 < first_day < 0.5
    assert patterns.ramp_factor(KOKAPET, date(2026, 9, 1)) == 1.0


def test_office_store_has_strong_weekday_lunch_peak() -> None:
    weekday = patterns.hour_weights(GACHIBOWLI, date(2026, 3, 10), special=None, rain_day=False)
    weekend = patterns.hour_weights(GACHIBOWLI, date(2026, 3, 14), special=None, rain_day=False)
    assert weekday[13] > weekend[13]
    assert max(weekday, key=weekday.get) in (13, 20)  # type: ignore[arg-type]


def test_dinner_is_busiest_for_residential_store() -> None:
    w = patterns.hour_weights(BANJARA, date(2026, 3, 10), special=None, rain_day=False)
    assert max(w, key=w.get) in (19, 20, 21)  # type: ignore[arg-type]


def test_rain_shifts_mix_to_delivery() -> None:
    d = date(2026, 7, 20)
    dry = patterns.fulfilment_weights(BANJARA, 20, d, rain_day=False)
    wet = patterns.fulfilment_weights(BANJARA, 20, d, rain_day=True)
    assert wet["delivery"] / sum(wet.values()) > dry["delivery"] / sum(dry.values())


def test_store_formats_restrict_fulfilment() -> None:
    hitech, ameerpet = STORES[3], STORES[7]
    assert "dine_in" not in patterns.fulfilment_weights(hitech, 20, START, rain_day=False)
    assert "dine_in" not in patterns.fulfilment_weights(ameerpet, 20, START, rain_day=False)
    assert "walk_in" not in patterns.channel_weights(hitech, "takeaway")


def test_store_specific_promotions_only_at_their_store() -> None:
    d = date(2026, 6, 10)  # KOKAPET50 is running
    assert any(
        p.promo_code == "KOKAPET50" for p in patterns.active_promotions(KOKAPET, d, PROMOTIONS)
    )
    assert not any(
        p.promo_code == "KOKAPET50" for p in patterns.active_promotions(BANJARA, d, PROMOTIONS)
    )


def test_monsoon_window() -> None:
    assert patterns.is_monsoon(date(2026, 7, 1))
    assert not patterns.is_monsoon(date(2026, 6, 14))
    assert not patterns.is_monsoon(date(2026, 10, 1))
