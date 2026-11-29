"""Static reference data for the synthetic dataset.

Everything here is fictional or approximate: store list, menu, prices, promotions and the
festival calendar are plausible for Hyderabad but are not real business data. Festival and
sports dates are approximate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Store:
    """One outlet and the knobs that shape its demand."""

    store_id: int
    store_code: str
    store_name: str
    locality: str
    store_format: str  # dine_in | delivery_only | express
    seating_capacity: int
    opened_on: date
    volume_factor: float  # relative order volume
    profile: str  # office | residential | upscale | student
    nearby_localities: tuple[str, ...]


@dataclass(frozen=True)
class MenuItem:
    """One sellable item (a pizza appears once per size)."""

    menu_item_id: int
    item_code: str
    product_name: str
    category: str  # pizza | side | beverage | dessert | combo
    is_veg: bool
    size: str | None
    list_price: Decimal
    launched_on: date
    discontinued_on: date | None = None


@dataclass(frozen=True)
class Promotion:
    """A discount campaign; store_id None means chain-wide."""

    promotion_id: int
    promo_code: str
    promo_name: str
    store_id: int | None
    discount_type: str  # percent | flat | bogo
    discount_value: Decimal
    min_order_value: Decimal
    starts_on: date
    ends_on: date
    demand_lift: float  # volume multiplier while active


@dataclass(frozen=True)
class SpecialDay:
    """A festival, holiday or event and its effect on demand."""

    special_day_id: int
    day: date
    name: str
    day_type: str  # festival | public_holiday | sports_event | other
    demand_factor: float
    evening_heavy: bool = False  # demand concentrated 19:00-23:00


# --------------------------------------------------------------------------------------
# Stores
# --------------------------------------------------------------------------------------
LONG_AGO = date(2019, 1, 1)

STORES: tuple[Store, ...] = (
    Store(
        1,
        "HYD-BJH",
        "Banjara Hills",
        "Banjara Hills",
        "dine_in",
        48,
        date(2016, 3, 1),
        1.15,
        "upscale",
        ("Banjara Hills", "Khairatabad", "Masab Tank", "Film Nagar"),
    ),
    Store(
        2,
        "HYD-JBH",
        "Jubilee Hills",
        "Jubilee Hills",
        "dine_in",
        40,
        date(2017, 7, 15),
        1.10,
        "upscale",
        ("Jubilee Hills", "Film Nagar", "Yousufguda", "Madhapur"),
    ),
    Store(
        3,
        "HYD-GCB",
        "Gachibowli",
        "Gachibowli",
        "dine_in",
        36,
        date(2018, 1, 10),
        1.25,
        "office",
        ("Gachibowli", "Financial District", "Nanakramguda", "Kondapur"),
    ),
    Store(
        4,
        "HYD-HTC",
        "Hitech City",
        "Hitech City",
        "delivery_only",
        0,
        date(2019, 6, 1),
        1.35,
        "office",
        ("Hitech City", "Madhapur", "Kondapur", "Kothaguda"),
    ),
    Store(
        5,
        "HYD-MDP",
        "Madhapur",
        "Madhapur",
        "dine_in",
        32,
        date(2017, 11, 20),
        1.20,
        "office",
        ("Madhapur", "Ayyappa Society", "Hitech City", "Jubilee Hills"),
    ),
    Store(
        6,
        "HYD-KKP",
        "Kukatpally",
        "Kukatpally",
        "dine_in",
        44,
        date(2015, 9, 5),
        1.00,
        "residential",
        ("Kukatpally", "KPHB Colony", "Moosapet", "Nizampet"),
    ),
    Store(
        7,
        "HYD-SEC",
        "Secunderabad",
        "Secunderabad",
        "dine_in",
        50,
        date(2014, 4, 12),
        0.95,
        "residential",
        ("Secunderabad", "Begumpet", "Marredpally", "Tarnaka"),
    ),
    Store(
        8,
        "HYD-AMP",
        "Ameerpet",
        "Ameerpet",
        "express",
        0,
        date(2018, 8, 1),
        0.85,
        "student",
        ("Ameerpet", "SR Nagar", "Punjagutta", "Erragadda"),
    ),
    Store(
        9,
        "HYD-DSN",
        "Dilsukhnagar",
        "Dilsukhnagar",
        "dine_in",
        38,
        date(2016, 12, 1),
        0.90,
        "residential",
        ("Dilsukhnagar", "Kothapet", "Chaitanyapuri", "LB Nagar"),
    ),
    Store(
        10,
        "HYD-KKT",
        "Kokapet",
        "Kokapet",
        "delivery_only",
        0,
        date(2026, 6, 1),
        0.90,
        "office",
        ("Kokapet", "Narsingi", "Gandipet", "Financial District"),
    ),
)

PINCODES: dict[str, str] = {
    "Banjara Hills": "500034",
    "Khairatabad": "500004",
    "Masab Tank": "500028",
    "Film Nagar": "500096",
    "Jubilee Hills": "500033",
    "Yousufguda": "500045",
    "Madhapur": "500081",
    "Gachibowli": "500032",
    "Financial District": "500032",
    "Nanakramguda": "500032",
    "Kondapur": "500084",
    "Hitech City": "500081",
    "Kothaguda": "500084",
    "Ayyappa Society": "500081",
    "Kukatpally": "500072",
    "KPHB Colony": "500085",
    "Moosapet": "500018",
    "Nizampet": "500090",
    "Secunderabad": "500003",
    "Begumpet": "500016",
    "Marredpally": "500026",
    "Tarnaka": "500017",
    "Ameerpet": "500016",
    "SR Nagar": "500038",
    "Punjagutta": "500082",
    "Erragadda": "500018",
    "Dilsukhnagar": "500060",
    "Kothapet": "500035",
    "Chaitanyapuri": "500060",
    "LB Nagar": "500074",
    "Kokapet": "500075",
    "Narsingi": "500075",
    "Gandipet": "500075",
}

# --------------------------------------------------------------------------------------
# Menu
# --------------------------------------------------------------------------------------
# (name, is_veg, (regular, medium, large) price tier, launched_on, discontinued_on)
_PIZZA_TIERS: dict[str, tuple[int, int, int]] = {
    "basic": (149, 299, 499),
    "classic_veg": (199, 399, 599),
    "premium_veg": (249, 459, 699),
    "classic_nonveg": (249, 479, 719),
    "premium_nonveg": (299, 549, 799),
}

_PIZZAS: tuple[tuple[str, str, bool, str, date, date | None], ...] = (
    ("MARG", "Margherita", True, "basic", LONG_AGO, None),
    ("FARM", "Farmhouse Veg", True, "classic_veg", LONG_AGO, None),
    ("CHCO", "Cheese & Corn", True, "classic_veg", LONG_AGO, None),
    ("PNTK", "Paneer Tikka", True, "premium_veg", LONG_AGO, None),
    ("VSUP", "Veggie Supreme", True, "premium_veg", LONG_AGO, None),
    ("SMXV", "Spicy Mexican Veg", True, "classic_veg", LONG_AGO, date(2026, 3, 31)),
    ("CTKK", "Chicken Tikka", False, "classic_nonveg", LONG_AGO, None),
    ("PBBQ", "Pepper BBQ Chicken", False, "classic_nonveg", LONG_AGO, None),
    ("CSUP", "Chicken Supreme", False, "premium_nonveg", LONG_AGO, None),
    ("CKMA", "Chicken Keema", False, "premium_nonveg", LONG_AGO, None),
    ("CS65", "Hyderabadi Chicken 65", False, "premium_nonveg", date(2026, 4, 1), None),
)

_SIZES: tuple[tuple[str, str], ...] = (("R", "regular"), ("M", "medium"), ("L", "large"))

# (code, name, category, is_veg, price, launched_on)
_OTHERS: tuple[tuple[str, str, str, bool, int, date], ...] = (
    ("SD-GBRD", "Garlic Breadsticks", "side", True, 109, LONG_AGO),
    ("SD-SGBR", "Stuffed Garlic Bread", "side", True, 159, LONG_AGO),
    ("SD-WEDG", "Potato Wedges", "side", True, 119, LONG_AGO),
    ("SD-WING", "Chicken Wings (6 pc)", "side", False, 199, LONG_AGO),
    ("SD-PAST", "Creamy Veg Pasta", "side", True, 169, LONG_AGO),
    ("BV-COLA", "Cola 500 ml", "beverage", True, 65, LONG_AGO),
    ("BV-LIME", "Lemon Iced Tea", "beverage", True, 79, LONG_AGO),
    ("BV-WATR", "Mineral Water 1 L", "beverage", True, 30, LONG_AGO),
    ("DS-LAVA", "Choco Lava Cake", "dessert", True, 109, LONG_AGO),
    ("DS-BROW", "Walnut Brownie", "dessert", True, 129, LONG_AGO),
    ("CB-M2VG", "Meal for 2 (Veg)", "combo", True, 599, LONG_AGO),
    ("CB-M2NV", "Meal for 2 (Non-Veg)", "combo", False, 699, LONG_AGO),
    ("CB-FAMF", "Family Feast", "combo", False, 1199, LONG_AGO),
)

PRICE_INCREASE_ON = date(2026, 7, 1)  # list prices rose ~5% on this date
PRICE_INCREASE_FACTOR = Decimal("1.05")


def build_menu() -> tuple[MenuItem, ...]:
    """Return the full menu with stable ids (pizzas first, then other categories)."""
    items: list[MenuItem] = []
    next_id = 1
    for code, name, is_veg, tier, launched, discontinued in _PIZZAS:
        for (size_code, size), price in zip(_SIZES, _PIZZA_TIERS[tier], strict=True):
            items.append(
                MenuItem(
                    next_id,
                    f"PZ-{code}-{size_code}",
                    name,
                    "pizza",
                    is_veg,
                    size,
                    Decimal(price),
                    launched,
                    discontinued,
                )
            )
            next_id += 1
    for code, name, category, is_veg, price, launched in _OTHERS:
        items.append(
            MenuItem(next_id, code, name, category, is_veg, None, Decimal(price), launched)
        )
        next_id += 1
    return tuple(items)


MENU: tuple[MenuItem, ...] = build_menu()

# --------------------------------------------------------------------------------------
# Promotions
# --------------------------------------------------------------------------------------
PROMOTIONS: tuple[Promotion, ...] = (
    Promotion(
        1,
        "NEWYEAR20",
        "New Year Party 20% Off",
        None,
        "percent",
        Decimal(20),
        Decimal(499),
        date(2025, 12, 24),
        date(2026, 1, 1),
        1.15,
    ),
    Promotion(
        2,
        "PIZZAFEST",
        "Buy 1 Get 1 Pizza Fest",
        None,
        "bogo",
        Decimal(0),
        Decimal(0),
        date(2026, 2, 1),
        date(2026, 2, 15),
        1.25,
    ),
    Promotion(
        3,
        "CRICKET100",
        "Cricket Night Rs 100 Off",
        None,
        "flat",
        Decimal(100),
        Decimal(599),
        date(2026, 3, 28),
        date(2026, 5, 31),
        1.10,
    ),
    Promotion(
        4,
        "MONSOON20",
        "Monsoon Treat 20% Off",
        None,
        "percent",
        Decimal(20),
        Decimal(399),
        date(2026, 7, 1),
        date(2026, 8, 15),
        1.12,
    ),
    Promotion(
        5,
        "DIWALI30",
        "Diwali Dhamaka 30% Off",
        None,
        "percent",
        Decimal(30),
        Decimal(799),
        date(2026, 10, 25),
        date(2026, 11, 10),
        1.15,
    ),
    Promotion(
        6,
        "BJH15",
        "Banjara Hills Weekend 15%",
        1,
        "percent",
        Decimal(15),
        Decimal(0),
        date(2026, 1, 10),
        date(2026, 2, 10),
        1.10,
    ),
    Promotion(
        7,
        "GCBLUNCH",
        "Gachibowli Lunch Rs 75 Off",
        3,
        "flat",
        Decimal(75),
        Decimal(399),
        date(2026, 9, 1),
        date(2026, 10, 31),
        1.08,
    ),
    Promotion(
        8,
        "KOKAPET50",
        "Kokapet Opening 50% Off",
        10,
        "percent",
        Decimal(50),
        Decimal(299),
        date(2026, 6, 1),
        date(2026, 6, 30),
        1.30,
    ),
)

# --------------------------------------------------------------------------------------
# Special days (approximate dates)
# --------------------------------------------------------------------------------------
SPECIAL_DAYS: tuple[SpecialDay, ...] = (
    SpecialDay(1, date(2025, 12, 25), "Christmas", "festival", 1.35),
    SpecialDay(2, date(2025, 12, 31), "New Year's Eve", "festival", 2.10, evening_heavy=True),
    SpecialDay(3, date(2026, 1, 1), "New Year's Day", "public_holiday", 1.30),
    SpecialDay(4, date(2026, 1, 14), "Sankranti (Bhogi)", "festival", 0.75),
    SpecialDay(5, date(2026, 1, 15), "Sankranti", "festival", 0.70),
    SpecialDay(6, date(2026, 1, 26), "Republic Day", "public_holiday", 1.20),
    SpecialDay(7, date(2026, 2, 14), "Valentine's Day", "other", 1.30, evening_heavy=True),
    SpecialDay(8, date(2026, 3, 4), "Holi", "festival", 1.15),
    SpecialDay(
        9, date(2026, 3, 8), "T20 World Cup Final", "sports_event", 1.60, evening_heavy=True
    ),
    SpecialDay(10, date(2026, 3, 20), "Eid al-Fitr", "festival", 1.25),
    SpecialDay(11, date(2026, 5, 31), "IPL Final", "sports_event", 1.50, evening_heavy=True),
    SpecialDay(12, date(2026, 8, 15), "Independence Day", "public_holiday", 1.20),
    SpecialDay(13, date(2026, 9, 14), "Ganesh Chaturthi", "festival", 1.10),
    SpecialDay(14, date(2026, 10, 20), "Dussehra", "festival", 1.25),
    SpecialDay(15, date(2026, 11, 8), "Diwali", "festival", 1.30, evening_heavy=True),
)

# --------------------------------------------------------------------------------------
# Fictional names for pii.* (never exposed to the chatbot)
# --------------------------------------------------------------------------------------
FIRST_NAMES: tuple[str, ...] = (
    "Aarav",
    "Aditya",
    "Akhil",
    "Anil",
    "Arjun",
    "Bhanu",
    "Chaitanya",
    "Deepak",
    "Harsha",
    "Karthik",
    "Kiran",
    "Mahesh",
    "Naveen",
    "Pavan",
    "Rahul",
    "Ravi",
    "Sai",
    "Srinivas",
    "Suresh",
    "Vamsi",
    "Venkat",
    "Vikram",
    "Imran",
    "Faisal",
    "Sameer",
    "Arif",
    "John",
    "Joseph",
    "Aisha",
    "Ananya",
    "Bhavana",
    "Deepika",
    "Divya",
    "Haritha",
    "Keerthi",
    "Lakshmi",
    "Meghana",
    "Nikhila",
    "Pooja",
    "Priya",
    "Ramya",
    "Sana",
    "Sneha",
    "Swathi",
    "Tejaswini",
    "Usha",
    "Zoya",
    "Mary",
    "Grace",
)
LAST_NAMES: tuple[str, ...] = (
    "Reddy",
    "Rao",
    "Naidu",
    "Goud",
    "Sharma",
    "Varma",
    "Chowdary",
    "Kumar",
    "Patel",
    "Gupta",
    "Iyer",
    "Nair",
    "Khan",
    "Hussain",
    "Siddiqui",
    "Ahmed",
    "Fernandes",
    "Thomas",
    "Mehta",
    "Agarwal",
    "Yadav",
    "Prasad",
    "Murthy",
    "Shetty",
    "Pillai",
)
