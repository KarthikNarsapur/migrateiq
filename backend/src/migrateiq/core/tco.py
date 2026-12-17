"""Compare the customer's current monthly cost with the projected AWS cost.

All money is Decimal in USD. Totals are summed unrounded and rounded half-up to cents once;
percentages and annual figures are derived from the rounded monetary figures so that what a
report shows is internally consistent.

CLAUDE.md rule 13: figures derived from the test pricing fixture must never be shown to a
customer. `customer_presentable` is true only for the real AWS Price List source.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE
from migrateiq.core.sizing import ServerSizing, SizingReport, SizingStatus

MAX_MONTHLY_COST = Decimal(100_000_000)
CURRENCY = "USD"
_CENT = Decimal("0.01")
_HUNDRED = Decimal(100)
_STRING_COST = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", re.ASCII)
_MAX_DECIMAL_PLACES = 6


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
    aws_one_year_sp_monthly: Decimal
    saving_on_demand_monthly: Decimal
    saving_one_year_sp_monthly: Decimal
    saving_on_demand_pct: Decimal | None
    saving_one_year_sp_pct: Decimal | None
    saving_on_demand_annual: Decimal
    saving_one_year_sp_annual: Decimal
    cheaper_on_aws_on_demand: bool
    cheaper_on_aws_one_year_sp: bool
    servers_total: int
    servers_priced: int
    servers_unsized: int
    servers_without_sp_rate: int
    servers_sized_on_allocated: int
    low_confidence: bool
    low_confidence_share_pct: Decimal | None
    is_complete: bool
    pricing_source: str
    customer_presentable: bool
    currency: str = CURRENCY


def _on_demand(result: ServerSizing) -> Decimal:
    if result.compute_on_demand_monthly is None:
        raise ValueError("a sized server must carry an on-demand price")
    return result.compute_on_demand_monthly + result.storage_monthly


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
    priced = unsized = without_sp = flagged = 0
    for result in report.results:
        if result.sized_on_allocated_capacity:
            flagged += 1
        if result.status is not SizingStatus.SIZED:
            unsized += 1
            continue
        priced += 1
        server_od = _on_demand(result)
        od_total += server_od
        if result.sized_on_allocated_capacity:
            flagged_od += server_od
        if result.compute_savings_plan_monthly is None:
            without_sp += 1
            sp_total += server_od
        else:
            sp_total += result.compute_savings_plan_monthly + result.storage_monthly

    od = _cents(od_total)
    sp = _cents(sp_total)
    saving_od = current - od
    saving_sp = current - sp
    share = None if od_total == 0 else _percentage(flagged_od, od_total)

    return TcoResult(
        current_monthly=current,
        aws_on_demand_monthly=od,
        aws_one_year_sp_monthly=sp,
        saving_on_demand_monthly=saving_od,
        saving_one_year_sp_monthly=saving_sp,
        saving_on_demand_pct=_percentage(saving_od, current),
        saving_one_year_sp_pct=_percentage(saving_sp, current),
        saving_on_demand_annual=saving_od * 12,
        saving_one_year_sp_annual=saving_sp * 12,
        cheaper_on_aws_on_demand=saving_od > 0,
        cheaper_on_aws_one_year_sp=saving_sp > 0,
        servers_total=len(report.results),
        servers_priced=priced,
        servers_unsized=unsized,
        servers_without_sp_rate=without_sp,
        servers_sized_on_allocated=flagged,
        low_confidence=flagged > 0,
        low_confidence_share_pct=share,
        is_complete=unsized == 0,
        pricing_source=report.pricing_source,
        customer_presentable=report.presentable and report.pricing_source == AWS_PRICE_LIST_SOURCE,
    )
