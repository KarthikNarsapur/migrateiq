"""What the stored results of the assessments of other clouds have in common.

The callers are azure_estate.py and gcp_estate.py. docs/azure-assessment-api.md has the fields.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from decimal import ROUND_DOWN, Decimal
from typing import Any, Protocol

from migrateiq.core.estate_move import Comparison, CurrencyTotal, MoveItem, NotAnalysed
from migrateiq.services.aws_account import cost_rows, money

MAX_ITEMS = 5_000
MAX_ITEM_RESOURCES = 20


class MovePlan(Protocol):
    """What the plan of every cloud has."""

    @property
    def items(self) -> tuple[MoveItem, ...]: ...
    @property
    def comparison(self) -> Comparison: ...
    @property
    def aws_on_demand(self) -> Decimal | None: ...
    @property
    def aws_savings_plan(self) -> Decimal | None: ...
    @property
    def without_aws_price(self) -> int: ...
    @property
    def not_priced(self) -> Iterable[str]: ...


def shorten_items(move: dict[str, Any] | None, excess: int) -> None:
    """Drop the cheapest items until the stored result is `excess` bytes smaller. Nothing else is
    ever cut, and `items_count` keeps the full number."""
    items = move["items"] if move else []
    while items and excess > 0:
        excess -= len(json.dumps(items.pop(), separators=(",", ":"))) + 1  # and its comma


def plan_fields(plan: MovePlan, max_items: int) -> dict[str, Any]:
    """The fields of `move` that are the same for every cloud."""
    return {
        "comparison": _comparison(plan.comparison),
        "aws_on_demand": money(plan.aws_on_demand),
        "aws_savings_plan": money(plan.aws_savings_plan),
        "without_aws_price": plan.without_aws_price,
        # Shown beside the saving, because a part of it is for a smaller size.
        "made_smaller": sum("made_smaller" in one.notes for one in plan.items),
        "items": [_item(one) for one in sorted(plan.items, key=_order)[:max_items]],
        "items_count": len(plan.items),
        "not_compared": _not_compared(plan),
        "not_priced": list(plan.not_priced),
    }


def currency_total(one: CurrencyTotal) -> dict[str, Any]:
    share = one.compared_share
    analysed = one.compared + one.not_compared
    if share is not None and analysed > 0:
        # Exact, but too high with a refund. That of the plan is rounded, and right with one.
        share = min(share, one.compared / analysed)
    return {
        "currency": one.currency,
        "total": money(one.total),
        "compared": money(one.compared),
        "not_compared": money(one.not_compared),
        "not_analysed": money(one.not_analysed),
        "compared_share": None
        if share is None
        else str(share.quantize(Decimal("0.01"), rounding=ROUND_DOWN)),
    }


def _comparison(one: Comparison) -> dict[str, Any]:
    return {
        "items": one.items,
        "today_usd": money(one.today_usd),
        "low_confidence_usd": money(one.low_confidence_usd),
        "aws_on_demand": money(one.aws_on_demand),
        "aws_savings_plan": money(one.aws_savings_plan),
        "saving_on_demand": money(one.saving_on_demand),
        "saving_savings_plan": money(one.saving_savings_plan),
        "no_saving": one.no_saving,
    }


def _order(one: MoveItem) -> tuple[Any, ...]:
    """Highest cost first and those without one last. Two databases can share an ID."""
    usd, today = one.today_usd, one.today
    return (
        *(usd is None, -(usd or Decimal(0))),
        *(today is None, -(today or Decimal(0))),
        *(one.id, one.kind, one.resources),
    )


def _item(one: MoveItem) -> dict[str, Any]:
    return {
        "kind": one.kind,
        "id": one.id,
        "region": one.region,
        "resources": list(one.resources[:MAX_ITEM_RESOURCES]),
        "resources_count": len(one.resources),
        "target": one.target,
        "count": one.count,
        "multi_az": one.multi_az,
        "currency": one.currency,
        "today": money(one.today),
        "today_usd": money(one.today_usd),
        "aws_on_demand": money(one.aws_on_demand),
        "aws_savings_plan": money(one.aws_savings_plan),
        "reasons": list(one.reasons),
        "notes": list(one.notes),
        "confidence": one.confidence,
    }


def _not_compared(plan: MovePlan) -> list[dict[str, Any]]:
    found = Counter((one.kind, reason) for one in plan.items for reason in one.reasons)
    return [
        {"kind": kind, "reason": reason, "items": items}
        for (kind, reason), items in sorted(found.items(), key=lambda row: (-row[1], row[0]))
    ]


def not_analysed(rows: Iterable[NotAnalysed]) -> list[dict[str, Any]]:
    """`rows` is sorted by currency, then largest first."""
    by_currency: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for row in rows:
        by_currency[row.currency][row.category] = row.amount
    return [
        {"currency": currency, "category": row["name"], "amount": row["amount"]}
        for currency, categories in by_currency.items()
        for row in cost_rows(categories)
    ]
