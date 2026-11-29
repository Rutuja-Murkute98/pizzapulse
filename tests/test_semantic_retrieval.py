"""Tests for pizzapulse.semantic.retrieval (prompt context building)."""

from __future__ import annotations

import pytest

from pizzapulse.semantic.catalog import load_catalog
from pizzapulse.semantic.retrieval import (
    build_prompt_context,
    detect_metrics,
    detect_tables,
    render_examples,
    select_examples,
)

CAT = load_catalog()


def test_static_text_is_identical_for_every_question() -> None:
    a = build_prompt_context("How many pizzas last week?")
    b = build_prompt_context("Which riders were slowest yesterday?")
    assert a.static_text == b.static_text  # byte-stable prefix -> prompt caching works


def test_static_text_covers_every_table_metric_and_rule() -> None:
    text = build_prompt_context("anything").static_text
    for table in CAT.tables:
        assert f"### {table.name}\n" in text
        for column in table.columns:
            assert f"- {column.name} ({column.type})" in text
    for metric in CAT.metrics:
        assert f"### {metric.key}:" in text
    for rule in CAT.rules:
        assert rule in text


def test_static_text_contains_no_volatile_content() -> None:
    text = build_prompt_context("anything").static_text
    assert "2026-11" not in text  # no example dates or "today" in the cached part


@pytest.mark.parametrize(
    ("question", "metrics"),
    [
        ("How many pizzas were sold last week?", ("pizzas_sold",)),
        ("What were sales and the average order value yesterday?", ("revenue", "aov")),
        ("What's the cancellation rate by channel?", ("cancellation_rate",)),
        (
            "Average delivery time and late deliveries",
            ("avg_delivery_minutes", "late_delivery_rate"),
        ),
        ("How many new customers did we get?", ("new_customers",)),
        ("Hello there", ()),
    ],
)
def test_detect_metrics(question: str, metrics: tuple[str, ...]) -> None:
    assert detect_metrics(question, CAT) == metrics


def test_longest_alias_wins() -> None:
    # "average order value" must not also count as plain "orders"
    assert detect_metrics("average order value", CAT) == ("aov",)


def test_detect_tables() -> None:
    tables = detect_tables("Which riders were slowest?", ("avg_delivery_minutes",), CAT)
    assert {"orders", "deliveries", "staff"} <= set(tables)
    assert detect_tables("hello", (), CAT) == ("orders",)


@pytest.mark.parametrize(
    ("question", "expected_first"),
    [
        ("How many pizzas did Jubilee Hills sell last week?", "pizzas_store_last_week"),
        ("Which riders delivered the most last month?", "top_riders_last_month"),
        ("Why were orders cancelled in the last 30 days?", "cancellation_reasons"),
        ("How many orders came from Zomato last week?", "aggregator_orders_last_week"),
        ("What share of pizzas were veg?", "veg_share_this_month"),
        ("What percentage of customers came back more than once?", "repeat_customers_october"),
    ],
)
def test_most_relevant_example_first(question: str, expected_first: str) -> None:
    ctx = build_prompt_context(question)
    assert ctx.examples[0].id == expected_first


def test_selection_is_deterministic_and_respects_k() -> None:
    q = "revenue by store last month"
    first = select_examples(q, CAT, k=3)
    assert first == select_examples(q, CAT, k=3) and len(first) == 3
    assert len(build_prompt_context(q, k=6).examples) == 6


def test_render_examples() -> None:
    text = render_examples(CAT.examples[:2])
    assert text.count("Question: ") == 2 and text.count("SQL: SELECT") == 2
    assert "Context: Dates:" in text
