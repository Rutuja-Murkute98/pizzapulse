# `data/` — synthetic dataset

A reproducible, fictional year of orders for 10 Hyderabad stores. Nothing here is real
business data; festival and sports dates are approximate.

| Module | Purpose |
|---|---|
| `reference.py` | Stores, menu and prices, promotions, special days, fake-name lists |
| `patterns.py` | Pure demand functions (weekday, hour, season, festivals, rain, promos, ramp-up) |
| `generate.py` | Writes CSVs + `manifest.json` into `data/generated/` (git-ignored) |
| `load.py` | Loads the CSVs into Postgres with `COPY`, in one transaction |
| `refresh_rollups.py` | Rebuilds the summary tables (`data.load` does this after every load) |
| `sanity.py` | Integrity rules, realism ranges and distribution reports |

## Run it

Prerequisite: `db/schema.sql` and `db/roles.sql` applied (see `db/README.md`), and `.env` filled in.

```bash
python -m data.generate --end-date 2026-11-15 --now 2026-11-15T16:00
```

```bash
python -m data.load --replace
```

```bash
python -m data.sanity
```

- `--replace` empties the `analytics` and `pii` tables but keeps accounts: each account's
  stores (`app.manager_stores`) and pending sign-up requests (`app.access_requests`) are put
  back by store code. If a store is not in the new data, its rows are dropped and the log says
  which store codes they were.
- `--scale 0.1` gives a ~60k-order dataset in seconds; full scale is ~600k orders.
- The same `--seed` (default 42), `--end-date`, `--days` (default 365), `--now` and `--scale`
  always produce byte-identical files. Without `--now`, a run for today stops at the current
  time, so "today" questions have data.
- Full scale on a laptop: about 90 s to generate (≈150 MB of CSV), about 2 min to load.

## What the data looks like (full scale, seed 42, year ending 2026-11-15)

| Table | Rows |
|---|---|
| stores / menu_items / promotions / special_days | 10 / 46 / 8 / 15 |
| customers (+ `pii.customer_contacts`) | ~71k |
| staff (+ `pii.staff_contacts`) | ~260 |
| orders | ~600k |
| order_items | ~1.36M |
| deliveries | ~360k |

## Patterns built in (so questions have interesting answers)

- **Weekly:** Saturday/Sunday ≈ 1.35× weekdays. Office stores (Gachibowli, Hitech City,
  Madhapur, Kokapet) are quieter at weekends; residential/upscale stores are busier.
- **Daily:** lunch peak 12:00–14:00 (strongest at office stores on weekdays), dinner peak
  19:00–22:00 (busiest hour 20:00), a student afternoon bump at Ameerpet.
- **Seasonal:** December high, May low; a +6% growth trend over the year.
- **Festivals and events:** New Year's Eve ≈ 2×, Valentine's Day, Christmas, Diwali, cricket finals
  (evening-heavy spikes); Sankranti ≈ 0.6× because the city empties. Full list in `analytics.special_days`.
- **Monsoon (15 Jun–30 Sep):** more delivery; about 18% of monsoon days are heavy-rain days with
  more delivery, fewer dine-ins, slower deliveries and more cancellations.
- **Promotions:** chain-wide (New Year, BOGO Pizza Fest, Cricket, Monsoon, Diwali) and
  store-only (Banjara Hills, Gachibowli lunch, Kokapet opening) campaigns lift volume, and ~10% of
  orders use one.
- **New store:** Kokapet opens on 1 June 2026 and ramps up over 60 days.
- **Menu changes:** "Spicy Mexican Veg" discontinued on 31 Mar 2026, "Hyderabadi Chicken 65" launched on
  1 Apr 2026, and list prices up ~5% on 1 Jul 2026 (`order_items.unit_price` is the price actually paid).
- **Customers:** a Pareto-shaped mix of regulars and occasional buyers; ~7% of orders come from
  customers whose home store is another store.
- **Staff:** rosters per store with rider and pizza-maker turnover; riders are only assigned on
  days they were employed.

## Personal data

Names, phone numbers, e-mails (`@example.com`) and street addresses are fake and are written
**only** to `pii_*.csv` → the `pii` schema, which the chatbot's database role cannot read. The
analytics files contain localities (area names) only; `tests/test_data_generate.py` checks this.
