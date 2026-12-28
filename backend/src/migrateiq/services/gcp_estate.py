"""The stored result of a Google Cloud to AWS assessment. The contract: docs/gcp-assessment-api.md.

The calculation is in core/gcp_move.py. Without usable AWS prices, or after an error in it, `move`
is None and a code says why: today's cost comes from the customer's own bill and is still right.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any

from migrateiq.core.aws_move import CONTEXT, cents
from migrateiq.core.gcp_inventory import Commitment, GcpInventory, summarise
from migrateiq.core.gcp_move import CountedService, GcpMovePlan, Kind, OtherCost, plan_gcp_move
from migrateiq.core.price_snapshot import SnapshotPricingProvider
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, GCP_COST_SOURCE, PricingProvider
from migrateiq.core.service_prices import ServicePrices
from migrateiq.services.aws_account import MAX_COST_ROWS, cost_rows, money
from migrateiq.services.aws_advice import (
    NO_RESOURCES,
    PRICES_UNAVAILABLE,
    UnavailableError,
    attempt,
)
from migrateiq.services.estate import MAX_ITEMS, currency_total, not_analysed, plan_fields
from migrateiq.services.models import ADVICE_SOURCE, KIND_GCP_ESTATE

FAILED_EVENT = "gcp_move_failed"
UNASSIGNED = "Unassigned"  # what the bill gives no service for
# What the month really cost. The other kinds of lines, and one-time credits, are shown beside it.
_REAL_COST = ("usage", "commitment_fee")
_NOT_IN_TOTAL = (
    OtherCost.ONE_TIME_CREDITS,
    OtherCost.TAX,
    OtherCost.EARLIER_MONTH,
    OtherCost.ADJUSTMENT,
    OtherCost.ROUNDING,
    OtherCost.OTHER,
)

type _Costs = Mapping[str, Mapping[str, Decimal]]  # currency to name or code to amount


def gcp_document(
    assessment_id: str,
    inventory: GcpInventory,
    target_region: str,
    load_prices: Callable[[str], ServicePrices],
    load_sizes: Callable[[str], PricingProvider],
    logger: Any,
) -> dict[str, Any]:
    """Both loaders give the prices of a Region or raise ServiceUnavailableError."""
    summary = summarise(inventory)
    with localcontext(CONTEXT):
        services, others = _costs(inventory)
        totals = {currency: sum(found.values(), Decimal(0)) for currency, found in services.items()}
    document: dict[str, Any] = {
        "assessment_id": assessment_id,
        "kind": KIND_GCP_ESTATE,
        # Checked again before the result is shown (services/results.py).
        "customer_presentable": True,
        "pricing_source": GCP_COST_SOURCE,
        "gcp": {
            "label": inventory.label,
            "collected_at": _time(inventory.collected_at),
            "target_region": target_region,
            "complete": not summary.unread,
            "month": summary.month,
            "projects": [
                {
                    "key": one.key,
                    "name": one.name,
                    "billing_account": one.billing_account,
                    "unread": list(one.unread),
                }
                for one in inventory.projects
            ],
            "billing_accounts": [
                {
                    "key": one.key,
                    "cost_status": one.status,
                    "warnings": list(summary.warnings.get(one.key, ())),
                    "other_projects": one.other_projects,
                }
                for one in inventory.billing_accounts
            ],
            "counts": dict(summary.resources),
            "cost": [
                {
                    "currency": currency,
                    "total": money(totals[currency]),
                    "by_service": cost_rows(_largest_first(services[currency])),
                    "not_in_total": [
                        {"code": code, "amount": money(others[currency][code])}
                        for code in _NOT_IN_TOTAL
                        if cents(others[currency][code])
                    ],
                }
                for currency in sorted(services)
            ],
            **attempt(
                "move",
                lambda: _move(inventory, target_region, load_prices, load_sizes, totals),
                logger,
                FAILED_EVENT,
            ),
        },
    }
    if document["gcp"]["move"] is not None:
        document[ADVICE_SOURCE] = AWS_PRICE_LIST_SOURCE
    return document


def _costs(inventory: GcpInventory) -> tuple[_Costs, _Costs]:
    """The real cost by service, and what the bill has besides by OtherCost."""
    service_of = {one.id: one.service for one in inventory.price_items}
    services: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    others: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for account in inventory.billing_accounts:
        if account.currency is None:
            continue
        # Also for a bill that has nothing but tax: its total is then a known zero.
        real, beside = services[account.currency], others[account.currency]
        for line in account.lines:
            beside[OtherCost.ONE_TIME_CREDITS] += line.one_time
            if line.kind in _REAL_COST:
                real[service_of.get(line.price_item or "", UNASSIGNED)] += line.lasting
            else:
                beside[OtherCost(line.kind)] += line.lasting
    return services, others


def _largest_first(amounts: Mapping[str, Decimal]) -> dict[str, Decimal]:
    return dict(sorted(amounts.items(), key=lambda one: (-one[1], one[0])))


def _time(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _move(
    inventory: GcpInventory,
    target_region: str,
    load_prices: Callable[[str], ServicePrices],
    load_sizes: Callable[[str], PricingProvider],
    real_cost: Mapping[str, Decimal],
) -> dict[str, Any]:
    if not any(getattr(inventory, kind) for kind in Kind):
        raise UnavailableError(NO_RESOURCES)
    prices, sizes = load_prices(target_region), load_sizes(target_region)
    plan = plan_gcp_move(inventory, prices, sizes, target_region)
    # Rule 13. Only a price snapshot has a date, and the plan is not presentable without one.
    if plan.customer_presentable is not True or not isinstance(sizes, SnapshotPricingProvider):
        raise UnavailableError(PRICES_UNAVAILABLE)
    return {
        "prices_as_of": min(prices.generated_at, sizes.generated_at).date().isoformat(),
        # The place for the estimate at Google's list prices (stage 4 of docs/phase-3-plan.md): the
        # date of those prices, for a file for which `has_usable_bill` is false. A date is refused
        # in services/results.py and core/estate_report.py until its source is known there.
        "gcp_prices_as_of": None,
        "totals": _totals(plan, real_cost),
        **plan_fields(plan, MAX_ITEMS),
        "commitments": [_commitment(one) for one in plan.commitments],
        "spend_based_commitments": plan.spend_based_commitments,
        "not_analysed": not_analysed(plan.not_analysed),
        "other_costs": [
            {"currency": one.currency, "code": one.category, "amount": money(one.amount)}
            for one in plan.other_costs
            if one.category not in _NOT_IN_TOTAL and one.amount
        ],
        "counted": _counted(plan.counted),
        "data": {
            "disks_gb": money(plan.data.disks_gb),
            "databases_gb": money(plan.data.databases_gb),
            "buckets_gb": money(plan.data.buckets_gb),
            "total_gb": money(plan.data.total_gb),
            "unknown_sizes": plan.data.unknown_sizes,
        },
    }


def _totals(plan: GcpMovePlan, real_cost: Mapping[str, Decimal]) -> list[dict[str, Any]]:
    """The plan counts the whole bill. Here the total is that of `cost`, so without tax and
    one-time credits, which are all in the part that is not analysed."""
    found = []
    for one in plan.totals:
        total = cents(real_cost[one.currency])
        left = total - one.compared - one.not_compared
        found.append(currency_total(replace(one, total=total, not_analysed=left)))
    return found


def _commitment(one: Commitment) -> dict[str, Any]:
    return {
        "id": one.id,
        "region": one.region,
        "state": one.state,
        "category": one.category,
        "type": one.type,
        "months": one.months,
        "vcpus": one.vcpus,
        "memory_gib": one.memory_gib,
        "gpus": one.gpus,
        "local_ssd_gib": one.local_ssd_gib,
        "licences": one.licences,
        "auto_renew": one.auto_renew,
        "ends_at": None if one.ends_at is None else _time(one.ends_at),
    }


def _counted(rows: tuple[CountedService, ...]) -> list[dict[str, Any]]:
    """`rows` is sorted, largest first."""
    found = [{"service": one.service, "count": one.count} for one in rows[:MAX_COST_ROWS]]
    if len(rows) > MAX_COST_ROWS:
        found.append({"service": "Other", "count": sum(one.count for one in rows[MAX_COST_ROWS:])})
    return found
