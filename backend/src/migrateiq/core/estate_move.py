"""What the move of an estate from another cloud to AWS has in common: the item, the totals, the
comparison, and the choice of an EBS volume and an RDS class. Pure.

A caller makes one `RawItem` for each thing it maps, gives it the AWS price (`volume`, `Rds.price`)
and the cost of today, and passes all of them to `totals` and `compare`, inside
`localcontext(CONTEXT)` of core/aws_move.py. It has its own enums of codes, for `rounded` and
`compare`: its Reason needs every code that is added or returned here as text, and its NoSaving
`nothing_compared`, `no_usd` and `share_too_small`. A server has the kind `servers` or `scale_sets`.
core/azure_move.py is the example.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Final

from migrateiq.core.aws_costs import GP3_IOPS, GP3_MIBPS
from migrateiq.core.aws_move import (
    MIN_PRICED_SHARE,
    MIN_REAL_TO_LIST,
    Candidate,
    candidates,
    cents,
)
from migrateiq.core.service_prices import Deployment, ServicePrices, TieredPrice
from migrateiq.core.sizing import HOURS_PER_MONTH, Confidence

# One EBS volume. The first four and the largest size are in AWS's price list. How IOPS depend on
# the size and on the throughput is not (docs/azure-move.md).
GP3_MAX_IOPS: Final = 80_000
GP3_MAX_MIBPS: Final = 2_000
IO2_MAX_IOPS: Final = 256_000
IO2_MAX_MIBPS: Final = 4_000
MAX_VOLUME_GIB: Final = 65_536
GP3_IOPS_PER_GIB: Final = 500
IO2_IOPS_PER_GIB: Final = 1_000
IOPS_PER_MIBPS: Final = 4

MIN_DATABASE_GIB: Final = 20
# gp3 of RDS for these engines is striped from this size on, and then includes more speed. From
# search results of AWS's RDS user guide, 2027-01-01: the page itself could not be read, so it still
# has to be checked (docs/azure-move.md).
RDS_STRIPED_ENGINES: Final = frozenset({"postgres", "mysql"})
RDS_STRIPED_GIB: Final = 400
RDS_STRIPED_IOPS: Final = 12_000
RDS_STRIPED_MIBPS: Final = 500


@dataclass(frozen=True, slots=True)
class MoveItem:
    kind: StrEnum
    # The ID in the file, or that of what holds several databases. Two items of one kind can then
    # have the same ID: `resources` tells them apart.
    id: str
    region: str
    resources: tuple[str, ...]
    target: str | None  # instance type, database class or volume type
    count: int
    multi_az: bool
    currency: str | None
    today: Decimal | None  # last month, in `currency`
    today_usd: Decimal | None
    aws_on_demand: Decimal | None
    aws_savings_plan: Decimal | None  # servers only
    reasons: tuple[StrEnum, ...]  # empty exactly when the item is compared
    notes: tuple[StrEnum, ...]
    confidence: Confidence


@dataclass(frozen=True, slots=True)
class CurrencyTotal:
    """`total` = `compared` + `not_compared` + `not_analysed`, to the cent."""

    currency: str
    total: Decimal
    compared: Decimal
    not_compared: Decimal
    not_analysed: Decimal
    compared_share: Decimal | None  # of the analysed cost. None without any


@dataclass(frozen=True, slots=True)
class NotAnalysed:
    currency: str
    category: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class Comparison:
    """The compared items only. A saving below zero means that AWS costs more."""

    items: int
    today_usd: Decimal | None
    low_confidence_usd: Decimal | None  # the part of it with an unsure AWS price
    aws_on_demand: Decimal | None
    aws_savings_plan: Decimal | None  # with everything else on demand
    saving_on_demand: Decimal | None
    saving_savings_plan: Decimal | None
    no_saving: StrEnum | None


@dataclass(slots=True)
class RawItem:
    """An item before its cost of today is known, and before rounding."""

    kind: StrEnum
    id: str
    region: str
    resources: tuple[str, ...]
    billed: frozenset[str]  # those that need a cost of their own
    created: tuple[datetime | None, ...] = ()
    target: str | None = None
    count: int = 1
    multi_az: bool = False
    on_demand: Decimal | None = None
    savings_plan: Decimal | None = None
    reasons: set[str] = field(default_factory=set)
    notes: set[str] = field(default_factory=set)
    low: bool = False
    # Filled from the bill.
    currency: str | None = None
    today: Decimal | None = None
    usd: Decimal | None = None
    seen: set[str] = field(default_factory=set)

    def with_plan(self) -> Decimal | None:
        """The price in a total with Savings Plans, which are for servers only."""
        return self.savings_plan if self.kind in ("servers", "scale_sets") else self.on_demand

    def rounded(self, reasons: type[StrEnum], notes: type[StrEnum]) -> MoveItem:
        """With its codes in the order of the two enums. ValueError for one that is not in them."""
        return MoveItem(
            kind=self.kind,
            id=self.id,
            region=self.region,
            resources=self.resources,
            target=self.target,
            count=self.count,
            multi_az=self.multi_az,
            currency=self.currency,
            today=optional_cents(self.today),
            today_usd=optional_cents(self.usd),
            aws_on_demand=optional_cents(self.on_demand),
            aws_savings_plan=optional_cents(self.savings_plan),
            reasons=tuple(sorted(map(reasons, self.reasons), key=list(reasons).index)),
            notes=tuple(sorted(map(notes, self.notes), key=list(notes).index)),
            confidence=Confidence.LOW if self.low else Confidence.NORMAL,
        )


def optional_cents(value: Decimal | None) -> Decimal | None:
    return None if value is None else cents(value)


def sum_of(amounts: Iterable[Decimal]) -> Decimal:
    return sum(amounts, Decimal(0))


def known_sum(amounts: Sequence[Decimal | None]) -> Decimal | None:
    """None without any amount, and as soon as one is missing."""
    known = [amount for amount in amounts if amount is not None]
    return sum_of(known) if known and len(known) == len(amounts) else None


def volume(
    size_gib: int, iops: int | None, mibps: int | None, shared: bool
) -> tuple[str, int, int] | str:
    """Type, IOPS and MiB/s of the EBS volume for this speed, or the reason why there is none."""
    if size_gib > MAX_VOLUME_GIB:
        return "too_large"
    if iops is None or mibps is None:
        return "performance_unknown"
    iops = max(iops, mibps * IOPS_PER_MIBPS)
    gp3_iops = max(GP3_IOPS, min(GP3_MAX_IOPS, size_gib * GP3_IOPS_PER_GIB))
    # Only io2 can be attached to several servers.
    if not shared and iops <= gp3_iops and mibps <= GP3_MAX_MIBPS:
        return "gp3", iops, mibps
    if iops <= min(IO2_MAX_IOPS, size_gib * IO2_IOPS_PER_GIB) and mibps <= IO2_MAX_MIBPS:
        return "io2", iops, mibps
    return "too_fast"


def rds_speed(engine: str, storage_gib: Decimal) -> tuple[int, int]:
    """IOPS and MiB/s that the price of `Rds.price` includes."""
    if engine in RDS_STRIPED_ENGINES and storage_gib >= RDS_STRIPED_GIB:
        return RDS_STRIPED_IOPS, RDS_STRIPED_MIBPS
    return GP3_IOPS, GP3_MIBPS


class Rds:
    def __init__(self, prices: ServicePrices) -> None:
        self._prices = prices
        self._classes: dict[tuple[str, Deployment], list[Candidate]] = {}

    def price(
        self,
        raw: RawItem,
        engine: tuple[str, str | None],
        vcores: Decimal,
        memory: Decimal,
        storage: Decimal,
        burstable: bool,
    ) -> None:
        """The cheapest class that is large enough, with gp3 storage, or a reason. `engine` is the
        engine and the edition as in the price file. Sizes are vCPU and GiB."""
        deployment = Deployment.MULTI_AZ if raw.multi_az else Deployment.SINGLE_AZ
        prices = self._prices
        key = (engine[0], deployment)
        if key not in self._classes:
            self._classes[key] = sorted(
                candidates(
                    prices.database_classes(),
                    prices.database_size,
                    lambda name: prices.database_on_demand(name, *engine, deployment),
                ),
                key=lambda one: (one.price, one.name),
            )
        classes = self._classes[key]
        cheapest = next(
            (
                one
                for one in classes
                if one.vcpu >= vcores
                and one.memory_gib >= memory
                and (burstable or not one.traits.shared_cpu)
            ),
            None,
        )
        disk = prices.database_storage(engine[0], deployment, "gp3_gb_month")
        if cheapest is None and classes:
            raw.reasons.add("too_large")
        elif cheapest is None or not isinstance(disk, TieredPrice):
            raw.reasons.add("not_priced")
        else:
            raw.target = cheapest.name
            raw.on_demand = cheapest.price * HOURS_PER_MONTH + disk.cost(
                max(storage, Decimal(MIN_DATABASE_GIB))
            )


def check_cost(one: RawItem, month: str | None) -> None:
    """The reasons for which the two sides are not for the same. `month` is that of the bill."""
    # As text, because year 1 has no month before it.
    start = f"{month}-01T00:00:00+00:00"
    if month and any(created and created.isoformat() > start for created in one.created):
        one.reasons.add("created_after_the_month_began")
    if one.today is None or one.today <= 0 or not one.billed <= one.seen:
        one.reasons.add("no_cost")
    if one.on_demand is None or one.usd is None:
        return
    if one.on_demand < one.usd * MIN_REAL_TO_LIST:
        one.reasons.add("price_far_below_cost")


def not_analysed(rest: Mapping[tuple[str, str], Decimal]) -> tuple[NotAnalysed, ...]:
    """What is left of the bill, by currency and category: the largest first."""
    return tuple(
        NotAnalysed(currency, category, cents(amount))
        for (currency, category), amount in sorted(
            rest.items(), key=lambda one: (one[0][0], -one[1], one[0][1])
        )
        if amount
    )


def _share(raw: Iterable[RawItem], amount: Callable[[RawItem], Decimal | None]) -> Decimal | None:
    """The compared part of the analysed cost. A refund has no part in it."""
    costs = [(max(amount(one) or Decimal(0), Decimal(0)), not one.reasons) for one in raw]
    whole = sum_of(cost for cost, _ in costs)
    return sum_of(cost for cost, compared in costs if compared) / whole if whole else None


def totals(
    raw: Sequence[RawItem], rest: Mapping[tuple[str, str], Decimal]
) -> tuple[CurrencyTotal, ...]:
    found = []
    currencies = {one.currency for one in raw if one.currency} | {currency for currency, _ in rest}
    for currency in sorted(currencies):
        items = [one for one in raw if one.currency == currency]
        whole = sum_of(one.today or Decimal(0) for one in items)
        compared = cents(sum_of(one.today or Decimal(0) for one in items if not one.reasons))
        analysed = cents(whole)
        total = cents(whole + sum_of(cost for (name, _), cost in rest.items() if name == currency))
        share = _share(items, lambda one: one.today)
        found.append(
            CurrencyTotal(
                currency=currency,
                total=total,
                compared=compared,
                # Differences of rounded figures, so that the three add up to the cent.
                not_compared=analysed - compared,
                not_analysed=total - analysed,
                compared_share=None
                if share is None
                else share.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            )
        )
    return tuple(found)


def too_few_prices(raw: Iterable[RawItem], free: Set[str]) -> bool:
    """Of an estimate. `free` are the reasons of items without a cost worth naming.

    Without a price an item has no cost here, so the share of the cost does not show it. Its AWS
    price shows whether it is a large one."""
    items = [one for one in raw if not one.reasons & free]
    known = [one for one in items if one.usd is not None]
    aws, known_aws = (
        sum_of(one.on_demand or Decimal(0) for one in some) for some in (items, known)
    )
    return len(known) < MIN_PRICED_SHARE * len(items) or known_aws < MIN_PRICED_SHARE * aws


def compare(raw: Sequence[RawItem], gaps: type[StrEnum], too_few: StrEnum | None) -> Comparison:
    """`gaps` has the codes for no saving. `too_few` is the one of an estimate with
    `too_few_prices`, and None otherwise."""
    items = [one for one in raw if not one.reasons]
    today = known_sum([one.usd for one in items])
    on_demand = known_sum([one.on_demand for one in items])
    plan = known_sum([one.with_plan() for one in items])
    share = _share(raw, lambda one: one.usd)
    gap = None
    if not items:
        gap = gaps("nothing_compared")
    elif any(one.today is not None and one.usd is None for one in raw):
        gap = gaps("no_usd")
    elif too_few:
        gap = too_few
    elif share is None or share < MIN_PRICED_SHARE:
        gap = gaps("share_too_small")

    def saving(aws: Decimal | None) -> Decimal | None:
        return None if gap or today is None or aws is None else cents(today) - cents(aws)

    return Comparison(
        items=len(items),
        today_usd=optional_cents(today),
        low_confidence_usd=None
        if today is None
        else cents(sum_of(one.usd or Decimal(0) for one in items if one.low)),
        aws_on_demand=optional_cents(on_demand),
        aws_savings_plan=optional_cents(plan),
        saving_on_demand=saving(on_demand),
        saving_savings_plan=saving(plan),
        no_saving=gap,
    )
