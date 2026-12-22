"""Narrow semantic checks on already validated SQL. Ask for repair, never widen scope."""

import re
from collections.abc import Sequence
from datetime import timedelta

from sqlglot import exp, parse_one

from pizzapulse.semantic.dates import DateRange


def campaign(question: str) -> bool:
    return bool(
        re.search(r"\b(?:promo(?:tion)?|offer|coupon|campaign|voucher|discount)\b", question, re.I)
        and re.search(r"\b[A-Za-z]{2,}[-_]?\d+[A-Za-z0-9]*\b", question)
    )


def date_mentions(question: str, mentions: Sequence[str], detected: list[str]) -> list[str]:
    """Rejoin only spans that actually connect two extracted endpoints."""
    if len(mentions) == 1:
        abbreviated = re.escape(mentions[0].strip())
        span = re.search(rf"\b(?:between|from)\s+{abbreviated}\b", question, re.I)
        if span and re.search(r"\s(and|to|until|till|through)\s", mentions[0], re.I):
            return [re.sub(r"\s+through\s+", " to ", span[0], flags=re.I)]
    if len(mentions) == 2:
        first, last = map(lambda s: re.escape(s.strip()), mentions)
        match = re.search(
            rf"\b(?:between|from)\s+{first}\s+(?:and|to|through|until|till)\s+{last}\b",
            question,
            re.I,
        )
        if match:
            return [re.sub(r"\s+through\s+", " to ", match[0], flags=re.I)]
    return list(mentions) or detected


def mismatch(question: str, sql: str, ranges: Sequence[DateRange]) -> str:
    q = question.lower()
    tree = parse_one(sql, read="postgres")
    if not isinstance(tree, exp.Select):
        return ""
    where = tree.args.get("where")
    if where is not None:
        fields = {c.name.lower() for c in where.find_all(exp.Column)}
        if (
            "payment_method" in fields
            and "fulfilment_type" in fields
            and not re.search(
                r"deliver|take.?away|dine.?in|pick.?up|fulfil|in.store|eat.?in|carry.?out", q
            )
        ):
            return "Keep the payment condition but remove the unrequested fulfilment filter."
        if "order_date_ist" in fields and not ranges and campaign(q):
            return "Use the full campaign lifetime without a default date predicate."
        if len(ranges) == 1 and ranges[0].phrase.lower().startswith(("between ", "from ")):
            for lt in where.find_all(exp.LT):
                if isinstance(lt.this, exp.Column) and lt.this.name == "order_date_ist":
                    end = lt.expression
                    if isinstance(end, exp.Cast):
                        end = end.this
                    if isinstance(end, exp.Literal) and end.this == str(
                        ranges[0].end - timedelta(days=1)
                    ):
                        return (
                            f"Use the exclusive upper bound {ranges[0].end} for the inclusive span."
                        )
    if (
        "lunch" in q
        and "dinner" in q
        and not re.search(
            r"column|pivot|ratio|difference|combined|total of|more than|single row", q
        )
        and not tree.args.get("group")
        and len(list(tree.find_all(exp.Case))) >= 2
    ):
        return "Group by meal and return one labelled row per period."
    order = tree.args.get("order")
    group = tree.args.get("group")
    if order and group and len(order.expressions) == 1 and len(group.expressions) == 1:
        key = group.expressions[0]
        if (
            isinstance(key, exp.Column)
            and key.name.endswith(("_code", "_id"))
            and not isinstance(order.expressions[0].this, exp.Literal)
            and order.expressions[0].this != key
            and re.search(r"\b(top|bottom|rank|highest|lowest|most|fewest)\b", q)
        ):
            return f"Break equal metric values by {key.name} ascending."
    return ""
