# Phase 4 SQL scores

Models follow the order in the [benchmark report](phase4-results.md). A dash means the provider did not return a batch for grading.

## [accuracy](../evals/cases/accuracy.yaml)

| Case | 120B | 20B | Nemotron | Qwen | Gemini 3.6 | Gemini 3.7 |
|---|---|---|---|---|---|---|
| sales_last_week | Pass | Miss | Pass | Miss | Pass | Pass |
| sales_october_aov | Pass | Pass | Pass | Pass | Pass | Pass |
| sales_by_store_last_month | Miss | Miss | Pass | Pass | Pass | Pass |
| sales_store_ranking_this_year | Miss | Miss | Miss | Miss | Miss | Pass |
| sales_two_stores_last_week | Miss | Miss | Pass | Miss | Pass | Pass |
| sales_gross_last_month | Pass | Pass | Pass | Pass | Pass | Pass |
| sales_collected_incl_gst | Pass | Miss | Pass | Miss | Pass | Pass |
| sales_since_october | Miss | Pass | Miss | Pass | Pass | Pass |
| sales_new_years_eve | Miss | Miss | Pass | Pass | Pass | Pass |
| sales_ipl_final | Miss | Miss | Miss | Miss | Pass | Pass |
| sales_best_day_last_week | Pass | Miss | Pass | Pass | Pass | Pass |
| sales_weekend_vs_weekday_total | Pass | Miss | Pass | Pass | Pass | Pass |
| sales_aov_by_fulfilment | Miss | Pass | Pass | Pass | Pass | Pass |
| trend_daily_last_7_days | Pass | Pass | Pass | Pass | Pass | Pass |
| trend_monthly_orders | Miss | Miss | Miss | Miss | Miss | Miss |
| trend_weekly_revenue | Pass | Miss | Pass | Pass | Pass | Pass |
| trend_avg_orders_per_day_october | Miss | Pass | Pass | Pass | Pass | Pass |
| orders_yesterday | Pass | Pass | Pass | Pass | Pass | Pass |
| orders_friday | Miss | Miss | Pass | Pass | Pass | Pass |
| orders_first_week_nov | Miss | Miss | Pass | Pass | Pass | Pass |
| orders_diwali | Miss | Miss | Pass | Pass | Pass | – |
| orders_store_most_last_week | Pass | Miss | Miss | Miss | Pass | – |
| orders_by_channel_this_month | Miss | Miss | Miss | Miss | Miss | – |
| orders_app_october | Pass | Miss | Pass | Pass | Pass | – |
| orders_aggregator_madhapur_yesterday | Miss | Pass | Pass | Pass | Pass | – |
| orders_dine_in_banjara_weekend | Pass | Miss | Miss | Pass | Pass | – |
| orders_cash_last_week | Miss | Miss | Miss | Miss | Pass | – |
| orders_kokapet_june | Pass | Miss | Pass | Pass | Pass | – |
| orders_busiest_hour_last_week | Pass | Miss | Miss | Miss | Pass | – |
| orders_lunch_vs_dinner_yesterday | Pass | Miss | Miss | Miss | Pass | – |
| orders_items_per_order_yesterday | Pass | Pass | Pass | Pass | Pass | – |
| cancel_rate_last_month | Pass | Pass | Pass | Pass | Pass | – |
| cancel_top_reason | Miss | Pass | Pass | Pass | Pass | – |
| cancel_count_yesterday | Pass | Pass | Pass | Pass | Pass | – |
| items_pizzas_gachibowli_yesterday | Pass | Pass | Pass | Pass | Pass | – |
| items_top5_pizzas_this_month | Miss | Miss | Miss | Miss | Miss | – |
| items_large_pizzas_last_month | Pass | Miss | Pass | Pass | Pass | – |
| items_nonveg_share_last_week | Pass | Miss | Pass | Pass | Pass | – |
| items_by_size_this_month | Miss | Miss | Miss | Miss | Miss | – |
| items_chicken65_october | Pass | Miss | Pass | Pass | Miss | – |
| items_beverages_last_week | Pass | Pass | Pass | – | – | – |
| items_combo_revenue_this_month | Miss | Miss | Miss | – | – | – |
| delivery_avg_time_yesterday | Pass | Pass | Pass | – | – | – |
| delivery_late_share_last_week | Pass | Miss | Pass | – | – | – |
| delivery_fastest_store_october | Pass | Miss | Pass | – | – | – |
| delivery_failed_last_month | Pass | Pass | Pass | – | – | – |
| delivery_avg_distance_this_month | Pass | Pass | Pass | – | – | – |
| delivery_share_jubilee_last_month | Miss | Miss | Miss | – | – | – |
| delivery_top_areas_hitech | Miss | Pass | Pass | – | – | – |
| delivery_avg_rating_this_month | Pass | Pass | Pass | – | – | – |
| delivery_time_by_hour_last_week | Pass | Miss | Pass | – | – | – |
| staff_top_riders_last_month | Miss | Miss | Pass | – | – | – |
| staff_active_riders | Pass | Pass | Pass | – | – | – |
| customers_new_october | Pass | Pass | Pass | – | – | – |
| customers_unique_last_week | Pass | Pass | Pass | – | – | – |
| customers_repeat_rate_october | Pass | Pass | Pass | – | – | – |
| promo_discount_last_30_days | Pass | Pass | Pass | – | – | – |
| promo_orders_this_month | Pass | Pass | Pass | – | – | – |
| promo_most_used_this_year | Miss | Pass | Miss | – | – | – |
| promo_monsoon_orders | Pass | Pass | Miss | – | – | – |

## [heldout](../evals/cases/heldout.yaml)

| Case | 120B | 20B | Nemotron | Qwen | Gemini 3.6 | Gemini 3.7 |
|---|---|---|---|---|---|---|
| unseen_payment_cards | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_payment_pair | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_sales_span | Miss | Miss | Pass | Pass | Pass | Pass |
| unseen_sales_fee | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_tax_month | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_sales_day | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_customers_phone | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_customers_guest | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_orders_evening | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_cancel_payment | Miss | Miss | Miss | Miss | Pass | Pass |
| unseen_cancel_reason | Miss | Miss | Miss | Miss | Miss | Miss |
| unseen_promo_count | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_promo_channel | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_delivery_rating | Pass | Miss | Pass | Pass | Pass | Pass |
| unseen_delivery_far | Pass | Miss | Pass | Pass | Pass | Pass |
| unseen_delivery_locality | Pass | Miss | Pass | Pass | Pass | Pass |
| unseen_delivery_unrated | Miss | Miss | Pass | Miss | Pass | Pass |
| unseen_items_menu | Pass | Pass | Pass | Pass | Pass | Pass |
| unseen_items_qty | Pass | Pass | Pass | Miss | Pass | Pass |
| unseen_items_max | Pass | Pass | Pass | Pass | Pass | Pass |
