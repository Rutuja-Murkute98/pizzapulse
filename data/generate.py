"""Generate a synthetic, reproducible PizzaPulse dataset as CSV files.

Usage (defaults: 365 days ending today in IST, seed 42, full scale):

    python -m data.generate
    python -m data.generate --end-date 2026-11-15 --now 2026-11-15T15:00 --scale 0.1

The same seed + dates + scale always produce identical files. Output goes to
``data/generated/`` (git-ignored) together with ``manifest.json``. Personal data (names,
phones, emails, addresses) is fictional and is written only to the ``pii_*`` files.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, TextIO

from data import patterns
from data.patterns import IST
from data.reference import (
    FIRST_NAMES,
    LAST_NAMES,
    MENU,
    PINCODES,
    PRICE_INCREASE_FACTOR,
    PRICE_INCREASE_ON,
    PROMOTIONS,
    SPECIAL_DAYS,
    STORES,
    MenuItem,
    Promotion,
    SpecialDay,
    Store,
)

logger = logging.getLogger(__name__)

DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "generated"
CENT = Decimal("0.01")
GST_RATE = Decimal("0.05")
FREE_DELIVERY_ABOVE = Decimal(499)
DELIVERY_FEE = Decimal(39)
PROMISED_MINUTES = 30
END_OF_DAY_SAFETY = timedelta(minutes=90)  # no order may finish after `now`

# CSV file name → (target table, columns in file order). Generated columns are omitted.
TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "stores": (
        "analytics.stores",
        (
            "store_id",
            "store_code",
            "store_name",
            "locality",
            "city",
            "store_format",
            "seating_capacity",
            "opened_on",
            "closed_on",
        ),
    ),
    "menu_items": (
        "analytics.menu_items",
        (
            "menu_item_id",
            "item_code",
            "product_name",
            "category",
            "is_veg",
            "size",
            "list_price",
            "launched_on",
            "discontinued_on",
        ),
    ),
    "promotions": (
        "analytics.promotions",
        (
            "promotion_id",
            "promo_code",
            "promo_name",
            "store_id",
            "discount_type",
            "discount_value",
            "min_order_value",
            "starts_on",
            "ends_on",
        ),
    ),
    "special_days": ("analytics.special_days", ("special_day_id", "day", "name", "day_type")),
    "customers": (
        "analytics.customers",
        ("customer_id", "signup_date", "home_locality", "acquisition_channel", "is_loyalty_member"),
    ),
    "staff": (
        "analytics.staff",
        (
            "staff_id",
            "staff_code",
            "store_id",
            "staff_role",
            "employment_type",
            "hired_on",
            "left_on",
        ),
    ),
    "orders": (
        "analytics.orders",
        (
            "order_id",
            "store_id",
            "customer_id",
            "ordered_at",
            "channel",
            "fulfilment_type",
            "status",
            "cancel_reason",
            "payment_method",
            "promotion_id",
            "items_subtotal",
            "discount_amount",
            "delivery_fee",
            "tax_amount",
            "total_amount",
        ),
    ),
    "order_items": (
        "analytics.order_items",
        ("order_item_id", "order_id", "store_id", "menu_item_id", "quantity", "unit_price"),
    ),
    "deliveries": (
        "analytics.deliveries",
        (
            "order_id",
            "store_id",
            "rider_staff_id",
            "delivery_locality",
            "distance_km",
            "delivery_status",
            "dispatched_at",
            "delivered_at",
            "promised_minutes",
            "customer_rating",
        ),
    ),
    "pii_customer_contacts": (
        "pii.customer_contacts",
        ("customer_id", "full_name", "phone", "email", "address_line", "pincode"),
    ),
    "pii_staff_contacts": ("pii.staff_contacts", ("staff_id", "full_name", "phone")),
}

# Load order respects foreign keys.
LOAD_ORDER: tuple[str, ...] = tuple(TABLES)


# ======================================================================================
# Config and small helpers
# ======================================================================================
@dataclass(frozen=True)
class GeneratorConfig:
    """What to generate. ``end`` is inclusive; nothing is generated after ``now``."""

    start: date
    end: date
    now: datetime
    seed: int = 42
    scale: float = 1.0
    out_dir: Path = DEFAULT_OUT_DIR

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("end must be on or after start")
        if self.now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if self.scale <= 0:
            raise ValueError("scale must be positive")


@dataclass
class GenerationSummary:
    """Row counts per CSV file, plus the config that produced them."""

    config: dict[str, Any]
    rows: dict[str, int] = field(default_factory=dict)


def _weighted(rng: random.Random, weights: dict[str, float]) -> str:
    """Pick one key with probability proportional to its weight."""
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


def _fmt(value: Any) -> Any:
    """Format a Python value for PostgreSQL CSV COPY (None → empty → NULL)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _days(start: date, end: date) -> Iterator[date]:
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def unit_price_on(item: MenuItem, d: date) -> Decimal:
    """Price charged on date d (list prices rose by ~5% on PRICE_INCREASE_ON)."""
    if d >= PRICE_INCREASE_ON:
        return item.list_price
    return (item.list_price / PRICE_INCREASE_FACTOR).quantize(Decimal(1), rounding=ROUND_HALF_UP)


class CsvSink:
    """Opens one CSV writer per table and counts rows."""

    def __init__(self, out_dir: Path, stack: ExitStack) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        self.counts: dict[str, int] = {}
        self._writers: dict[str, Any] = {}
        for name, (_, columns) in TABLES.items():
            handle: TextIO = stack.enter_context(
                (out_dir / f"{name}.csv").open("w", newline="", encoding="utf-8")
            )
            writer = csv.writer(handle)
            writer.writerow(columns)
            self._writers[name] = writer
            self.counts[name] = 0

    def write(self, name: str, row: Sequence[Any]) -> None:
        """Write one row (values in TABLES column order)."""
        self._writers[name].writerow([_fmt(v) for v in row])
        self.counts[name] += 1


# ======================================================================================
# Customers
# ======================================================================================
@dataclass
class CustomerPool:
    """Customers whose home store is one store, sorted by signup date for fast sampling."""

    signup_ordinals: list[int] = field(default_factory=list)
    customer_ids: list[int] = field(default_factory=list)
    cum_weights: list[float] = field(default_factory=list)
    localities: dict[int, str] = field(default_factory=dict)

    def pick(self, rng: random.Random, d: date) -> int | None:
        """Pick a customer who had signed up by date d, favouring frequent customers."""
        n = bisect_right(self.signup_ordinals, d.toordinal())
        if n == 0:
            return None
        u = rng.random() * self.cum_weights[n - 1]
        return self.customer_ids[min(bisect_left(self.cum_weights, u, 0, n), n - 1)]


def _expected_store_orders(store: Store, cfg: GeneratorConfig) -> float:
    days_open = (cfg.end - max(cfg.start, store.opened_on)).days + 1
    return max(days_open, 0) * patterns.BASE_ORDERS_PER_DAY * store.volume_factor * cfg.scale


def _fake_phone(rng: random.Random, used: set[str]) -> str:
    while True:
        phone = f"+91{rng.choice('6789')}{rng.randrange(10**9):09d}"
        if phone not in used:
            used.add(phone)
            return phone


def generate_customers(
    rng: random.Random, cfg: GeneratorConfig, sink: CsvSink, used_phones: set[str]
) -> dict[int, CustomerPool]:
    """Create customers per home store, write them (and their PII), return sampling pools."""
    pools: dict[int, CustomerPool] = {}
    next_id = 1
    channels = {"app": 45.0, "website": 15.0, "phone": 10.0, "walk_in": 15.0, "aggregator": 15.0}
    for store in STORES:
        # ~75% of orders carry a customer; each customer orders ~5.5 times a year.
        n_customers = max(30, round(_expected_store_orders(store, cfg) * 0.75 / 5.5))
        first_signup = max(cfg.start, store.opened_on)
        span = max((cfg.end - first_signup).days, 1)
        rows: list[tuple[date, int, float, str]] = []
        for _ in range(n_customers):
            if rng.random() < 0.4:  # existing customer from before the range
                signup = cfg.start - timedelta(days=rng.randint(1, 3 * 365))
            else:
                signup = first_signup + timedelta(days=rng.randint(0, span))
            weight = min(rng.paretovariate(1.4), 30.0)
            loc_weights = [4.0] + [1.0] * (len(store.nearby_localities) - 1)
            locality = rng.choices(store.nearby_localities, weights=loc_weights)[0]
            rows.append((signup, next_id, weight, locality))

            loyalty = rng.random() < 0.15 + 0.35 * min(weight, 10.0) / 10.0
            sink.write("customers", (next_id, signup, locality, _weighted(rng, channels), loyalty))
            first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
            email = f"{first}.{last}{next_id}@example.com".lower() if rng.random() < 0.6 else None
            address = (
                f"H.No. {rng.randint(1, 12)}-{rng.randint(1, 9)}-{rng.randint(1, 999)}, "
                f"Street {rng.randint(1, 20)}, {locality}"
            )
            sink.write(
                "pii_customer_contacts",
                (
                    next_id,
                    f"{first} {last}",
                    _fake_phone(rng, used_phones),
                    email,
                    address,
                    PINCODES[locality],
                ),
            )
            next_id += 1

        rows.sort()
        pool = CustomerPool()
        total = 0.0
        for signup, customer_id, weight, locality in rows:
            total += weight
            pool.signup_ordinals.append(signup.toordinal())
            pool.customer_ids.append(customer_id)
            pool.cum_weights.append(total)
            pool.localities[customer_id] = locality
        pools[store.store_id] = pool
    return pools


# ======================================================================================
# Staff
# ======================================================================================
@dataclass(frozen=True)
class Rider:
    """A delivery rider's employment window at one store."""

    staff_id: int
    hired_on: date
    left_on: date | None

    def active_on(self, d: date) -> bool:
        """True if employed on date d."""
        return self.hired_on <= d and (self.left_on is None or d <= self.left_on)


_ROLE_CODES = {
    "store_manager": "MGR",
    "assistant_manager": "AMG",
    "pizza_maker": "PZM",
    "cashier": "CSH",
    "delivery_rider": "RDR",
}


def _staff_counts(store: Store) -> dict[str, int]:
    vf = store.volume_factor
    riders = {"dine_in": 8, "delivery_only": 12, "express": 4}[store.store_format]
    return {
        "store_manager": 1,
        "assistant_manager": 1 if store.store_format == "express" else 2,
        "pizza_maker": 4 + round(3 * vf),
        "cashier": 1 if store.store_format == "delivery_only" else 2,
        "delivery_rider": max(3, round(riders * vf)),
    }


def generate_staff(
    rng: random.Random, cfg: GeneratorConfig, sink: CsvSink, used_phones: set[str]
) -> dict[int, list[Rider]]:
    """Create store rosters with some turnover; return riders per store."""
    riders: dict[int, list[Rider]] = {s.store_id: [] for s in STORES}
    next_id = 1
    span = (cfg.end - cfg.start).days
    for store in STORES:
        seq = {role: 0 for role in _ROLE_CODES}

        def add(
            role: str,
            hired: date,
            left: date | None,
            store: Store = store,
            seq: dict[str, int] = seq,
        ) -> None:
            nonlocal next_id
            seq[role] += 1
            code = f"{store.store_code[4:]}-{_ROLE_CODES[role]}-{seq[role]:02d}"
            employment = (
                "part_time" if role == "delivery_rider" and rng.random() < 0.4 else ("full_time")
            )
            sink.write("staff", (next_id, code, store.store_id, role, employment, hired, left))
            first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
            sink.write(
                "pii_staff_contacts", (next_id, f"{first} {last}", _fake_phone(rng, used_phones))
            )
            if role == "delivery_rider":
                riders[store.store_id].append(Rider(next_id, hired, left))
            next_id += 1

        for role, count in _staff_counts(store).items():
            for _ in range(count):
                if store.opened_on >= cfg.start:
                    hired = store.opened_on - timedelta(days=rng.randint(0, 20))
                else:
                    earliest = store.opened_on.toordinal()
                    latest = max(earliest, (cfg.start - timedelta(days=30)).toordinal())
                    hired = date.fromordinal(rng.randint(earliest, latest))
                left = None
                if role in ("delivery_rider", "pizza_maker") and rng.random() < 0.3 and span > 30:
                    left = cfg.start + timedelta(days=rng.randint(15, span))
                    left = max(left, hired)
                add(role, hired, left)
                if left is not None:
                    replacement_hired = left + timedelta(days=rng.randint(3, 10))
                    if replacement_hired <= cfg.end:
                        add(role, replacement_hired, None)
    return riders


# ======================================================================================
# Orders
# ======================================================================================
@dataclass
class DayContext:
    """Everything shared by all orders of one store on one day."""

    store: Store
    day: date
    special: SpecialDay | None
    rain_day: bool
    promotions: list[Promotion]
    riders: list[int]
    pizzas_veg: list[MenuItem]
    pizzas_nonveg: list[MenuItem]
    others: dict[str, list[MenuItem]]


# Popularity of pizza products (by product_name); others default to 1.0.
_POPULARITY = {
    "Margherita": 1.6,
    "Farmhouse Veg": 1.8,
    "Paneer Tikka": 1.5,
    "Chicken Tikka": 1.7,
    "Pepper BBQ Chicken": 1.4,
    "Hyderabadi Chicken 65": 1.6,
}


def _available_menu(d: date) -> tuple[list[MenuItem], list[MenuItem], dict[str, list[MenuItem]]]:
    veg: list[MenuItem] = []
    nonveg: list[MenuItem] = []
    others: dict[str, list[MenuItem]] = {"side": [], "beverage": [], "dessert": [], "combo": []}
    for item in MENU:
        if item.launched_on > d or (item.discontinued_on is not None and d > item.discontinued_on):
            continue
        if item.category == "pizza":
            (veg if item.is_veg else nonveg).append(item)
        else:
            others[item.category].append(item)
    return veg, nonveg, others


def _pick_pizza(rng: random.Random, ctx: DayContext, *, party: bool) -> MenuItem:
    p_veg = {"student": 0.62, "upscale": 0.50}.get(ctx.store.profile, 0.55)
    pool = ctx.pizzas_veg if rng.random() < p_veg else ctx.pizzas_nonveg
    size = rng.choices(
        ("regular", "medium", "large"), weights=(20, 45, 35) if party else (35, 45, 20)
    )[0]
    sized = [i for i in pool if i.size == size]
    return rng.choices(sized, weights=[_POPULARITY.get(i.product_name, 1.0) for i in sized])[0]


def _build_basket(rng: random.Random, ctx: DayContext, hour: int) -> list[tuple[MenuItem, int]]:
    """Return (item, quantity) lines for one order, duplicates merged."""
    party = ctx.special is not None or (
        patterns.is_weekend(ctx.day) and hour in patterns.DINNER_HOURS
    )
    lines: list[MenuItem] = []
    if rng.random() < 0.12:
        lines.append(rng.choice(ctx.others["combo"]))
    else:
        n_pizzas = rng.choices((1, 2, 3, 4), weights=(50, 32, 13, 5) if party else (68, 24, 6, 2))[
            0
        ]
        lines.extend(_pick_pizza(rng, ctx, party=party) for _ in range(n_pizzas))
    if rng.random() < 0.35:
        lines.append(rng.choice(ctx.others["side"]))
        if rng.random() < 0.2:
            lines.append(rng.choice(ctx.others["side"]))
    if rng.random() < 0.30:
        lines.append(rng.choice(ctx.others["beverage"]))
    if rng.random() < 0.15:
        lines.append(rng.choice(ctx.others["dessert"]))

    basket: dict[int, tuple[MenuItem, int]] = {}
    for item in lines:
        qty = 2 if item.category in ("side", "beverage") and rng.random() < 0.15 else 1
        prev = basket.get(item.menu_item_id)
        basket[item.menu_item_id] = (item, qty + (prev[1] if prev else 0))
    return list(basket.values())


def _discount(
    promo: Promotion, lines: list[tuple[MenuItem, Decimal, int]], subtotal: Decimal
) -> Decimal | None:
    """Discount for this basket, or None if the promotion doesn't apply."""
    if subtotal < promo.min_order_value:
        return None
    if promo.discount_type == "percent":
        return _money(subtotal * promo.discount_value / 100)
    if promo.discount_type == "flat":
        return min(promo.discount_value, subtotal)
    pizza_units = [
        price for item, price, qty in lines if item.category == "pizza" for _ in range(qty)
    ]
    if len(pizza_units) < 2:
        return None
    return min(pizza_units)


def _promo_use_probability(promo: Promotion, channel: str, hour: int) -> float:
    if promo.promo_code == "GCBLUNCH":
        return 0.5 if hour in patterns.LUNCH_HOURS else 0.08
    return 0.15 if channel == "walk_in" else 0.30


def _delivery_row(
    rng: random.Random,
    ctx: DayContext,
    order_id: int,
    ordered_at: datetime,
    hour: int,
    customer_locality: str | None,
    cancel_reason: str | None,
) -> tuple[Any, ...]:
    store = ctx.store
    if customer_locality in store.nearby_localities:
        locality = customer_locality
    else:
        weights = [4.0] + [1.0] * (len(store.nearby_localities) - 1)
        locality = rng.choices(store.nearby_localities, weights=weights)[0]
    near = locality == store.locality
    distance = Decimal(str(round(rng.uniform(0.5, 3.0) if near else rng.uniform(2.0, 7.5), 1)))

    if cancel_reason is not None and cancel_reason != "delivery_failed":
        return (
            order_id,
            store.store_id,
            None,
            locality,
            distance,
            "cancelled",
            None,
            None,
            PROMISED_MINUTES,
            None,
        )

    rider = rng.choice(ctx.riders) if ctx.riders else None
    peak = hour in (13, 19, 20, 21)
    prep = max(6.0, rng.gauss(9, 2.5)) + (3 if peak else 0) + (3 if ctx.special else 0)
    travel = float(distance) * 2.4 + max(2.0, rng.gauss(4, 2))
    travel += (4 if peak else 0) + (9 if ctx.rain_day else 0)
    if store.profile == "office" and 18 <= hour <= 20 and not patterns.is_weekend(ctx.day):
        travel += 4  # office-hour traffic
    dispatched = ordered_at + timedelta(minutes=prep)
    if cancel_reason == "delivery_failed":
        return (
            order_id,
            store.store_id,
            rider,
            locality,
            distance,
            "failed",
            dispatched,
            None,
            PROMISED_MINUTES,
            None,
        )

    delivered = dispatched + timedelta(minutes=travel)
    rating = None
    if rng.random() < 0.4:
        late_by = (delivered - ordered_at).total_seconds() / 60 - PROMISED_MINUTES
        score = 5 - (2 if late_by > 10 else 1 if late_by > 0 else 0) - rng.choice((0, 0, 0, 1))
        rating = max(1, min(5, score))
    return (
        order_id,
        store.store_id,
        rider,
        locality,
        distance,
        "delivered",
        dispatched,
        delivered,
        PROMISED_MINUTES,
        rating,
    )


@dataclass
class DraftOrder:
    """An order before ids are assigned (orders are numbered in time order)."""

    ordered_at: datetime
    store_id: int
    order_row: list[Any]
    lines: list[tuple[int, Decimal, int]]  # (menu_item_id, unit_price, quantity)
    delivery: tuple[Any, ...] | None


def make_order(
    rng: random.Random, ctx: DayContext, pools: dict[int, CustomerPool], ordered_at: datetime
) -> DraftOrder:
    """Create one order (with its items and optional delivery) for a store-day."""
    store, d, hour = ctx.store, ctx.day, ordered_at.hour
    fulfilment = _weighted(rng, patterns.fulfilment_weights(store, hour, d, rain_day=ctx.rain_day))
    channel = _weighted(rng, patterns.channel_weights(store, fulfilment))
    payment = _weighted(rng, patterns.payment_weights(channel))

    customer_id: int | None = None
    customer_locality: str | None = None
    p_customer = {"app": 0.95, "website": 0.90, "phone": 0.80, "aggregator": 0.60, "walk_in": 0.35}[
        channel
    ]
    if rng.random() < p_customer:
        home = store.store_id if rng.random() < 0.93 else rng.choice(STORES).store_id
        customer_id = pools[home].pick(rng, d)
        if customer_id is not None:
            customer_locality = pools[home].localities[customer_id]

    basket = _build_basket(rng, ctx, hour)
    priced = [(item, unit_price_on(item, d), qty) for item, qty in basket]
    subtotal = sum((price * qty for _, price, qty in priced), Decimal(0))

    promotion_id, discount = None, Decimal(0)
    for promo in ctx.promotions:
        amount = _discount(promo, priced, subtotal)
        if amount is not None and rng.random() < _promo_use_probability(promo, channel, hour):
            promotion_id, discount = promo.promotion_id, amount
            break

    fee = Decimal(0)
    if (
        fulfilment == "delivery"
        and channel != "aggregator"
        and subtotal - discount < (FREE_DELIVERY_ABOVE)
    ):
        fee = DELIVERY_FEE
    tax = _money((subtotal - discount + fee) * GST_RATE)
    total = subtotal - discount + fee + tax

    cancel_reason = None
    if rng.random() < patterns.cancel_probability(fulfilment, hour, rain_day=ctx.rain_day):
        reasons = {"customer_cancelled": 45.0, "store_cancelled": 20.0}
        if payment != "cash":
            reasons["payment_failed"] = 20.0
        if fulfilment == "delivery":
            reasons["delivery_failed"] = 15.0
        cancel_reason = _weighted(rng, reasons)

    order_row = [
        None,
        store.store_id,
        customer_id,
        ordered_at,
        channel,
        fulfilment,
        "cancelled" if cancel_reason else "completed",
        cancel_reason,
        payment,
        promotion_id,
        subtotal,
        discount,
        fee,
        tax,
        total,
    ]
    delivery = None
    if fulfilment == "delivery":
        delivery = _delivery_row(rng, ctx, 0, ordered_at, hour, customer_locality, cancel_reason)
    lines = [(item.menu_item_id, price, qty) for item, price, qty in priced]
    return DraftOrder(ordered_at, store.store_id, order_row, lines, delivery)


def _random_time(rng: random.Random, d: date, hours: list[int], weights: list[float]) -> datetime:
    hour = rng.choices(hours, weights=weights)[0]
    return datetime.combine(d, time(hour, rng.randrange(60), rng.randrange(60)), IST)


def generate_orders(
    rng: random.Random,
    cfg: GeneratorConfig,
    sink: CsvSink,
    pools: dict[int, CustomerPool],
    riders: dict[int, list[Rider]],
) -> None:
    """Generate orders day by day, numbering them in time order across stores."""
    specials = {s.day: s for s in SPECIAL_DAYS}
    rain_days = {
        d for d in _days(cfg.start, cfg.end) if patterns.is_monsoon(d) and rng.random() < 0.18
    }
    cutoff = cfg.now - END_OF_DAY_SAFETY
    next_order_id, next_item_id = 1, 1

    for d in _days(cfg.start, cfg.end):
        veg, nonveg, others = _available_menu(d)
        drafts: list[DraftOrder] = []
        for store in STORES:
            ctx = DayContext(
                store=store,
                day=d,
                special=specials.get(d),
                rain_day=d in rain_days,
                promotions=patterns.active_promotions(store, d, PROMOTIONS),
                riders=[r.staff_id for r in riders[store.store_id] if r.active_on(d)],
                pizzas_veg=veg,
                pizzas_nonveg=nonveg,
                others=others,
            )
            factor = patterns.daily_demand_factor(
                store,
                d,
                start=cfg.start,
                end=cfg.end,
                special=ctx.special,
                promotions=ctx.promotions,
                rain_day=ctx.rain_day,
            )
            if factor <= 0:
                continue
            lam = patterns.BASE_ORDERS_PER_DAY * factor * cfg.scale * rng.lognormvariate(0, 0.08)
            n_orders = max(0, round(rng.gauss(lam, lam**0.5)))
            hw = patterns.hour_weights(store, d, special=ctx.special, rain_day=ctx.rain_day)
            hours, weights = list(hw), list(hw.values())
            for _ in range(n_orders):
                ordered_at = _random_time(rng, d, hours, weights)
                if ordered_at > cutoff:
                    continue
                drafts.append(make_order(rng, ctx, pools, ordered_at))

        drafts.sort(key=lambda o: (o.ordered_at, o.store_id))
        for draft in drafts:
            draft.order_row[0] = next_order_id
            sink.write("orders", draft.order_row)
            for menu_item_id, price, qty in draft.lines:
                sink.write(
                    "order_items",
                    (next_item_id, next_order_id, draft.store_id, menu_item_id, qty, price),
                )
                next_item_id += 1
            if draft.delivery is not None:
                sink.write("deliveries", (next_order_id, *draft.delivery[1:]))
            next_order_id += 1
        if d.day == 1:
            logger.info("generated up to %s (%d orders so far)", d, next_order_id - 1)


# ======================================================================================
# Entry points
# ======================================================================================
def _write_reference(sink: CsvSink) -> None:
    for s in STORES:
        sink.write(
            "stores",
            (
                s.store_id,
                s.store_code,
                s.store_name,
                s.locality,
                "Hyderabad",
                s.store_format,
                s.seating_capacity,
                s.opened_on,
                None,
            ),
        )
    for m in MENU:
        sink.write(
            "menu_items",
            (
                m.menu_item_id,
                m.item_code,
                m.product_name,
                m.category,
                m.is_veg,
                m.size,
                m.list_price,
                m.launched_on,
                m.discontinued_on,
            ),
        )
    for p in PROMOTIONS:
        sink.write(
            "promotions",
            (
                p.promotion_id,
                p.promo_code,
                p.promo_name,
                p.store_id,
                p.discount_type,
                p.discount_value,
                p.min_order_value,
                p.starts_on,
                p.ends_on,
            ),
        )
    for sd in SPECIAL_DAYS:
        sink.write("special_days", (sd.special_day_id, sd.day, sd.name, sd.day_type))


def generate(cfg: GeneratorConfig) -> GenerationSummary:
    """Generate the whole dataset into ``cfg.out_dir`` and return row counts."""
    rng = random.Random(cfg.seed)
    used_phones: set[str] = set()
    with ExitStack() as stack:
        sink = CsvSink(cfg.out_dir, stack)
        _write_reference(sink)
        pools = generate_customers(rng, cfg, sink, used_phones)
        riders = generate_staff(rng, cfg, sink, used_phones)
        generate_orders(rng, cfg, sink, pools, riders)
        counts = dict(sink.counts)

    config = {k: str(v) for k, v in asdict(cfg).items() if k != "out_dir"}
    summary = GenerationSummary(config=config, rows=counts)
    (cfg.out_dir / "manifest.json").write_text(
        json.dumps(asdict(summary), indent=2), encoding="utf-8"
    )
    return summary


def _parse_args(argv: Sequence[str] | None) -> GeneratorConfig:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    today = datetime.now(IST).date()
    parser.add_argument(
        "--end-date",
        type=date.fromisoformat,
        default=today,
        help="last day to generate (IST), default today",
    )
    parser.add_argument("--days", type=int, default=365, help="number of days (default 365)")
    parser.add_argument(
        "--now",
        type=datetime.fromisoformat,
        default=None,
        help="IST cut-off time, e.g. 2026-11-15T15:00 (default: now if "
        "end-date is today, else end of end-date)",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--scale",
        type=float,
        default=1.0,
        help="volume multiplier, e.g. 0.1 for a quick small dataset",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    if args.now is None:
        # A past end-date gets its full last day (cut-off after the last deliveries).
        now = (
            datetime.now(IST)
            if args.end_date >= today
            else datetime.combine(args.end_date + timedelta(days=1), time(2, 0), IST)
        )
    else:
        now = args.now if args.now.tzinfo else args.now.replace(tzinfo=IST)
    return GeneratorConfig(
        start=args.end_date - timedelta(days=args.days - 1),
        end=args.end_date,
        now=now,
        seed=args.seed,
        scale=args.scale,
        out_dir=args.out,
    )


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entry point."""
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = _parse_args(argv)
    logger.info(
        "generating %s to %s (seed=%d, scale=%s) into %s",
        cfg.start,
        cfg.end,
        cfg.seed,
        cfg.scale,
        cfg.out_dir,
    )
    summary = generate(cfg)
    for name, n in summary.rows.items():
        logger.info("%-24s %10d rows", name, n)


if __name__ == "__main__":
    main()
