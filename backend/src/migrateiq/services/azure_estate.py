"""The stored result of an Azure to AWS assessment. docs/azure-assessment-api.md is the contract.

The calculation is in core/azure_move.py. Without usable AWS prices, or after an error in it, `move`
is None and a code says why: today's cost comes from the customer's own bill and is still right.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from migrateiq.core.azure_inventory import AzureInventory, summarise
from migrateiq.core.azure_move import plan_azure_move, without_cost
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
from migrateiq.services.estate import MAX_ITEMS, currency_total, not_analysed, plan_fields
from migrateiq.services.models import ADVICE_SOURCE, ESTIMATE_SOURCE, KIND_AZURE_ESTATE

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
        "totals": [currency_total(one) for one in plan.totals],
        **plan_fields(plan, MAX_ITEMS),
        "not_analysed": not_analysed(plan.not_analysed),
        "data": {
            "disks_gb": money(plan.data.disks_gb),
            "databases_gb": money(plan.data.databases_gb),
            "blobs_gb": money(plan.data.blobs_gb),
            "total_gb": money(plan.data.total_gb),
            "unknown_sizes": plan.data.unknown_sizes,
        },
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
