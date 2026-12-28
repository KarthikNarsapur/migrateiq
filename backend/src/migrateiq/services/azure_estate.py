"""The stored result of an Azure to AWS assessment. docs/azure-assessment-api.md is the contract.

The calculation is in core/azure_move.py. Without usable AWS prices, or after an error in it, `move`
is None and a code says why: today's cost comes from the customer's own bill and is still right.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from decimal import ROUND_DOWN, Decimal
from typing import Any

from migrateiq.core.azure_inventory import AzureInventory, summarise
from migrateiq.core.azure_move import (
    AzureMoveItem,
    AzureMovePlan,
    Comparison,
    CurrencyTotal,
    NotAnalysed,
    plan_azure_move,
    without_cost,
)
from migrateiq.core.azure_prices import AzurePrices
from migrateiq.core.price_snapshot import SnapshotPricingProvider
from migrateiq.core.pricing import (
    AWS_PRICE_LIST_SOURCE,
    AZURE_COST_SOURCE,
    AZURE_RETAIL_SOURCE,
    PricingProvider,
)
from migrateiq.core.service_prices import ServicePrices
from migrateiq.services.aws_account import cost_rows, money
from migrateiq.services.aws_advice import (
    NO_RESOURCES,
    PRICES_UNAVAILABLE,
    UnavailableError,
    attempt,
)
from migrateiq.services.models import ADVICE_SOURCE, ESTIMATE_SOURCE, KIND_AZURE_ESTATE

MAX_ITEMS = 5_000
MAX_ITEM_RESOURCES = 20
FAILED_EVENT = "azure_move_failed"


def azure_document(
    assessment_id: str,
    inventory: AzureInventory,
    target_region: str,
    load_prices: Callable[[str], ServicePrices],
    load_sizes: Callable[[str], PricingProvider],
    load_list_prices: Callable[[str], AzurePrices | None],
    logger: Any,
) -> dict[str, Any]:
    """The first two loaders give the prices of a Region or raise ServiceUnavailableError. The
    third gives those of an Azure region, or None."""
    summary = summarise(inventory)
    document: dict[str, Any] = {
        "assessment_id": assessment_id,
        "kind": KIND_AZURE_ESTATE,
        # Checked again before the result is shown (services/results.py).
        "customer_presentable": True,
        "pricing_source": AZURE_COST_SOURCE,
        "azure": {
            "label": inventory.label,
            "collected_at": inventory.collected_at.isoformat().replace("+00:00", "Z"),
            "target_region": target_region,
            "complete": not summary.unread,
            "month": summary.month,
            "subscriptions": [
                {
                    "key": one.key,
                    "name": one.name,
                    "unread": list(one.unread),
                    "warnings": list(summary.warnings.get(one.key, ())),
                    "cost_status": one.cost.status,
                }
                for one in inventory.subscriptions
            ],
            "counts": {
                "servers": summary.servers,
                "scale_sets": summary.scale_sets,
                "disks": summary.disks,
                "databases": summary.databases,
                "storage_accounts": summary.storage_accounts,
            },
            "cost": [
                {
                    "currency": currency,
                    "total": money(total),
                    "by_service": cost_rows(summary.cost_by_service[currency]),
                }
                for currency, total in sorted(summary.cost_by_currency.items())
            ],
            **attempt(
                "move",
                lambda: _move(inventory, target_region, load_prices, load_sizes, load_list_prices),
                logger,
                FAILED_EVENT,
            ),
        },
    }
    move = document["azure"]["move"]
    if move is not None:
        document[ADVICE_SOURCE] = AWS_PRICE_LIST_SOURCE
        if move["azure_prices_as_of"] is not None:
            document[ESTIMATE_SOURCE] = AZURE_RETAIL_SOURCE
    return document


def shorten_items(document: dict[str, Any], excess: int) -> None:
    """Drop the cheapest items until the stored result is `excess` bytes smaller. Nothing else is
    ever cut, and `items_count` keeps the full number."""
    move = document["azure"]["move"]
    items = move["items"] if move else []
    while items and excess > 0:
        excess -= len(json.dumps(items.pop(), separators=(",", ":"))) + 1  # and its comma


def _move(
    inventory: AzureInventory,
    target_region: str,
    load_prices: Callable[[str], ServicePrices],
    load_sizes: Callable[[str], PricingProvider],
    load_list_prices: Callable[[str], AzurePrices | None],
) -> dict[str, Any]:
    if not (
        inventory.servers
        or inventory.scale_sets
        or inventory.disks
        or inventory.databases
        or inventory.storage_accounts
    ):
        raise UnavailableError(NO_RESOURCES)
    prices, sizes = load_prices(target_region), load_sizes(target_region)
    list_prices = _list_prices(inventory, load_list_prices) if without_cost(inventory) else {}
    plan = plan_azure_move(inventory, prices, sizes, target_region, list_prices or None)
    # Rule 13. Only a price snapshot has a date, and the plan is not presentable without one.
    if plan.customer_presentable is not True or not isinstance(sizes, SnapshotPricingProvider):
        raise UnavailableError(PRICES_UNAVAILABLE)
    return {
        "prices_as_of": min(prices.generated_at, sizes.generated_at).date().isoformat(),
        "azure_prices_as_of": min(
            (one.generated_at.date().isoformat() for one in list_prices.values()), default=None
        ),
        "totals": [_total(one) for one in plan.totals],
        "comparison": _comparison(plan.comparison),
        "aws_on_demand": money(plan.aws_on_demand),
        "aws_savings_plan": money(plan.aws_savings_plan),
        "without_aws_price": plan.without_aws_price,
        "items": [_item(one) for one in sorted(plan.items, key=_order)[:MAX_ITEMS]],
        "items_count": len(plan.items),
        "not_compared": _not_compared(plan),
        "not_analysed": _not_analysed(plan.not_analysed),
        "data": {
            "disks_gb": money(plan.data.disks_gb),
            "databases_gb": money(plan.data.databases_gb),
            "blobs_gb": money(plan.data.blobs_gb),
            "total_gb": money(plan.data.total_gb),
            "unknown_sizes": plan.data.unknown_sizes,
        },
        "not_priced": list(plan.not_priced),
    }


def _list_prices(
    inventory: AzureInventory, load: Callable[[str], AzurePrices | None]
) -> dict[str, AzurePrices]:
    """Of the Azure regions that the resources are in. Without any there is no estimate."""
    resources = (
        *(*inventory.servers, *inventory.scale_sets, *inventory.disks),
        *(*inventory.databases, *inventory.storage_accounts),
    )
    found = {region: load(region) for region in sorted({one.region for one in resources})}
    return {region: prices for region, prices in found.items() if prices is not None}


def _total(one: CurrencyTotal) -> dict[str, Any]:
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


def _order(one: AzureMoveItem) -> tuple[Any, ...]:
    """Highest cost first and those without one last. Two databases can share an ID."""
    usd, today = one.today_usd, one.today
    return (
        *(usd is None, -(usd or Decimal(0))),
        *(today is None, -(today or Decimal(0))),
        *(one.id, one.kind, one.resources),
    )


def _item(one: AzureMoveItem) -> dict[str, Any]:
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


def _not_compared(plan: AzureMovePlan) -> list[dict[str, Any]]:
    found = Counter((one.kind, reason) for one in plan.items for reason in one.reasons)
    return [
        {"kind": kind, "reason": reason, "items": items}
        for (kind, reason), items in sorted(found.items(), key=lambda row: (-row[1], row[0]))
    ]


def _not_analysed(rows: Iterable[NotAnalysed]) -> list[dict[str, Any]]:
    """`rows` is sorted by currency, then largest first."""
    by_currency: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for row in rows:
        by_currency[row.currency][row.category] = row.amount
    return [
        {"currency": currency, "category": row["name"], "amount": row["amount"]}
        for currency, categories in by_currency.items()
        for row in cost_rows(categories)
    ]
