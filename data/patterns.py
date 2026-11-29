"""Demand patterns that make the synthetic orders look realistic.

All functions are pure (no randomness, no I/O) so they can be unit-tested and tuned:
day-of-week and monthly seasonality, a gentle growth trend, festival/sports spikes,
monsoon and rain effects, promotion lifts, new-store ramp-up, hourly lunch/dinner peaks,
and the fulfilment/channel mix.
"""

from __future__ import annotations

from datetime import date, timedelta, timezone

from data.reference import Promotion, SpecialDay, Store

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no DST

BASE_ORDERS_PER_DAY = 140.0  # for a store with volume_factor 1.0 on an average day

# Monday = 0 … Sunday = 6
DOW_FACTOR: dict[int, float] = {0: 0.85, 1: 0.88, 2: 0.92, 3: 0.97, 4: 1.12, 5: 1.32, 6: 1.28}

MONTH_FACTOR: dict[int, float] = {
    1: 0.95,
    2: 0.96,
    3: 1.00,
    4: 0.95,
    5: 0.94,
    6: 1.00,
    7: 1.05,
    8: 1.05,
    9: 1.00,
    10: 1.04,
    11: 1.02,
    12: 1.10,
}

ANNUAL_GROWTH = 0.06  # +6% from the first to the last day of the range

# Stores open 11:00; last orders before midnight.
BASE_HOUR_WEIGHTS: dict[int, float] = {
    11: 2.0,
    12: 6.0,
    13: 8.0,
    14: 5.0,
    15: 3.0,
    16: 3.0,
    17: 4.0,
    18: 6.0,
    19: 10.0,
    20: 12.0,
    21: 11.0,
    22: 7.0,
    23: 3.0,
}
LUNCH_HOURS = frozenset({12, 13, 14})
DINNER_HOURS = frozenset({19, 20, 21, 22})
EVENING_HOURS = frozenset({19, 20, 21, 22, 23})

RAMP_UP_DAYS = 60  # a new store reaches full volume after this many days


def is_weekend(d: date) -> bool:
    """Return True for Saturday and Sunday."""
    return d.weekday() >= 5


def is_monsoon(d: date) -> bool:
    """Return True during the Hyderabad monsoon (15 June – 30 September)."""
    return (d.month, d.day) >= (6, 15) and d.month <= 9


def growth_factor(d: date, start: date, end: date) -> float:
    """Linear growth trend across the generated range."""
    span = max((end - start).days, 1)
    return 1.0 + ANNUAL_GROWTH * ((d - start).days / span)


def ramp_factor(store: Store, d: date) -> float:
    """Volume multiplier for a store in its first weeks (0 before it opens)."""
    if d < store.opened_on:
        return 0.0
    days_open = (d - store.opened_on).days
    if days_open >= RAMP_UP_DAYS:
        return 1.0
    return 0.4 + 0.6 * days_open / RAMP_UP_DAYS


def active_promotions(store: Store, d: date, promotions: tuple[Promotion, ...]) -> list[Promotion]:
    """Promotions valid at this store on this date (chain-wide or store-specific)."""
    return [
        p
        for p in promotions
        if p.starts_on <= d <= p.ends_on and p.store_id in (None, store.store_id)
    ]


def daily_demand_factor(
    store: Store,
    d: date,
    *,
    start: date,
    end: date,
    special: SpecialDay | None,
    promotions: list[Promotion],
    rain_day: bool,
) -> float:
    """Multiplier on BASE_ORDERS_PER_DAY for one store on one day (before random noise)."""
    factor = store.volume_factor * DOW_FACTOR[d.weekday()] * MONTH_FACTOR[d.month]
    factor *= growth_factor(d, start, end) * ramp_factor(store, d)
    if special is not None:
        factor *= special.demand_factor
    for promo in promotions:
        factor *= promo.demand_lift
    if rain_day:
        factor *= 1.10
    # Office areas are quieter at weekends, residential areas busier.
    if is_weekend(d):
        factor *= {"office": 0.85, "residential": 1.05, "upscale": 1.08}.get(store.profile, 1.0)
    return factor


def hour_weights(
    store: Store, d: date, *, special: SpecialDay | None, rain_day: bool
) -> dict[int, float]:
    """Relative order weights per hour of day (IST) for one store on one day."""
    weekend = is_weekend(d)
    weights: dict[int, float] = {}
    for hour, w in BASE_HOUR_WEIGHTS.items():
        if store.profile == "office":
            if hour in LUNCH_HOURS:
                w *= 0.7 if weekend else 1.6
            elif hour in DINNER_HOURS:
                w *= 0.9
        elif store.profile in ("residential", "upscale") and hour in DINNER_HOURS:
            w *= 1.1
        elif store.profile == "student" and 15 <= hour <= 18:
            w *= 1.4
        if weekend and hour in (15, 16, 17):
            w *= 1.3
        if special is not None and special.evening_heavy and hour in EVENING_HOURS:
            w *= 1.8
        if rain_day and hour in DINNER_HOURS:
            w *= 1.15
        weights[hour] = w
    return weights


def fulfilment_weights(store: Store, hour: int, d: date, *, rain_day: bool) -> dict[str, float]:
    """Relative weights of delivery / takeaway / dine_in for one order."""
    if store.store_format == "delivery_only":
        return {"delivery": 92.0, "takeaway": 8.0}
    if store.store_format == "express":
        weights = {"delivery": 30.0, "takeaway": 70.0}
    else:
        dine_in = 28.0 if is_weekend(d) and hour in DINNER_HOURS else 20.0
        weights = {"delivery": 55.0, "takeaway": 25.0, "dine_in": dine_in}
    if is_monsoon(d):
        weights["delivery"] *= 1.10
    if rain_day:
        weights["delivery"] *= 1.30
        if "dine_in" in weights:
            weights["dine_in"] *= 0.40
        weights["takeaway"] *= 0.70
    return weights


def channel_weights(store: Store, fulfilment: str) -> dict[str, float]:
    """Relative weights of the ordering channel given the fulfilment type."""
    if fulfilment == "delivery":
        return {"app": 50.0, "aggregator": 32.0, "website": 10.0, "phone": 8.0}
    if fulfilment == "dine_in":
        return {"walk_in": 90.0, "app": 10.0}
    # takeaway
    if store.store_format == "delivery_only":
        return {"app": 70.0, "aggregator": 30.0}
    return {"walk_in": 55.0, "app": 30.0, "phone": 10.0, "website": 5.0}


def payment_weights(channel: str) -> dict[str, float]:
    """Relative weights of the payment method given the channel."""
    return {
        "app": {"upi": 60.0, "card": 25.0, "wallet": 15.0},
        "website": {"upi": 50.0, "card": 40.0, "wallet": 10.0},
        "aggregator": {"upi": 55.0, "card": 35.0, "wallet": 10.0},
        "phone": {"cash": 70.0, "upi": 30.0},
        "walk_in": {"cash": 40.0, "upi": 45.0, "card": 15.0},
    }[channel]


def cancel_probability(fulfilment: str, hour: int, *, rain_day: bool) -> float:
    """Chance that an order ends up cancelled."""
    p = 0.025
    if fulfilment == "delivery":
        p += 0.015
    if rain_day:
        p += 0.03
    if hour >= 22:
        p += 0.01
    return p
