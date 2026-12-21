"""Compare the customer's current monthly cost with the projected AWS cost.

All money is Decimal in USD. Each server's monthly line (compute plus storage) is rounded half-up
to cents, exactly as the result and the reports show it, and the totals are the sum of those
lines, so a reader adding up the per-server column gets the total to the cent. Percentages and
annual figures are derived from the rounded monetary figures.

CLAUDE.md rule 13: figures derived from the test pricing fixture must never be shown to a
customer. `customer_presentable` is true only for the real AWS Price List source.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from migrateiq.core.sizing import (
    LICENCE_NOT_PRICED_NOTES,
    OS_UNRECOGNISED_NOTE,
    Confidence,
    ServerSizing,
    SizingReport,
    SizingStatus,
)

MAX_MONTHLY_COST = Decimal(100_000_000)
CURRENCY = "USD"
_CENT = Decimal("0.01")
_HUNDRED = Decimal(100)
_STRING_COST = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", re.ASCII)
_MAX_DECIMAL_PLACES = 6

NO_COMPARISON_REASON = "No running servers to compare"
SP_UNAVAILABLE_REASON = (
    "AWS publishes Savings Plan rates outside the Price List API; they are not included"
)
# Fields that carry a Savings Plan figure. Absent (None) whenever any priced server lacks a rate.
SP_TCO_FIELDS = (
    "aws_one_year_sp_monthly",
    "saving_one_year_sp_monthly",
    "saving_one_year_sp_pct",
    "saving_one_year_sp_annual",
    "cheaper_on_aws_one_year_sp",
)


class InvalidCostError(ValueError):
    """The customer-entered monthly cost is not acceptable. The message never echoes the input."""


def _cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def parse_monthly_cost(value: object) -> Decimal:
    """Validate a monthly cost. Accepts int, Decimal or a plain decimal string. Never a float."""
    if isinstance(value, bool):
        raise InvalidCostError("monthly cost must be a number")
    if isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidCostError("monthly cost must be a finite number")
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -_MAX_DECIMAL_PLACES:
            raise InvalidCostError("monthly cost has too many decimal places")
        number = value
    elif isinstance(value, str):
        if not _STRING_COST.fullmatch(value):
            raise InvalidCostError("monthly cost must be a plain decimal number")
        number = Decimal(value)
    else:
        raise InvalidCostError("monthly cost must be a number")
    if number < 0 or number > MAX_MONTHLY_COST:
        raise InvalidCostError("monthly cost is outside the allowed range")
    return _cents(number + Decimal(0))


@dataclass(frozen=True, slots=True)
class TcoResult:
    current_monthly: Decimal
    aws_on_demand_monthly: Decimal
    aws_one_year_sp_monthly: Decimal | None
    saving_on_demand_monthly: Decimal | None
    saving_one_year_sp_monthly: Decimal | None
    saving_on_demand_pct: Decimal | None
    saving_one_year_sp_pct: Decimal | None
    saving_on_demand_annual: Decimal | None
    saving_one_year_sp_annual: Decimal | None
    cheaper_on_aws_on_demand: bool | None
    cheaper_on_aws_one_year_sp: bool | None
    servers_total: int
    servers_priced: int
    servers_unsized: int
    servers_without_sp_rate: int
    servers_sized_on_allocated: int
    # Priced servers whose Red Hat, SUSE or SQL Server licence premium is not in the figure, and
    # priced servers whose unrecognised operating system was priced as Linux.
    servers_licence_not_priced: int
    servers_os_unrecognised: int
    # Powered-off and suspended servers: in `servers_total` but in no figure above. Their
    # would-be On-Demand cost (sum of their rounded lines) is `excluded_would_add_monthly`; a
    # server that could not be sized or priced has none and is counted in
    # `servers_excluded_unpriced`.
    servers_excluded: int
    servers_excluded_unpriced: int
    excluded_would_add_monthly: Decimal
    low_confidence: bool
    low_confidence_share_pct: Decimal | None
    is_complete: bool
    pricing_source: str
    customer_presentable: bool
    savings_plan_available: bool
    savings_plan_unavailable_reason: str | None
    # False when no server is in the total (all off or suspended, or none could be priced): a 0.00
    # AWS figure is then not a saving, so every saving field is None.
    comparison_available: bool = True
    comparison_unavailable_reason: str | None = None
    currency: str = CURRENCY


def server_on_demand_monthly(result: ServerSizing) -> Decimal:
    """One server's On-Demand line: compute plus storage, rounded half-up to cents."""
    if result.compute_on_demand_monthly is None:
        raise ValueError("a sized server must carry an on-demand price")
    return _cents(result.compute_on_demand_monthly + result.storage_monthly)


def server_savings_plan_monthly(result: ServerSizing) -> Decimal | None:
    """One server's Savings Plan line (storage undiscounted), rounded to cents, or None."""
    if result.compute_savings_plan_monthly is None:
        return None
    return _cents(result.compute_savings_plan_monthly + result.storage_monthly)


def _percentage(saving: Decimal, current: Decimal) -> Decimal | None:
    if current == 0:
        return None
    return (saving / current * _HUNDRED).quantize(_CENT, rounding=ROUND_HALF_UP)


def compute_tco(current_monthly_cost: object, report: SizingReport) -> TcoResult:
    """Savings of moving to AWS On-Demand and to a one-year compute Savings Plan.

    Servers that could not be sized or priced are excluded and counted; `is_complete` says so.
    Raises InvalidCostError if the customer-entered cost is not acceptable.
    """
    current = parse_monthly_cost(current_monthly_cost)

    od_total = Decimal(0)
    sp_total = Decimal(0)
    flagged_od = Decimal(0)
    priced = unsized = without_sp = flagged = licence = unrecognised = 0
    excluded = excluded_unpriced = 0
    would_add = Decimal(0)
    any_low = False
    for result in report.results:
        if not result.in_estimate:
            excluded += 1
            if result.status is SizingStatus.SIZED:
                would_add += server_on_demand_monthly(result)
            else:
                excluded_unpriced += 1
            continue
        if result.sized_on_allocated_capacity:
            flagged += 1
        if result.status is not SizingStatus.SIZED:
            unsized += 1
            continue
        priced += 1
        # Only a figure that is in the total can make the total low confidence. A server sized on
        # allocated capacity counts either way (it is `servers_sized_on_allocated`).
        if result.confidence is Confidence.LOW:
            any_low = True
        if LICENCE_NOT_PRICED_NOTES.intersection(result.notes):
            licence += 1
        if OS_UNRECOGNISED_NOTE in result.notes:
            unrecognised += 1
        server_od = server_on_demand_monthly(result)
        od_total += server_od
        if result.sized_on_allocated_capacity:
            flagged_od += server_od
        server_sp = server_savings_plan_monthly(result)
        if server_sp is None:
            without_sp += 1
        else:
            sp_total += server_sp

    od = _cents(od_total)
    # A Savings Plan total is only honest when every priced server has a rate. Otherwise there is
    # no figure at all: never an on-demand number presented as a Savings Plan one.
    sp_available = without_sp == 0
    sp = _cents(sp_total) if sp_available else None
    comparable = priced > 0
    saving_od = current - od if comparable else None
    saving_sp = None if sp is None or not comparable else current - sp
    share = None if od_total == 0 else _percentage(flagged_od, od_total)

    return TcoResult(
        current_monthly=current,
        aws_on_demand_monthly=od,
        aws_one_year_sp_monthly=sp,
        saving_on_demand_monthly=saving_od,
        saving_one_year_sp_monthly=saving_sp,
        saving_on_demand_pct=None if saving_od is None else _percentage(saving_od, current),
        saving_one_year_sp_pct=None if saving_sp is None else _percentage(saving_sp, current),
        saving_on_demand_annual=None if saving_od is None else saving_od * 12,
        saving_one_year_sp_annual=None if saving_sp is None else saving_sp * 12,
        cheaper_on_aws_on_demand=None if saving_od is None else saving_od > 0,
        cheaper_on_aws_one_year_sp=None if saving_sp is None else saving_sp > 0,
        servers_total=len(report.results),
        servers_priced=priced,
        servers_unsized=unsized,
        servers_without_sp_rate=without_sp,
        servers_sized_on_allocated=flagged,
        servers_licence_not_priced=licence,
        servers_os_unrecognised=unrecognised,
        servers_excluded=excluded,
        servers_excluded_unpriced=excluded_unpriced,
        excluded_would_add_monthly=_cents(would_add),
        low_confidence=flagged > 0 or any_low,
        low_confidence_share_pct=share,
        is_complete=unsized == 0,
        pricing_source=report.pricing_source,
        customer_presentable=report.presentable,
        savings_plan_available=sp_available,
        savings_plan_unavailable_reason=None if sp_available else SP_UNAVAILABLE_REASON,
        comparison_available=comparable,
        comparison_unavailable_reason=None if comparable else NO_COMPARISON_REASON,
    )


def suppress_unavailable_savings_plan(
    tco: Mapping[str, Any], servers: Sequence[Any]
) -> tuple[dict[str, Any], list[Any]]:
    """Copies of a stored result with every Savings Plan figure removed when any priced server
    had no rate. Results stored before the figures were withheld carry on-demand numbers under
    the Savings Plan names; this keeps them from ever being shown. Other results pass unchanged.
    """
    without = tco.get("servers_without_sp_rate")
    clean_tco = dict(tco)
    if isinstance(without, bool) or not isinstance(without, int) or without <= 0:
        clean_tco.setdefault("savings_plan_available", True)
        clean_tco.setdefault("savings_plan_unavailable_reason", None)
        return clean_tco, list(servers)
    for name in SP_TCO_FIELDS:
        clean_tco[name] = None
    clean_tco["savings_plan_available"] = False
    clean_tco["savings_plan_unavailable_reason"] = SP_UNAVAILABLE_REASON
    clean_servers = [
        {**s, "one_year_sp_monthly": None} if isinstance(s, Mapping) else s for s in servers
    ]
    return clean_tco, clean_servers
