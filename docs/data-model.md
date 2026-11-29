# PizzaPulse — Data Model

Source of truth: [`db/schema.sql`](../db/schema.sql). Phase 2, approved design decisions in
[ADR-0005](adr/0005-store-scoping-with-rls.md), [ADR-0006](adr/0006-pii-isolation.md),
[ADR-0007](adr/0007-database-roles.md).

## Schemas

| Schema | Contents | Read-only role (LLM SQL) | App role (Flask auth) |
|---|---|---|---|
| `analytics` | Stores, menu, promotions, customers (pseudonymous), staff (by code), orders, items, deliveries | `SELECT`, **RLS by store** | none |
| `pii` | Customer and staff names, phones, emails, addresses | **none** | none |
| `app` | Manager accounts, manager → store access, chat history | none | `SELECT`; `UPDATE last_login_at`; `INSERT chat_turns` |

## Entity-relationship diagram

```mermaid
erDiagram
    STORES ||--o{ ORDERS : "takes"
    STORES ||--o{ STAFF : "employs"
    STORES |o--o{ PROMOTIONS : "runs (NULL = chain-wide)"
    CUSTOMERS |o--o{ ORDERS : "places (NULL = guest)"
    PROMOTIONS |o--o{ ORDERS : "applied to"
    ORDERS ||--|{ ORDER_ITEMS : "contains"
    MENU_ITEMS ||--o{ ORDER_ITEMS : "sold as"
    ORDERS ||--o| DELIVERIES : "delivered by"
    STAFF |o--o{ DELIVERIES : "rider"
    CUSTOMERS ||--o| CUSTOMER_CONTACTS : "pii"
    STAFF ||--o| STAFF_CONTACTS : "pii"
    MANAGERS ||--o{ MANAGER_STORES : "may see"
    STORES ||--o{ MANAGER_STORES : ""
    MANAGERS ||--o{ CHAT_TURNS : "asks"

    STORES {
        int store_id PK
        text store_code UK "HYD-BJH"
        text store_name UK
        text locality
        text store_format "dine_in | delivery_only | express"
        int seating_capacity
        date opened_on
    }
    MENU_ITEMS {
        int menu_item_id PK
        text item_code UK
        text product_name
        text category "pizza | side | beverage | dessert | combo"
        bool is_veg
        text size "pizzas only"
        numeric list_price
    }
    PROMOTIONS {
        int promotion_id PK
        text promo_code UK
        int store_id FK "NULL = chain-wide"
        text discount_type "percent | flat | bogo"
        numeric discount_value
        date starts_on
        date ends_on
    }
    SPECIAL_DAYS {
        int special_day_id PK
        date day
        text name "Diwali, IPL final"
        text day_type
    }
    CUSTOMERS {
        bigint customer_id PK
        date signup_date
        text home_locality "area only"
        text acquisition_channel
        bool is_loyalty_member
    }
    STAFF {
        int staff_id PK
        text staff_code UK "BJH-RDR-07"
        int store_id FK
        text staff_role
        text employment_type
        date hired_on
    }
    ORDERS {
        bigint order_id PK
        int store_id FK
        bigint customer_id FK
        timestamptz ordered_at
        date order_date_ist "generated"
        smallint order_hour_ist "generated"
        text channel
        text fulfilment_type
        text status "completed | cancelled"
        int promotion_id FK
        numeric items_subtotal
        numeric discount_amount
        numeric delivery_fee
        numeric tax_amount
        numeric total_amount
    }
    ORDER_ITEMS {
        bigint order_item_id PK
        bigint order_id FK
        int store_id FK "copied from order"
        int menu_item_id FK
        smallint quantity
        numeric unit_price
        numeric line_total "generated"
    }
    DELIVERIES {
        bigint order_id PK
        int store_id FK
        int rider_staff_id FK
        text delivery_locality "area only"
        numeric distance_km
        text delivery_status
        timestamptz dispatched_at
        timestamptz delivered_at
        smallint promised_minutes
        smallint customer_rating
    }
    CUSTOMER_CONTACTS {
        bigint customer_id PK
        text full_name "PII"
        text phone "PII"
        text email "PII"
        text address_line "PII"
        text pincode "PII"
    }
    STAFF_CONTACTS {
        int staff_id PK
        text full_name "PII"
        text phone "PII"
    }
    MANAGERS {
        int manager_id PK
        text username UK
        text display_name
        text password_hash
        text manager_role "store_manager | area_manager"
    }
    MANAGER_STORES {
        int manager_id PK
        int store_id PK
    }
    CHAT_TURNS {
        bigint turn_id PK
        uuid conversation_id
        int manager_id FK
        text question
        text status
        text generated_sql
        text answer_summary
    }
```

## PII columns (explicit list)

| Column | Where | Why it's safe |
|---|---|---|
| `full_name`, `phone`, `email`, `address_line`, `pincode` | `pii.customer_contacts` | Schema not granted to any app role |
| `full_name`, `phone` | `pii.staff_contacts` | Same |
| `display_name`, `password_hash` | `app.managers` | Only the app role reads it; never in LLM SQL or prompts |

Each PII column is also tagged `'PII'` in a Postgres `COMMENT`. Quasi-identifiers kept in
`analytics` are coarse on purpose: `home_locality` and `delivery_locality` are area names
(e.g. Madhapur), never street addresses; `customer_id` and `staff_code` are meaningless surrogates.

## Row-level security

| Table | Visible to a manager when… |
|---|---|
| `stores`, `orders`, `order_items`, `deliveries`, `staff` | `store_id` is in the manager's stores |
| `promotions` | chain-wide (`store_id IS NULL`) or for one of the manager's stores |
| `customers` | the customer has at least one order at one of the manager's stores |
| `menu_items`, `special_days` | always (chain-wide reference data) |

With no store scope set, every policy matches **no rows**.

## Integrity rules worth knowing (enforced by constraints)

- `total_amount = items_subtotal - discount_amount + delivery_fee + tax_amount`.
- A cancelled order must have a `cancel_reason`, and a completed one must not.
- Only delivery orders can have a `delivery_fee`.
- `order_items` and `deliveries` must have the same `store_id` as their order (composite FK);
  a delivery's rider must work at that store.
- `line_total` (= quantity × unit_price), `order_date_ist` and `order_hour_ist` are generated columns.
- `size` is set for pizzas and only for pizzas; each product appears once per size.

## Checked later (Phase 3 sanity checks, not constraints)
- `items_subtotal` equals the sum of the order's `line_total`s.
- Every `fulfilment_type = 'delivery'` order has a `deliveries` row and no other order does.
- `dine_in` orders happen only at `dine_in` stores.
