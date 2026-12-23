"""Savings and the move for the stored result of an AWS account assessment.

docs/aws-assessment-api.md is the contract. The calculations are in core/aws_costs.py,
core/aws_optimise.py and core/aws_move.py. Nothing here stops an assessment: without usable prices,
or after an error, the part is None and a code says why (CLAUDE.md rule 13).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from functools import cache
from typing import Any

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core.aws_costs import AwsCosts, Basis, Unmatched, compute_costs
from migrateiq.core.aws_inventory import AwsInventory, Usage
from migrateiq.core.aws_move import (
    NOT_PRICED_NEEDS,
    SAME_REGION_NOT_PRICED,
    AffectedCommitment,
    Bill,
    Blocker,
    MoveChoices,
    MovePlan,
    ServiceTotal,
    plan_move,
)
from migrateiq.core.aws_optimise import Kind, Suggestion, find_savings
from migrateiq.core.service_prices import ServicePrices
from migrateiq.services.aws_account import MAX_COST_ROWS, money
from migrateiq.services.pricing_source import service_price_regions
from migrateiq.services.validation import MoveRequest

MAX_ROWS = 500
MAX_BLOCKER_RESOURCES = 20
FAILED_EVENT = "aws_advice_failed"

PRICES_UNAVAILABLE = "prices_unavailable"
NO_RESOURCES = "no_resources"
NOTHING_TO_MOVE = "nothing_to_move"
CALCULATION_FAILED = "calculation_failed"
RESULT_TOO_LARGE = "result_too_large"
OLDER_RESULT = "older_result"

# The calculation explains a suggestion in sentences only. These parts of them are the codes of the
# contract. A test fails when one is no longer in the calculation.
NOTE_TEXTS = {
    "But the highest peak": "too_small_for_the_highest_peak",
    "so it is not reduced": "memory_not_reduced",
    "Its vCPUs are half a core each": "half_core_vcpus",
    "This saves only if today's": "needs_todays_discount",
    "does not show how long this one ran": "hours_not_known",
    "all servers of this type together": "hours_shared",
    "existing Savings Plan is not used up": "existing_plan_may_already_pay",
    "Instead of the 1-year": "instead_of_1_year",
}
UPFRONT = re.compile(r"([0-9]+\.[0-9]{2}) USD is due at the start\.")
_NEW_TYPE = frozenset({Kind.SMALLER, Kind.NEWER, Kind.GRAVITON})

# The codes of the sentences in core/aws_move.py, in their order.
NOT_INCLUDED = dict(
    zip(
        (*NOT_PRICED_NEEDS, *SAME_REGION_NOT_PRICED),
        (
            "snapshots_and_images",
            "network_components",
            "data_transfer_at_the_target",
            "requests",
            "encryption_keys",
            "changes_during_the_move",
            "tools_and_downtime",
            "licences",
            "transfer_between_zones",
            "object_copy_requests",
            "shared_snapshots",
            "encryption_again",
        ),
        strict=True,
    )
)

type _Load = Callable[[str], ServicePrices]


class _UnavailableError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def advice(
    inventory: AwsInventory, move: MoveRequest | None, load: _Load, logger: Any
) -> dict[str, Any]:
    """The last four fields of `aws`. `load` gives the prices of a Region or raises
    ServiceUnavailableError."""
    load = cache(load)
    fields = no_advice(None, move)
    fields |= _attempt("savings", lambda: _savings(inventory, load), logger)
    if move is not None:
        fields |= _attempt("move", lambda: _move(inventory, move, load), logger)
    return fields


def no_advice(code: str | None, move: object) -> dict[str, Any]:
    """The four fields without a result. `move` is None when none was asked for."""
    return {
        "savings": None,
        "savings_unavailable": code,
        "move": None,
        "move_unavailable": None if move is None else code,
    }


def _attempt(name: str, build: Callable[[], dict[str, Any]], logger: Any) -> dict[str, Any]:
    try:
        return {name: build(), f"{name}_unavailable": None}
    except _UnavailableError as error:
        code = error.code
    except ServiceUnavailableError:  # logged where the prices are refused
        code = PRICES_UNAVAILABLE
    except Exception as error:  # noqa: BLE001 - the inventory and the bill are still right
        # Only the type: the message can hold values of the file.
        logger.error(FAILED_EVENT, part=name, error_type=type(error).__name__)
        code = CALCULATION_FAILED
    return {name: None, f"{name}_unavailable": code}


def _regions(inventory: AwsInventory) -> set[str]:
    """The Regions with resources."""
    lists = (inventory.servers, inventory.disks, inventory.databases, inventory.buckets)
    return {one.region for resources in lists for one in resources if one.region is not None}


def _as_of(prices: Mapping[str, ServicePrices]) -> str:
    return min(one.generated_at for one in prices.values()).date().isoformat()


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Savings
# ---------------------------------------------------------------------------


def _savings(inventory: AwsInventory, load: _Load) -> dict[str, Any]:
    used = _regions(inventory)
    if not used:
        raise _UnavailableError(NO_RESOURCES)
    priced = used & service_price_regions()
    if not priced:
        raise _UnavailableError(PRICES_UNAVAILABLE)
    prices = {region: load(region) for region in sorted(priced)}
    costs = compute_costs(inventory, prices)
    found = find_savings(inventory, costs, prices)
    if found.customer_presentable is not True:
        raise _UnavailableError(PRICES_UNAVAILABLE)

    # From the exact amount, so that it is the same figure as in `cost`.
    today = found.today if costs.bill is None else costs.bill
    known = costs.basis is Basis.BILL or today > 0
    describe = _describer(inventory)
    main = [one for one in found.suggestions if one.in_total]
    options = [one for one in found.suggestions if not one.in_total]
    skipped = Counter((one.resource.kind, one.reason) for one in found.skipped)
    return {
        "basis": found.basis,
        "prices_as_of": _as_of(prices),
        "today": money(today) if known else None,
        "after": money(_cents(today) - found.saving) if known else None,
        "saving": money(found.saving) if known else None,
        "suggestions": [describe(one) for one in main[:MAX_ROWS]],
        "suggestions_count": len(main),
        "options": [describe(one) for one in options[:MAX_ROWS]],
        "options_count": len(options),
        "no_plan": found.no_plan,
        "skipped": [
            {"resource_kind": kind, "reason": reason, "count": count}
            for (kind, reason), count in sorted(skipped.items())
        ],
        "unmatched": _unmatched(costs),
        "limits": list(found.limits),
        "regions_not_priced": sorted(used - priced),
    }


def _cents(amount: Decimal) -> Decimal:
    return Decimal(money(amount) or 0)


def _describer(inventory: AwsInventory) -> Callable[[Suggestion], dict[str, Any]]:
    names = {(one.region, one.id): one.name for one in inventory.servers}
    # A cluster has no CPU data of its own, and can have the id of an instance.
    clusters = {(one.region, one.id) for one in inventory.databases if one.kind == "cluster"}
    use: dict[tuple[str, str | None, str | None], tuple[Usage | None, Usage | None]] = {
        **{("server", one.region, one.id): (one.cpu, one.memory) for one in inventory.servers},
        **{
            ("database", one.region, one.id): (one.cpu, None)
            for one in inventory.databases
            if (one.region, one.id) not in clusters
        },
    }

    def describe(one: Suggestion) -> dict[str, Any]:
        resource = one.resource
        cpu, memory = None, None
        if one.kind in _NEW_TYPE:
            cpu, memory = use.get((resource.kind, resource.region, resource.id), (None, None))
        name = names.get((resource.region or "", resource.id or ""))
        upfront = UPFRONT.search(one.reason)
        return {
            "kind": one.kind,
            "resource": {
                "kind": resource.kind,
                "region": resource.region,
                "id": resource.id,
                "name": name if resource.kind == "server" else None,
            },
            "current": one.current,
            "proposed": one.proposed,
            "today": money(one.today),
            "after": money(one.new),
            "saving": money(one.saving),
            "confidence": one.confidence,
            "notes": [code for text, code in NOTE_TEXTS.items() if text in one.reason],
            "upfront": upfront[1] if upfront else None,
            "cpu_p95": cpu.p95 if cpu else None,
            "cpu_maximum": cpu.maximum if cpu else None,
            "memory_maximum": memory.maximum if memory else None,
        }

    return describe


def _unmatched(costs: AwsCosts) -> dict[str, Any] | None:
    if costs.basis is not Basis.BILL:
        return None
    by_reason: dict[str, Decimal] = defaultdict(Decimal)
    for one in costs.unmatched:
        by_reason[one.reason] += one.amount

    def order(one: Unmatched) -> tuple[Decimal, str, str, str]:
        return -one.amount, one.region, one.service, one.reason

    return {
        "total": money(sum(by_reason.values(), Decimal(0))),
        "by_reason": [
            {"reason": reason, "amount": money(amount)}
            for reason, amount in sorted(by_reason.items(), key=lambda row: (-row[1], row[0]))
        ],
        "rows": [
            {
                "region": one.region,
                "service": one.service,
                "reason": one.reason,
                "amount": money(one.amount),
            }
            for one in sorted(costs.unmatched, key=order)[:MAX_COST_ROWS]
        ],
        "count": len(costs.unmatched),
    }


# ---------------------------------------------------------------------------
# Move
# ---------------------------------------------------------------------------


def _move(inventory: AwsInventory, move: MoveRequest, load: _Load) -> dict[str, Any]:
    target = move.target_region
    used = _regions(inventory)
    in_file = used | {status.region for status in inventory.regions}
    wanted = move.source_regions
    if wanted is None:
        # In one account, what is in the target Region already does not move.
        wanted = tuple(used - {target} if move.same_account else used)
    without_prices = used - service_price_regions()
    sources = sorted(set(wanted) & in_file - without_prices)
    left_out = [
        {"region": region, "reason": "no_prices" if region in without_prices else "not_in_file"}
        for region in sorted(set(wanted) - set(sources))
    ]
    moving = used & set(sources)
    if not moving:
        lost = set(wanted) & without_prices
        raise _UnavailableError(PRICES_UNAVAILABLE if lost else NOTHING_TO_MOVE)
    prices = {region: load(region) for region in sorted(moving | {target})}
    choices = MoveChoices(tuple(sources), target, move.same_account, move.both_sides_days)
    plan = plan_move(inventory, prices, choices)
    if plan.customer_presentable is not True:
        raise _UnavailableError(PRICES_UNAVAILABLE)

    compared = any(one.compared for one in plan.services)
    blockers = sorted(plan.blockers, key=lambda one: -len(one.resources))
    reasons = Counter((i.service, reason) for i in plan.items for reason in i.reasons)
    notes = Counter((i.service, note) for i in plan.items for note in i.notes)
    gaps = plan.gaps
    needs = (*gaps.not_priced_needs, *gaps.same_region_not_priced)
    return {
        "target_region": target,
        "account": "same" if move.same_account else "other",
        "source_regions": sources,
        "regions_left_out": left_out,
        "prices_as_of": _as_of(prices),
        "list_today": money(plan.list_today) if compared else None,
        "list_target": money(plan.list_target) if compared else None,
        "estimate": _estimate(plan),
        "services": [_service(one) for one in plan.services],
        "bill": None if plan.bill is None else _bill(plan.bill),
        "not_priced": _counts(reasons, "reason"),
        "item_notes": _counts(notes, "note"),
        "blockers": [_blocker(one) for one in blockers[:MAX_ROWS]],
        "blockers_count": len(blockers),
        "data": [
            {
                "region": one.region,
                "disks_gb": money(one.disks_gb),
                "databases_gb": money(one.databases_gb),
                "buckets_gb": money(one.buckets_gb),
                "total_gb": money(one.total_gb),
                "unknown_sizes": one.unknown_sizes,
                "transfer_cost": money(one.transfer_cost),
                "transfer_status": one.transfer_status,
            }
            for one in plan.data
        ],
        "transfer_total": money(plan.transfer_total),
        "both_sides": {
            "days": plan.both_sides.days,
            "cost": money(plan.both_sides.cost),
            "not_priced": plan.both_sides.not_priced,
        },
        "commitments": [_commitment(one) for one in plan.commitments[:MAX_ROWS]],
        "commitments_count": len(plan.commitments),
        "buckets_without_region": len(gaps.buckets_without_region),
        "buckets_not_measured": gaps.buckets_not_measured,
        "bill_warnings": list(gaps.bill_warnings),
        "not_included": [NOT_INCLUDED[need] for need in needs],
    }


def _counts(found: Mapping[tuple[str, str], int], name: str) -> list[dict[str, Any]]:
    return [
        {"service": service, name: value, "count": count}
        for (service, value), count in sorted(found.items())
    ]


def _estimate(plan: MovePlan) -> dict[str, Any] | None:
    """The services that have an estimate, so that both amounts are about the same things."""
    rows = [
        (one.real_today, one.estimated_target)
        for one in plan.services
        if one.real_today is not None and one.estimated_target is not None
    ]
    if not rows:
        return None
    return {
        "today": money(sum((real for real, _ in rows), Decimal(0))),
        "target": money(sum((estimate.amount for _, estimate in rows), Decimal(0))),
        "not_estimated": len(plan.services) - len(rows),
        "notes": sorted({note for _, estimate in rows for note in estimate.notes}),
    }


def _service(one: ServiceTotal) -> dict[str, Any]:
    estimate = one.estimated_target
    return {
        "service": one.service,
        "region": one.region,
        "list_today": money(one.list_today) if one.compared else None,
        "list_target": money(one.list_target) if one.compared else None,
        "compared": one.compared,
        "not_compared": one.not_compared,
        "real_today": money(one.real_today),
        "estimated_target": None if estimate is None else money(estimate.amount),
        "estimate_notes": [] if estimate is None else list(estimate.notes),
        "estimate_gap": one.estimate_gap,
        "priced_share": None if one.priced_share is None else float(one.priced_share),
    }


def _bill(bill: Bill) -> dict[str, Any]:
    rows = bill.not_analysed  # largest first
    return {
        "total": money(bill.total),
        "after_discounts": bill.after_discounts,
        "staying": money(bill.staying),
        "not_analysed": money(sum((row.cost for row in rows), Decimal(0))),
        "not_analysed_rows": [
            {"region": row.region, "service": row.service, "amount": money(row.cost)}
            for row in rows[:MAX_COST_ROWS]
        ],
        "not_analysed_count": len(rows),
    }


def _blocker(one: Blocker) -> dict[str, Any]:
    return {
        "kind": one.kind,
        "region": one.region,
        "name": one.name,
        "detail": one.detail,
        "resources": list(one.resources[:MAX_BLOCKER_RESOURCES]),
        "resources_count": len(one.resources),
        "alternative": one.alternative,
        "notes": list(one.notes),
    }


def _commitment(affected: AffectedCommitment) -> dict[str, Any]:
    one = affected.commitment
    hourly = one.hourly_commitment
    return {
        "kind": one.kind,
        "region": one.region,
        "description": one.description,
        "product": one.product,
        "count": one.count,
        "hourly_commitment": None if hourly is None else f"{hourly:f}",
        "payment": one.payment,
        "ends_at": _time(one.ends_at),
        "tied_to": list(affected.tied_to),
    }
