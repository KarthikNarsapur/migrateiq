"""What the move of an estate from another cloud to AWS has in common: the item, the totals, the
comparison, and the choice of an EC2 size, an EBS volume and an RDS class. Pure.

A caller makes one `RawItem` for each thing it maps, gives it the AWS price (`price_servers`,
`volume`, `Rds.price`) and the cost of today, and passes all of them to `totals` and `compare`,
inside `localcontext(CONTEXT)` of core/aws_move.py. It has its own enums of codes, for `rounded` and
`compare`: its Reason and Note need every code that is added or returned here as text, its NoSaving
`nothing_compared`, `no_usd` and `share_too_small`. A server has the kind `servers` or `scale_sets`.
core/azure_move.py is the example.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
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
from migrateiq.core.inventory import Server
from migrateiq.core.inventory_checks import Usage
from migrateiq.core.pricing import (
    Architecture,
    InstancePrice,
    InstanceType,
    OsFamily,
    PricingProvider,
)
from migrateiq.core.service_prices import Deployment, Payment, Plan, ServicePrices, TieredPrice
from migrateiq.core.sizing import (
    HOURS_PER_MONTH,
    LICENCE_NOT_PRICED_NOTES,
    OS_UNRECOGNISED_NOTE,
    Confidence,
    ServerSizing,
    SizingOptions,
    SizingStatus,
    size_servers,
)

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
MAX_DATABASE_GIB: Final = 16_384  # RDS, in AWS's price list

# The window of the usage figures, and the share of it from which a server counts as always on.
USAGE_WINDOW: Final = timedelta(days=14)
WINDOW_HOURS: Final = 14 * 24
ALWAYS_ON_SHARE: Final = Decimal("0.95")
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


def gp3_iops(size_gib: int) -> int:
    """The most that one gp3 volume of this size can have."""
    return max(GP3_IOPS, min(GP3_MAX_IOPS, size_gib * GP3_IOPS_PER_GIB))


def volume(
    size_gib: int, iops: int | None, mibps: int | None, shared: bool
) -> tuple[str, int, int] | str:
    """Type, IOPS and MiB/s of the EBS volume for this speed, or the reason why there is none."""
    if size_gib > MAX_VOLUME_GIB:
        return "too_large"
    if iops is None or mibps is None:
        return "performance_unknown"
    iops = max(iops, mibps * IOPS_PER_MIBPS)
    # Only io2 can be attached to several servers.
    if not shared and iops <= gp3_iops(size_gib) and mibps <= GP3_MAX_MIBPS:
        return "gp3", iops, mibps
    if iops <= min(IO2_MAX_IOPS, size_gib * IO2_IOPS_PER_GIB) and mibps <= IO2_MAX_MIBPS:
        return "io2", iops, mibps
    return "too_fast"


class ArmOnly:
    """The Graviton types of a price file."""

    def __init__(self, sizes: PricingProvider) -> None:
        self._sizes = sizes
        self.source, self.region = sizes.source, sizes.region

    def instance_types(self) -> Sequence[InstanceType]:
        types = self._sizes.instance_types()
        return [one for one in types if one.architecture is Architecture.ARM64]

    def instance_price(self, name: str, os_family: OsFamily) -> InstancePrice | None:
        return self._sizes.instance_price(name, os_family)

    def storage_gb_month(self) -> Decimal:
        return self._sizes.storage_gb_month()


def ran_part_time(
    created_at: datetime | None, usage: Iterable[Usage | None], collected_at: datetime
) -> bool:
    """Of a running server. A new one had no chance to run all the time."""
    if created_at is not None and collected_at - created_at < USAGE_WINDOW:
        return False
    hours = max((one.hours for one in usage if one), default=WINDOW_HOURS)
    return hours < ALWAYS_ON_SHARE * WINDOW_HOURS


def _to_size(raw: RawItem, server: Server) -> Server:
    """What `size_servers` gets. The notes of `raw` say what is special about the server."""
    if "full_core_vcpus" in raw.notes:
        server = replace(server, vcpu=server.vcpu * 2)
    # Kubernetes fills a node by what containers reserve, so a low use does not show that a smaller
    # one is enough. And one figure alone is not enough to make a server smaller.
    if "kubernetes_node" in raw.notes or None in (
        server.cpu_utilisation_pct,
        server.memory_utilisation_pct,
    ):
        server = replace(server, cpu_utilisation_pct=None, memory_utilisation_pct=None)
    return server


def _price_server(
    raw: RawItem, server: Server, sizing: ServerSizing, prices: ServicePrices
) -> None:
    if sizing.sized_on_allocated_capacity and "kubernetes_node" not in raw.notes:
        raw.notes.add("sized_on_allocated")
    if "os_licence_not_priced" in sizing.notes:
        raw.notes.add("os_licence_not_priced")
    elif LICENCE_NOT_PRICED_NOTES.intersection(sizing.notes):
        raw.notes.add("database_licence_not_priced")
    if OS_UNRECOGNISED_NOTE in sizing.notes:
        raw.notes.add("os_unknown")
    if sizing.status is not SizingStatus.SIZED or sizing.instance_type is None:
        no_fit = sizing.status is SizingStatus.NO_FIT
        raw.reasons.add("too_large" if no_fit else "not_priced")
        return
    if (sizing.instance_vcpu or 0) < server.vcpu or (
        sizing.instance_memory_gb or Decimal(0)
    ) < Decimal(str(server.memory_gb)):
        raw.notes.add("made_smaller")
    monthly = sizing.compute_on_demand_monthly
    server_price(raw, sizing.instance_type, monthly, sizing.os_family, prices)


def server_price(
    raw: RawItem,
    instance_type: str,
    monthly: Decimal | None,
    os_family: OsFamily,
    prices: ServicePrices,
) -> None:
    """Both prices of `raw.count` servers. `monthly` is one of them, on demand."""
    raw.target = instance_type
    raw.on_demand = None if monthly is None else monthly * raw.count
    operation = "RunInstances:0002" if os_family is OsFamily.WINDOWS else "RunInstances"
    hourly = prices.ec2_savings_plan(instance_type, operation, Plan.COMPUTE, 1, Payment.NO_UPFRONT)
    if hourly is None:
        raw.notes.add("no_savings_plan_price")
    else:
        raw.savings_plan = hourly * HOURS_PER_MONTH * raw.count


def price_servers(
    x86: Sequence[tuple[RawItem, Server]],
    arm: Sequence[tuple[RawItem, Server]],
    prices: ServicePrices,
    sizes: PricingProvider,
) -> None:
    """The size and both prices, or a reason. A server on Arm stays on Graviton."""
    for wanted, provider, graviton in ((x86, sizes, False), (arm, ArmOnly(sizes), True)):
        options = SizingOptions(prefer_graviton=graviton)
        servers = [_to_size(raw, server) for raw, server in wanted]
        report = size_servers(servers, provider, options)
        for (raw, _), server, sizing in zip(wanted, servers, report.results, strict=True):
            _price_server(raw, server, sizing, prices)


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


def _share(
    raw: Iterable[RawItem], amount: Callable[[RawItem], Decimal | None], beside: Decimal
) -> Decimal | None:
    """The compared part of the analysed cost. A refund has no part in it."""
    costs = [(max(amount(one) or Decimal(0), Decimal(0)), not one.reasons) for one in raw]
    whole = sum_of(cost for cost, _ in costs) + max(beside, Decimal(0))
    return sum_of(cost for cost, compared in costs if compared) / whole if whole else None


def totals(
    raw: Sequence[RawItem],
    rest: Mapping[tuple[str, str], Decimal],
    beside: Mapping[str, Decimal] | None = None,
) -> tuple[CurrencyTotal, ...]:
    """`beside` is a part of `rest`, by currency, that belongs to the items but not to one of them.
    The compared share then counts it as not compared."""
    found = []
    currencies = {one.currency for one in raw if one.currency} | {currency for currency, _ in rest}
    for currency in sorted(currencies):
        items = [one for one in raw if one.currency == currency]
        whole = sum_of(one.today or Decimal(0) for one in items)
        compared = cents(sum_of(one.today or Decimal(0) for one in items if not one.reasons))
        analysed = cents(whole)
        total = cents(whole + sum_of(cost for (name, _), cost in rest.items() if name == currency))
        share = _share(items, lambda one: one.today, (beside or {}).get(currency, Decimal(0)))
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


def compare(
    raw: Sequence[RawItem],
    gaps: type[StrEnum],
    too_few: StrEnum | None,
    beside_usd: Decimal | None = Decimal(0),
) -> Comparison:
    """`gaps` has the codes for no saving. `too_few` is the one of an estimate with
    `too_few_prices`, and None otherwise. `beside_usd` is that of `totals`, together,
    and None when a part of it has no USD figure: then there is no saving."""
    items = [one for one in raw if not one.reasons]
    today = known_sum([one.usd for one in items])
    on_demand = known_sum([one.on_demand for one in items])
    plan = known_sum([one.with_plan() for one in items])
    share = _share(raw, lambda one: one.usd, beside_usd or Decimal(0))
    gap = None
    if not items:
        gap = gaps("nothing_compared")
    elif beside_usd is None or any(one.today is not None and one.usd is None for one in raw):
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
