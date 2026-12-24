"""What each server, disk, database and bucket costs a month, from the bill or from list prices.

Cost Explorer gives a total per Region and usage type, never per resource. Each total is split over
the resources that match it, so one resource's cost is always an estimate. What matches nothing is
kept as `Unmatched`: the parts can never add up to more than the bill. Rules and known limits:
docs/aws-cost-optimisation.md.

Amounts here are exact. Round once, where they are shown.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from typing import Final

from migrateiq.core.aws_inventory import (
    AwsInventory,
    AwsServer,
    Cost,
    Database,
    Disk,
    LoadBalancer,
    NatGateway,
    Usage,
    summarise,
)
from migrateiq.core.aws_usage import LOAD_BALANCING, TRANSFER, transfer_kind, usage_group
from migrateiq.core.service_prices import (
    S3_USAGE,
    USAGE_PREFIX,
    Deployment,
    ServicePrices,
    TieredPrice,
)
from migrateiq.core.sizing import HOURS_PER_MONTH

ZERO = Decimal(0)
ONE = Decimal(1)
_STEP = Decimal("1e-10")  # the last digit of the bill
_GIB = Decimal(2**30)
_ABOVE_LIST = Decimal("1.0001")  # more than rounding: something dearer is in the same line

# What the price of an EBS gp3 volume includes. An RDS gp3 volume never includes less.
GP3_IOPS: Final = 3_000
GP3_MIBPS: Final = 125
# Two amounts of the bill, the inventory or the price list that should be equal may differ by 2 %.
# A total below this share of its list price was partly paid for by a commitment, or has a private
# price. The file does not say which, so no saving is claimed on it.
NEARLY: Final = Decimal("0.98")

# When the bill has less than this share of what the disks of a type need for a month, some are new
# or have grown, and it is not what they cost now. The same for a disk or database that existed for
# less than this share of the month. Down to it, that cost is at most about a fifth too low.
MIN_BILLED_SHARE: Final = Decimal("0.8")

CPU_HOURS: Final = 336  # the two weeks of `Usage.hours`
# One full week, so that weekdays and a weekend have been seen.
MIN_HISTORY_HOURS: Final = 168

RUNNING = frozenset({"pending", "running"})
EC2_PLANS = frozenset({"Compute", "EC2Instance"})

# ---------------------------------------------------------------------------
# Cost Explorer's names. NOT YET SEEN IN A REAL FILE: this is the one place to correct them.
# A name that is not here is counted as unmatched, never guessed.
# ---------------------------------------------------------------------------

_EC2_SERVICES = ("Amazon Elastic Compute Cloud - Compute", "EC2 - Other")
_RDS_SERVICES = ("Amazon Relational Database Service",)
_S3_SERVICES = ("Amazon Simple Storage Service", "Amazon S3 Glacier Deep Archive")
# The service matters: EMR also has BoxUsage, DocumentDB InstanceUsage and ECR TimedStorage.
_SERVICES = {
    **dict.fromkeys(_EC2_SERVICES, "ec2"),
    **dict.fromkeys(_RDS_SERVICES, "rds"),
    **dict.fromkeys(_S3_SERVICES, "s3"),
}
_PLAN_FEE_SERVICE = "Savings Plans for "  # the start of the name; the part of a plan not used
_FEE = "fee"

# Usage types that end in ":<instance type>" or ":<class>", in hours. The value is the pool.
_HOURLY = {
    ("ec2", "BoxUsage"): "default",
    ("ec2", "DedicatedUsage"): "dedicated",
    ("ec2", "SpotUsage"): "spot",
    ("ec2", "HeavyUsage"): _FEE,  # amortized: the hours of a reservation that nothing used
    ("rds", "InstanceUsage"): Deployment.SINGLE_AZ,
    ("rds", "Multi-AZUsage"): Deployment.MULTI_AZ,
    ("rds", "MirrorUsage"): Deployment.MULTI_AZ,  # SQL Server
    ("rds", "Multi-AZClusterUsage"): Deployment.CLUSTER,
    ("rds", "InstanceUsageIOOptimized"): Deployment.IO_OPTIMIZED,
    ("rds", "HeavyUsage"): _FEE,
}
_DATABASE_VOLUMES = {
    "GP2-Storage": "gp2_gb_month",
    "GP3-Storage": "gp3_gb_month",
    "PIOPS-Storage": "io1_gb_month",
    "PIOPS": "io1_iops_month",
    "PIOPS-Storage-IO2": "io2_gb_month",
    "IO2-PIOPS": "io2_iops_month",
    "StorageUsage": "standard_gb_month",
}
# Everything else: the item, and how many of our units one billed unit is.
_UNITS: Mapping[tuple[str, str], tuple[str, int]] = {
    ("ec2", "EBS:VolumeUsage.gp2"): ("gp2_gb_month", 1),
    ("ec2", "EBS:VolumeUsage.gp3"): ("gp3_gb_month", 1),
    ("ec2", "EBS:VolumeP-IOPS.gp3"): ("gp3_iops_month", 1),
    ("ec2", "EBS:VolumeP-Throughput.gp3"): ("gp3_mibps_month", 1024),  # billed per GiBps
    ("ec2", "EBS:VolumeUsage.piops"): ("io1_gb_month", 1),
    ("ec2", "EBS:VolumeP-IOPS.piops"): ("io1_iops_month", 1),
    ("ec2", "EBS:VolumeUsage.io2"): ("io2_gb_month", 1),
    ("ec2", "EBS:VolumeP-IOPS.io2"): ("io2_iops_month", 1),
    ("ec2", "EBS:VolumeP-IOPS.io2.tier2"): ("io2_iops_month", 1),
    ("ec2", "EBS:VolumeP-IOPS.io2.tier3"): ("io2_iops_month", 1),
    ("ec2", "EBS:VolumeUsage.st1"): ("st1_gb_month", 1),
    ("ec2", "EBS:VolumeUsage.sc1"): ("sc1_gb_month", 1),
    ("ec2", "EBS:VolumeUsage"): ("standard_gb_month", 1),
    ("rds", "Aurora:StorageUsage"): ("aurora storage_gb_month", 1),
    ("rds", "Aurora:IO-OptimizedStorageUsage"): ("aurora io_optimized_storage_gb_month", 1),
    **{
        ("rds", f"RDS:{prefix}{usage}"): (f"{deployment} {item}", 1)
        for prefix, deployment in (
            ("", "single"),
            ("Multi-AZ-", "multi"),
            ("Mirror-", "mirror"),
            ("Multi-AZCluster-", "cluster"),
        )
        for usage, item in _DATABASE_VOLUMES.items()
    },
    **{("s3", usage): (usage, 1) for usage in S3_USAGE.values()},
}
# How server hours were paid for. A name that is not here is "unknown": never a saving, and never
# proof that a reservation or plan is in use.
_PURCHASES = {
    "On Demand Instances": "on_demand",
    "Savings Plans": "plan",
    "Standard Reserved Instances": "reserved",
    "Convertible Reserved Instances": "reserved",
}


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


class Basis(StrEnum):
    BILL = "bill"
    LIST = "list"  # "Estimated from AWS list prices, not your bill"


class Reason(StrEnum):
    """Why a part of the bill belongs to no resource."""

    OTHER_SERVICE = "other_service"  # cost shown, savings not analysed
    UNKNOWN_USAGE = "unknown_usage"  # not in the tables above, such as snapshots or requests
    # Load balancers, NAT gateways, addresses, snapshots and EFS: only what looks unused is judged.
    ONLY_UNUSED = "checked_only_for_what_is_not_used"
    TO_INTERNET = "data_transfer_to_the_internet"
    TO_REGIONS = "data_transfer_to_other_regions"
    BETWEEN_ZONES = "data_transfer_between_zones"
    COMMITMENT_FEE = "commitment_fee"  # the unused part of a commitment
    NO_RESOURCE = "no_resource"  # deleted, stopped or restarted since, or in an unread Region
    CANNOT_SPLIT = "cannot_split"  # the resources differ and the file cannot tell them apart


class Limit(StrEnum):
    """What a reader of the figures has to be told."""

    LIST_PRICES = "estimated_from_list_prices"
    SHARED_COMMITMENTS = "shared_commitments_not_visible"
    DISCOUNTS_MISSING = "discounts_not_in_the_costs"
    BILL_RESTATED = "bill_changed_while_it_was_read"
    PAYMENTS_MISSING = "how_servers_were_paid_for_is_not_known"
    # A saving on size or type may also be on hours that such a commitment pays for.
    COMMITMENTS_UNREAD = "commitments_not_read_so_none_is_suggested_and_savings_may_be_too_high"
    MONTHLY_TOTALS = "monthly_totals_do_not_show_the_hours_of_use"
    HOURS_SHARED = "hours_of_part_time_servers_of_one_type_are_shared_out"
    NEW_FOR_OLD = "a_new_resource_may_have_replaced_a_deleted_one"
    SAME_DISCOUNT = "savings_assume_the_new_type_gets_the_same_discount"
    # New since the billed month. What they cost, and whether they get a discount, is not known.
    UNBILLED_SERVERS = "some_servers_have_no_cost_in_the_bill"
    NEW_STORAGE = "some_disks_or_databases_have_no_full_month_in_the_bill"
    PLAN_NEARLY_USED = "a_savings_plan_up_to_2_percent_unused_counts_as_used_up"


@dataclass(frozen=True, slots=True)
class Unmatched:
    region: str
    service: str
    reason: Reason
    amount: Decimal


@dataclass(frozen=True, slots=True)
class ComputeCost:
    """The instance hours of one server or database."""

    total: Decimal
    # The part paid on demand that no commitment we know of may already pay for. Only this part
    # can be saved. Where the bill leaves its price open, this is the lowest it can be, so it can be
    # less than the on-demand part of `total`.
    on_demand: Decimal
    # The same two groups as shares of the hours. The rest is reserved or not known.
    on_demand_share: Decimal
    plan_share: Decimal
    hours: Decimal
    # A server: it ran through the whole month. A database, or a server without a bill: its CPU data
    # show that it runs all the time. Only then may a commitment be bought for it.
    steady: bool
    # The bill has the hours, or those that a commitment covered, only for several servers together,
    # and they need not be alike.
    hours_shared: bool = False
    # It may not have run all these hours: they can be those of a deleted one of the same type.
    hours_unclear: bool = False
    # A commitment may pay for this server from now on, or for a part of it, but nobody can tell:
    # one is not used up, or the bill does not say how the server was paid for.
    may_be_covered: bool = False
    # Servers only: the least that is paid for one hour on demand. None when the bill has no hour
    # that can be one.
    hourly: Decimal | None = None
    # The most it can be, when the discount belongs to something else in the same line.
    hourly_most: Decimal | None = None


@dataclass(frozen=True, slots=True)
class DatabaseCost:
    compute: ComputeCost | None
    storage: Decimal | None


@dataclass(frozen=True, slots=True)
class AwsCosts:
    """`servers`, `disks`, `databases` and `buckets` follow the order of the inventory. None is
    "not priced" or "not in the bill", never zero."""

    basis: Basis
    month_hours: Decimal
    # The whole bill before credits, refunds and taxes. None without a bill.
    bill: Decimal | None
    # On their own line, as AWS signs them. Never taken off the costs.
    credits: Decimal | None
    servers: tuple[ComputeCost | None, ...]
    disks: tuple[Decimal | None, ...]
    # The bill does not have a normal month of the disk, so its amount is not what it costs now.
    disks_new: tuple[bool, ...]
    databases: tuple[DatabaseCost, ...]
    # One amount for each entry of the bucket's `storage`.
    buckets: tuple[tuple[Decimal | None, ...], ...]
    unmatched: tuple[Unmatched, ...]
    # Every Savings Plan of the customer covers all EC2 types, so it follows a server that changes.
    flexible_plans: bool
    # USD of Savings Plans in the month that no server running now uses, at the plan's own rates.
    unused_plans: Decimal
    # The same when it is so small that it can be rounding. Then `unused_plans` is zero.
    plans_nearly_used: Decimal
    limits: tuple[Limit, ...]

    @property
    def matched(self) -> Decimal:
        """The sum of all resources."""
        parts: list[Decimal | None] = [s.total for s in self.servers if s]
        parts += self.disks
        for database in self.databases:
            parts += (database.compute.total if database.compute else None, database.storage)
        for bucket in self.buckets:
            parts += bucket
        return sum((part for part in parts if part is not None), ZERO)


# ---------------------------------------------------------------------------
# What each resource uses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Claim:
    """One resource's use of one item. Claims with the same `price` pay the same per unit."""

    slot: tuple[Hashable, ...]
    quantity: Decimal | None
    listed: Decimal | None  # at list price for the whole month
    price: Hashable = None


type _Key = tuple[str, ...]
type _Claims = dict[_Key, list[_Claim]]


def family(name: str) -> str:
    """`t3` of `t3.medium`, `db.m5` of `db.m5.large`."""
    return name.rpartition(".")[0]


def is_aurora(engine: str) -> bool:
    return engine.startswith("aurora")


def disk_items(kind: str, size: int, iops: int | None, mibps: int | None) -> dict[str, int | None]:
    """Billed units of one EBS volume by item. None is a value the file does not have."""
    items: dict[str, int | None] = {f"{kind}_gb_month": size}
    if kind in ("io1", "io2"):
        items[f"{kind}_iops_month"] = iops
    elif kind == "gp3":
        items["gp3_iops_month"] = None if iops is None else max(iops - GP3_IOPS, 0)
        items["gp3_mibps_month"] = None if mibps is None else max(mibps - GP3_MIBPS, 0)
    return {item: quantity for item, quantity in items.items() if quantity != 0}


def list_disk(prices: ServicePrices, items: Mapping[str, int | None]) -> Decimal | None:
    """One volume for a month at list price. None when one item has no price or quantity."""
    total = ZERO
    for item, quantity in items.items():
        price = prices.disk(item)
        if price is None or quantity is None:
            return None
        total += price.cost(Decimal(quantity))
    return total


def deployments(inventory: AwsInventory) -> tuple[Deployment | None, ...]:
    """How each database is billed. None: its hours are in the price of its Multi-AZ cluster, or
    it is a cluster whose instances are billed one by one."""
    clusters = {(d.region, d.id): d for d in inventory.databases if d.kind == "cluster"}
    found: list[Deployment | None] = []
    for database in inventory.databases:
        cluster = clusters.get((database.region, database.cluster_id or ""))
        if is_aurora(database.engine):
            storage = (cluster or database).storage_type
            optimised = storage == "aurora-iopt1"
            found.append(Deployment.IO_OPTIMIZED if optimised else Deployment.SINGLE_AZ)
        elif database.kind == "cluster":
            found.append(Deployment.CLUSTER if database.class_name else None)
        elif database.cluster_id is not None:
            found.append(None)
        else:
            found.append(Deployment.MULTI_AZ if database.multi_az else Deployment.SINGLE_AZ)
    return tuple(found)


def billed_share(one: Disk | Database | LoadBalancer | NatGateway, cost: Cost) -> Decimal:
    """The largest part of the billed month in which it can have existed. All of it when there is no
    bill, or when the file does not say when it was created."""
    if one.created_at is None or cost.month is None or not cost.lines:
        return ONE
    start, end = _month(cost.month)
    return _hours(max(one.created_at, start), end) / _hours(start, end)


def _new_servers(inventory: AwsInventory) -> set[tuple[str, str]]:
    """Servers that were made after the billed month: last started after it, and with no older disk.

    One whose disks were all replaced looks new too. It then has no cost, so nothing is claimed for
    it. The other way round is not sound: an old disk can be attached to a new server."""
    cost = inventory.cost
    disks: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    for disk in inventory.disks:
        for server in disk.attached_to:
            disks[disk.region, server].append(billed_share(disk, cost))
    return {
        (one.region, one.id)
        for one in inventory.servers
        if is_newer_than_bill(one, cost)
        and (shares := disks.get((one.region, one.id)))
        and not any(shares)
    }


def _add_disks(
    claims: _Claims, disks: Iterable[Disk], prices: Mapping[str, ServicePrices], cost: Cost
) -> None:
    for index, disk in enumerate(disks):
        share = billed_share(disk, cost)
        if not share:
            continue
        items = disk_items(disk.type, disk.size_gib, disk.iops, disk.throughput_mibps)
        for item, quantity in items.items():
            region = prices.get(disk.region)
            listed = list_disk(region, {item: quantity}) if region else None
            number = None if quantity is None else quantity * share
            listed = None if listed is None else listed * share
            claims["ec2", disk.region, item].append(_Claim(("disk", index), number, listed))


def _database_storage(database: Database, deployment: Deployment) -> dict[str, float | None]:
    if is_aurora(database.engine):
        # Billed on the cluster. Its size there is the volume in use.
        return {"storage_gb_month": database.storage_gib} if database.kind == "cluster" else {}
    kind = database.storage_type or ""
    items: dict[str, float | None] = {f"{kind}_gb_month": database.storage_gib}
    if kind in ("io1", "io2"):
        items[f"{kind}_iops_month"] = database.iops
    return items


def _database_usage(inventory: AwsInventory) -> list[Usage | None]:
    """The CPU data of each database. A cluster has those of its instances."""
    members: dict[tuple[str, str | None], Usage] = {}
    for one in inventory.databases:
        if one.cpu and one.cluster_id:
            key = (one.region, one.cluster_id)
            members[key] = max(members.get(key, one.cpu), one.cpu, key=lambda usage: usage.hours)
    return [one.cpu or members.get((one.region, one.id)) for one in inventory.databases]


def _add_databases(
    claims: _Claims,
    inventory: AwsInventory,
    prices: Mapping[str, ServicePrices],
    month: Decimal,
) -> None:
    usage = _database_usage(inventory)
    for index, (one, deployment) in enumerate(
        zip(inventory.databases, deployments(inventory), strict=True)
    ):
        share = billed_share(one, inventory.cost)
        if deployment is None or not share:
            continue
        region = prices.get(one.region)
        if one.class_name is not None and one.status != "stopped":
            hourly = (
                region.database_on_demand(one.class_name, one.engine, one.licence, deployment)
                if region
                else None
            )
            # The bill can also have the hours of a deleted one.
            hours = month * share * (_running_share(usage[index]) or ONE)
            claims["rds", one.region, one.class_name, deployment].append(
                _Claim(
                    ("compute", index),
                    hours,
                    None if hourly is None else hourly * hours,
                    (one.engine, one.licence),
                )
            )
        for item, quantity in _database_storage(one, deployment).items():
            price = region.database_storage(one.engine, deployment, item) if region else None
            number = None if quantity is None else Decimal(str(quantity))
            priced = isinstance(price, TieredPrice) and number is not None
            listed = price.cost(number) * share if priced else None
            number = None if number is None else number * share
            if is_aurora(one.engine):
                optimised = "io_optimized_" if deployment is Deployment.IO_OPTIMIZED else ""
                name = f"aurora {optimised}{item}"
            elif one.engine.startswith("sqlserver-") and deployment is Deployment.MULTI_AZ:
                name = f"mirror {item}"
            else:
                name = f"{deployment} {item}"
            claims["rds", one.region, name].append(_Claim(("storage", index), number, listed))


def _add_buckets(
    claims: _Claims, inventory: AwsInventory, prices: Mapping[str, ServicePrices]
) -> None:
    pools: dict[tuple[str, str], list[tuple[int, int, str, Decimal]]] = defaultdict(list)
    for index, bucket in enumerate(inventory.buckets):
        for position, stored in enumerate(bucket.storage):
            usage = S3_USAGE.get(stored.class_name)
            if usage is not None and bucket.region is not None:
                size = Decimal(stored.size_bytes) / _GIB
                pools[bucket.region, usage].append((index, position, stored.class_name, size))
    for (region, usage), entries in pools.items():
        # The tiers count the account's total in the Region, so its cost is shared by size.
        total = sum((size for *_, size in entries), ZERO)
        found = prices.get(region)
        price = found.bucket_storage(entries[0][2]) if found else None
        whole = price.cost(total) if price else None
        for index, position, _, size in entries:
            listed = None if whole is None else whole * size / total if total else ZERO
            claims["s3", region, usage].append(_Claim(("bucket", index, position), size, listed))


# ---------------------------------------------------------------------------
# The bill
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Pool:
    """Everything billed for one key."""

    service: str
    amount: Decimal = ZERO  # what the customer pays
    amortized: Decimal = ZERO  # the same before discounts, to compare with list prices
    usage: Decimal = ZERO

    def add(self, amount: Decimal, amortized: Decimal, usage: Decimal) -> None:
        self.amount += amount
        self.amortized += amortized
        self.usage += usage


@dataclass(slots=True)
class _Hours:
    """Server hours of one type and operating system, by how they were paid for."""

    hours: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    gross: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    amount: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    # The least that was paid for the on-demand hours. A discount is known for the whole line only,
    # and all of it may belong to them.
    lowest: Decimal = ZERO
    highest: Decimal = ZERO  # as little of the discount as possible belongs to them

    def add(self, kind: str, hours: Decimal, gross: Decimal, amount: Decimal) -> None:
        self.hours[kind] += hours
        self.gross[kind] += gross
        self.amount[kind] += amount


def _down(amount: Decimal) -> Decimal:
    """Shares are cut, not rounded, so that they never add up to more than the whole."""
    return amount.quantize(_STEP, rounding=ROUND_DOWN)


def _look_up(region: str, service: str, usage_type: str) -> tuple[_Key, int] | None:
    """The pool of a cost line and its factor. None when the tables above do not know it."""
    short = _SERVICES.get(service, "")
    usage = USAGE_PREFIX.sub("", usage_type, count=1)
    if (short, usage) in _UNITS:
        item, factor = _UNITS[short, usage]
        return (short, region, item), factor
    name, _, kind = usage.partition(":")
    pool = _HOURLY.get((short, name))
    if pool == _FEE:
        return (_FEE,), 1
    return ((short, region, kind, pool), 1) if pool and kind else None


def _is_server(key: _Key) -> bool:
    return key[0] == "ec2" and len(key) == 4


def _split(pool: _Pool, claims: Sequence[_Claim]) -> list[Decimal] | None:
    """The amount of each claim. When less is in use now than was billed, the rest is left over.
    No claim gets more than its list price: a dearer engine that is gone may be in the same line.
    None when it cannot be split without guessing."""
    if pool.amount < 0 or pool.usage <= 0 or any(claim.quantity is None for claim in claims):
        return None
    quantities = [claim.quantity or ZERO for claim in claims]
    in_use = sum(quantities, ZERO)
    if in_use <= 0:  # only empty buckets
        return quantities
    weights = quantities
    if len({claim.price for claim in claims}) > 1:
        if any(claim.listed is None for claim in claims):
            return None
        weights = [claim.listed or ZERO for claim in claims]
    matched = pool.amount * min(ONE, in_use / pool.usage)
    whole = sum(weights, ZERO)
    paid = min(ONE, pool.amount / pool.amortized) if pool.amortized > 0 else ONE
    most = paid * min(ONE, pool.usage / in_use)
    shares = [matched * weight / whole for weight in weights]
    return [
        _down(share if claim.listed is None else min(share, claim.listed * most))
        for claim, share in zip(claims, shares, strict=True)
    ]


def _against_list(pool: _Pool, claims: Sequence[_Claim]) -> Decimal | None:
    """What was paid before discounts, as a share of the list price of what runs now."""
    quantity = sum((claim.quantity or ZERO for claim in claims), ZERO)
    listed = sum((claim.listed or ZERO for claim in claims), ZERO)
    if not quantity or not listed or pool.usage <= 0:
        return None
    if any(claim.listed is None for claim in claims):
        return None
    return pool.amortized * quantity / (pool.usage * listed)


def size_units(name: str) -> int | None:
    """AWS's normalised size of `m5.xlarge`, times four. A reservation covers other sizes of its
    family by these units. None for sizes without one, such as metal."""
    size = name.rpartition(".")[2]
    small = {"nano": 1, "micro": 2, "small": 4, "medium": 8, "large": 16, "xlarge": 32}
    if size in small:
        return small[size]
    count = size.removesuffix("xlarge")
    return 32 * int(count) if count != size and count.isascii() and count.isdigit() else None


def _month(month: str) -> tuple[datetime, datetime]:
    year, number = map(int, month.split("-"))
    after = (year + 1, 1) if number == 12 else (year, number + 1)
    return datetime(year, number, 1, tzinfo=UTC), datetime(*after, 1, tzinfo=UTC)


def _hours(start: datetime, end: datetime) -> Decimal:
    return max(Decimal(int((end - start).total_seconds())) / 3600, ZERO)


def _server_pool(server: AwsServer) -> str:
    return server.tenancy if server.lifecycle == "on-demand" else server.lifecycle


def _running_share(usage: Usage | None) -> Decimal | None:
    """The part of the last two weeks with CPU data, which AWS has only while a machine runs."""
    if usage is None:
        return None
    share = Decimal(usage.hours) / CPU_HOURS
    return ONE if share >= NEARLY else share


def is_newer_than_bill(server: AwsServer, cost: Cost) -> bool:
    """Its last start is after the billed month, so it can be missing in the bill."""
    return cost.month is not None and server.launched_at >= _month(cost.month)[1]


def running_share(server: AwsServer, now: datetime) -> Decimal | None:
    """The part of the time the server runs at present. None when nobody can tell.

    It was never off since its last start, so from two weeks on it counts as always on. When all its
    CPU data are from after that start, it may be new, and one full week is enough. Data from before
    the start, or gaps, show that it is switched off and on.
    """
    up = _hours(server.launched_at, now)
    if up >= CPU_HOURS:
        return ONE
    if server.cpu is None:
        return None
    seen = server.cpu.hours
    if up * NEARLY - 1 <= seen <= up + 1:
        return ONE if up >= MIN_HISTORY_HOURS else None
    return _running_share(server.cpu)


def _part(available: Decimal, wanted: Decimal) -> Decimal:
    """The share of what is wanted that there is."""
    return min(ONE, max(available, ZERO) / wanted) if wanted else ZERO


def _server_costs(
    paid: _Hours, servers: Sequence[AwsServer], start: datetime, end: datetime, now: datetime
) -> tuple[list[ComputeCost | None], Decimal]:
    """Give each server the hours it surely ran: those since its last start. One started after the
    month gets as much of what is left as it runs now. When nobody can tell how much that is, it can
    have the rest, but it need not have run then. What no server can have run is left over.

    Hours of servers that are gone are taken from the on-demand ones first: a commitment that paid
    for them pays for the others now. Also returns the share of the commitments still in use. When
    there are hours of deleted servers, only servers that surely ran are proof of that: a part-time
    one leaves the commitment of a deleted one free while it is off.
    """
    month = _hours(start, end)
    billed = sum(paid.hours.values(), ZERO)
    certain = [_hours(max(server.launched_at, start), end) for server in servers]
    known = sum(certain, ZERO)
    # CPU data are newer than the month, so they say nothing about a server started within it.
    late = [server.launched_at >= end for server in servers]
    runs = [running_share(server, now) for server in servers]
    shown = [
        _running_share(server.cpu) if one is None else one
        for server, one in zip(servers, runs, strict=True)
    ]
    seen = [
        month * (one or ZERO) if after else ZERO for one, after in zip(shown, late, strict=True)
    ]
    unclear = [after and one is None for one, after in zip(shown, late, strict=True)]
    share = _part(billed - known, sum(seen, ZERO))
    rest = _part(billed - known - sum(seen, ZERO), month * sum(unclear))
    scale = _part(billed, known)
    ran = [
        sure * scale + hours * share + (month * rest if doubt else ZERO)
        for sure, hours, doubt in zip(certain, seen, unclear, strict=True)
    ]
    guessed = 0 < share < NEARLY and sum(hours > 0 for hours in seen) > 1
    live = min(sum(ran, ZERO), billed)
    on_demand = paid.hours["on_demand"]
    committed = billed - on_demand
    clear = sum((hours for hours, doubt in zip(ran, unclear, strict=True) if not doubt), ZERO)
    proof = live if clear >= billed * NEARLY else min(known, billed)
    if live <= 0:
        return [None] * len(servers), ZERO
    kept = min(ONE, live / committed) if committed else ZERO
    left = max(live - committed, ZERO)
    left_share = left / on_demand if on_demand else ZERO
    # A commitment may cover the one that runs at night, and not those that run by day.
    uneven = committed > 0 and left > 0 and len(servers) > 1 and min(certain) < month
    unknown = paid.hours["unknown"]
    hourly = paid.lowest / on_demand if on_demand else None
    if unknown and hourly is None:
        hourly = paid.amount["unknown"] / unknown
    amount = paid.amount["on_demand"] * left_share
    amount += (sum(paid.amount.values(), ZERO) - paid.amount["on_demand"]) * kept
    costs = [
        ComputeCost(
            total=_down(amount * hours / live),
            on_demand=_down(min(paid.lowest * left_share, amount) * hours / live),
            on_demand_share=left / live,
            plan_share=paid.hours["plan"] * kept / live,
            hours=hours,
            # Started again after the month, with enough hours in the bill for all of the month.
            steady=(after and one == 1 and share >= NEARLY)
            or (sure == month and known * NEARLY <= billed),
            hours_shared=uneven or (guessed and after),
            hours_unclear=doubt,
            may_be_covered=not on_demand and unknown > 0,
            hourly=hourly,
            hourly_most=paid.highest / on_demand if on_demand else None,
        )
        if hours
        else None
        for sure, hours, one, after, doubt in zip(certain, ran, runs, late, unclear, strict=True)
    ]
    return costs, min(ONE, proof / committed) if committed else ZERO


_TRANSFER: Final[Mapping[str, Reason]] = {
    "internet": Reason.TO_INTERNET,
    "regions": Reason.TO_REGIONS,
    "zones": Reason.BETWEEN_ZONES,
}


class _Bill:
    def __init__(self, inventory: AwsInventory) -> None:
        cost = inventory.cost
        self.inventory = inventory
        # A sum of some net amounts and some others would be neither.
        self.net = all(line.net_amortized is not None for line in cost.lines)
        self.pools: dict[_Key, _Pool] = {}
        self.left: dict[tuple[str, str, Reason], Decimal] = defaultdict(Decimal)
        self.by_usage: dict[tuple[str, str], _Pool] = {}  # EC2 server hours, one per usage type
        # What commitments paid for on servers that still run, by Region and family: plans before
        # discounts, and reservations in unit hours.
        self.plans_in_use: dict[tuple[str | None, str], Decimal] = defaultdict(Decimal)
        self.reserved_in_use: dict[tuple[str | None, str], Decimal] = defaultdict(Decimal)
        for line in cost.lines:
            net = line.net_amortized
            amount = net if self.net and net is not None else line.amortized
            known = _look_up(line.region, line.service, line.usage_type)
            if known is None or known[0] == (_FEE,):
                if known or line.service.startswith(_PLAN_FEE_SERVICE):
                    reason = Reason.COMMITMENT_FEE
                elif line.service in (*_SERVICES, LOAD_BALANCING) and (to := transfer_kind(line)):
                    reason = _TRANSFER[to]
                elif inventory.has_network and usage_group(line) not in (None, TRANSFER):
                    reason = Reason.ONLY_UNUSED
                elif line.service in _SERVICES:
                    reason = Reason.UNKNOWN_USAGE
                else:
                    reason = Reason.OTHER_SERVICE
                self.left[line.region, line.service, reason] += amount
                continue
            key, factor = known
            usage = line.usage * factor
            pool = self.pools.setdefault(key, _Pool(line.service))
            pool.add(amount, line.amortized, usage)
            if _is_server(key):
                one = self.by_usage.setdefault((line.region, line.usage_type), _Pool(line.service))
                one.add(amount, line.amortized, usage)

    def leave(self, key: _Key, amount: Decimal, reason: Reason) -> None:
        if amount:
            self.left[key[1], self.pools[key].service, reason] += amount

    def split(self, claims: _Claims) -> dict[tuple[Hashable, ...], Decimal]:
        """Everything but servers. Returns the amount of each slot."""
        parts: dict[tuple[Hashable, ...], Decimal] = defaultdict(Decimal)
        for key, pool in self.pools.items():
            if _is_server(key):
                continue
            found = claims.get(key, [])
            shares = _split(pool, found)
            if shares is None:
                reason = Reason.CANNOT_SPLIT if found else Reason.NO_RESOURCE
                self.leave(key, pool.amount, reason)
                continue
            for claim, share in zip(found, shares, strict=True):
                parts[claim.slot] += share
            self.leave(key, pool.amount - sum(shares, ZERO), Reason.NO_RESOURCE)
        return parts

    def new_disks(self, claims: _Claims) -> list[bool]:
        """There for too little of the month, or of a type of which the bill has far too little. A
        file of version 1 has no dates, so there the second is the only sign."""
        few = {
            key
            for key, found in claims.items()
            if (self.pools[key].usage if key in self.pools else ZERO)
            < sum((claim.quantity or ZERO for claim in found), ZERO) * MIN_BILLED_SHARE
        }
        return [
            billed_share(disk, self.inventory.cost) < MIN_BILLED_SHARE
            or ("ec2", disk.region, f"{disk.type}_gb_month") in few
            for disk in self.inventory.disks
        ]

    def servers(self, prices: Mapping[str, ServicePrices]) -> list[ComputeCost | None]:
        inventory = self.inventory
        start, end = _month(inventory.cost.month or "")
        wanted: dict[_Key, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        new = _new_servers(inventory)
        for index, server in enumerate(inventory.servers):
            if server.state in RUNNING and (server.region, server.id) not in new:
                key = ("ec2", server.region, server.type, _server_pool(server))
                wanted[key][server.operation].append(index)
        paid = self._paid(wanted, prices)
        found: list[ComputeCost | None] = [None] * len(inventory.servers)
        matched: dict[_Key, Decimal] = defaultdict(Decimal)
        for key, operations in wanted.items():
            for operation, indexes in operations.items():
                if (key, operation) not in paid:
                    continue
                servers = [inventory.servers[index] for index in indexes]
                hours = paid[key, operation]
                costs, in_use = _server_costs(hours, servers, start, end, inventory.collected_at)
                self.plans_in_use[key[1], family(key[2])] += hours.gross["plan"] * in_use
                if key[3] != "spot":
                    units = hours.hours["reserved"] * (size_units(key[2]) or 0)
                    self.reserved_in_use[key[1], family(key[2])] += units * in_use
                for index, one in zip(indexes, costs, strict=True):
                    found[index] = one
                    matched[key] += one.total if one else ZERO
        for key, pool in self.pools.items():
            if _is_server(key):
                guess = key in wanted and not matched[key]
                reason = Reason.CANNOT_SPLIT if guess else Reason.NO_RESOURCE
                self.leave(key, pool.amount - matched[key], reason)
        return found

    def _paid(
        self,
        wanted: Mapping[_Key, Mapping[str, Sequence[int]]],
        prices: Mapping[str, ServicePrices],
    ) -> dict[tuple[_Key, str], _Hours]:
        rows = defaultdict(list)
        for row in self.inventory.cost.servers_by_payment:
            if row.amortized >= 0 and row.usage > 0:
                rows[row.region, row.usage_type].append(row)
        paid: dict[tuple[_Key, str], _Hours] = defaultdict(_Hours)
        _, end = _month(self.inventory.cost.month or "")
        for (region, usage_type), pool in self.by_usage.items():
            known = _look_up(region, pool.service, usage_type)
            if known is None or pool.amount < 0 or pool.usage <= 0:
                continue
            key, _ = known
            parts = rows.get((region, usage_type))
            if parts:
                # The parts are before discounts, and AWS may have restated the month in between.
                whole = max(pool.amortized, sum((part.amortized for part in parts), ZERO))
                discount = max(whole - pool.amount, ZERO)
                on_demand: dict[str, Decimal] = defaultdict(Decimal)
                for part in parts:
                    kind = _PURCHASES.get(part.purchase, "unknown")
                    amount = part.amortized * pool.amount / whole if whole > 0 else ZERO
                    paid[key, part.operation].add(kind, part.usage, part.amortized, amount)
                    if kind == "on_demand":
                        on_demand[part.operation] += part.amortized
                for operation, gross in on_demand.items():
                    paid[key, operation].lowest += max(gross - discount, ZERO)
                    left = max(discount - (whole - gross), ZERO)
                    paid[key, operation].highest += gross - left
            elif len(wanted.get(key, {})) == 1:
                # Without that list the operating system is known only if there is just one.
                operation = next(iter(wanted[key]))
                found = prices.get(region)
                listed = found.ec2_on_demand(key[2], operation) if found else None
                rate = _against_list(pool, [_Claim((), ONE, listed)])
                # Above list price a dearer system that is gone is in the line too. Then nobody
                # knows whose the discount is.
                mixed = rate is not None and rate * NEARLY > 1
                # Without a discount in the line none of its hours has one. But they can all be of
                # the other system when no server of this one ran then.
                there = any(
                    self.inventory.servers[index].launched_at < end
                    for index in wanted[key][operation]
                )
                clear = not mixed or (there and pool.amount >= pool.amortized)
                amount = pool.amount / max(rate, ONE) if rate else pool.amount
                on_demand_only = key[3] == "default" and rate is not None and rate >= NEARLY
                kind = "on_demand" if on_demand_only and clear else "unknown"
                entry = paid[key, operation]
                entry.add(kind, pool.usage, pool.amortized, amount)
                if kind == "on_demand":
                    entry.lowest += amount
                    entry.highest += amount
        return paid


# ---------------------------------------------------------------------------
# Commitments the customer already has
# ---------------------------------------------------------------------------


def _nothing_to_save(cost: ComputeCost) -> ComputeCost:
    return replace(cost, on_demand=ZERO, on_demand_share=ZERO, may_be_covered=True)


def _unused_reservations(inventory: AwsInventory, bill: _Bill) -> set[tuple[str | None, str]]:
    """Families with a reservation that nothing running now uses up, such as one bought after the
    billed month, or one whose servers are gone."""
    bought: dict[tuple[str | None, str], Decimal] = defaultdict(Decimal)
    unclear = set()
    month = _hours(*_month(inventory.cost.month or ""))
    for one in inventory.commitments:
        if one.kind == "reserved_server":
            key, units = (one.region, family(one.description)), size_units(one.description)
            if units is None:
                unclear.add(key)
            bought[key] += month * (units or 0) * (one.count or 1)
    billed: dict[tuple[str | None, str], Decimal] = defaultdict(Decimal)
    for row in inventory.cost.servers_by_payment:
        known = _look_up(row.region, _EC2_SERVICES[0], row.usage_type)
        if _PURCHASES.get(row.purchase) != "reserved" or known is None or not _is_server(known[0]):
            continue
        name, pool = known[0][2:]
        if pool != "spot":
            units = size_units(name)
            if units is None:
                unclear.add((row.region, family(name)))
            billed[row.region, family(name)] += row.usage * (units or 0)
    return unclear | {
        key
        for key in {*bought, *billed}
        if max(bought[key], billed[key]) * NEARLY > bill.reserved_in_use[key]
    }


def _apply_commitments(
    inventory: AwsInventory, costs: list[ComputeCost | None], bill: _Bill
) -> tuple[Decimal, Decimal]:
    """Take out on-demand costs that a commitment newer than the bill, or one that is not fully
    used, may pay for from now on. Returns the unused part of the Savings Plans for the month,
    which can pay for any server that is left. When that is so small that it can be rounding, it is
    the second amount instead."""
    spare = _unused_reservations(inventory, bill)
    plans = [
        one
        for one in inventory.commitments
        if one.kind == "savings_plan" and one.description in EC2_PLANS
    ]
    month = _hours(*_month(inventory.cost.month or ""))
    bought = sum((one.hourly_commitment or ZERO for one in plans), ZERO) * month
    billed = sum(
        (
            row.amortized
            for row in inventory.cost.servers_by_payment
            if row.purchase == "Savings Plans"
        ),
        ZERO,
    )
    whole = max(bought, billed)
    # Where a reservation is free, it pays first and sets the plan free for other servers.
    in_use = sum((used for key, used in bill.plans_in_use.items() if key not in spare), ZERO)
    unused = max(whole - in_use, ZERO)
    rounding = ZERO
    if unused <= whole * (ONE - NEARLY):
        unused, rounding = ZERO, unused
    # An EC2 Instance plan is for one family, and the file does not say which. So any server in its
    # Region may be the one it pays for. The type of a plan of another account is not known at all.
    blocked: set[str | None] = set()
    if unused:
        blocked = {one.region for one in plans if one.description == "EC2Instance"}
        if billed * NEARLY > bought:
            blocked.add(None)

    for index, (server, cost) in enumerate(zip(inventory.servers, costs, strict=True)):
        if cost and (
            (server.region, family(server.type)) in spare or blocked & {None, server.region}
        ):
            costs[index] = _nothing_to_save(cost)
    return unused, rounding


def _database_computes(
    inventory: AwsInventory,
    claims: _Claims,
    parts: Mapping[tuple[Hashable, ...], Decimal | None],
    bill: _Bill | None,
    month: Decimal,
) -> dict[int, ComputeCost]:
    unread = {r.region for r in inventory.regions if "commitments" in r.unread}
    reserved = {
        (one.region, family(one.description))
        for one in inventory.commitments
        if one.kind == "reserved_database"
    }
    plan = any(
        one.kind == "savings_plan" and one.description.startswith("Database")
        for one in inventory.commitments
    )
    usage = _database_usage(inventory)
    computes: dict[int, ComputeCost] = {}
    for key, found in claims.items():
        if key[0] != "rds" or len(key) != 4:
            continue
        pool = bill.pools.get(key) if bill else None
        rate = _against_list(pool, found) if pool else None
        billed = _part(pool.usage, sum((c.quantity or ZERO for c in found), ZERO)) if pool else ONE
        doubt = (
            plan
            or (key[1], family(key[2])) in reserved
            # A bill shows a commitment in the price; a list price does not.
            or (rate is None or rate < NEARLY if pool else key[1] in unread)
        )
        lowest: dict[Hashable, Decimal] = defaultdict(lambda: ONE)
        # With too few hours for all, one is new and its hours are not in the bill. Each gets fewer
        # than it runs now, so a saving is too low at most. But with a second engine, or a dearer
        # one that is gone, all hours can be of the other, and the discount of this one is unknown.
        engines = {claim.price for claim in found}
        dearer = rate is not None and rate > _ABOVE_LIST
        mixed = dearer or (billed < NEARLY and len(engines) > 1)
        unclear = {claim.slot for claim in found if mixed or usage[int(str(claim.slot[1]))] is None}
        by_engine: dict[Hashable, Decimal] = defaultdict(Decimal)
        for claim in found:
            # One that may have run less has less of the discount, and leaves more for the others.
            if claim.slot not in unclear or mixed:
                by_engine[claim.price] += (claim.listed or ZERO) * billed
        if pool and rate and (len(engines) > 1 or dearer):
            # Several engines, or a dearer one that is gone: the whole discount may be on any.
            ratio = min(ONE, pool.amount / pool.amortized) if pool.amortized > 0 else ONE
            discount = max(pool.amortized - pool.amount, ZERO)
            for engine, gross in by_engine.items():
                if ratio and gross:
                    lowest[engine] = min(max(ONE - discount / gross, ZERO) / ratio, ONE)
        for claim in found:
            total = parts.get(claim.slot)
            if total is not None:
                on_demand = _down(total * lowest[claim.price])
                index = int(str(claim.slot[1]))
                runs = claim.quantity or ZERO
                one = ComputeCost(
                    total,
                    on_demand,
                    ONE,
                    ZERO,
                    runs * billed,
                    # Of the time since it was created, when that was within the month.
                    steady=_running_share(usage[index]) == ONE and claim.slot not in unclear,
                    hours_unclear=claim.slot in unclear,
                )
                computes[index] = _nothing_to_save(one) if doubt else one
    return computes


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _list_servers(
    inventory: AwsInventory, prices: Mapping[str, ServicePrices], unread: frozenset[str]
) -> list[ComputeCost | None]:
    """Without a bill nothing says what a commitment pays for, so any that may apply counts."""
    reserved = {
        (one.region, family(one.description))
        for one in inventory.commitments
        if one.kind == "reserved_server"
    }
    any_plan = any(
        one.kind == "savings_plan" and one.description in EC2_PLANS for one in inventory.commitments
    )
    costs: list[ComputeCost | None] = []
    for server in inventory.servers:
        found = prices.get(server.region)
        hourly = found.ec2_on_demand(server.type, server.operation) if found else None
        if hourly is None or server.state not in RUNNING or _server_pool(server) != "default":
            costs.append(None)
            continue
        share = running_share(server, inventory.collected_at)
        hours = HOURS_PER_MONTH * (ONE if share is None else share)
        total = hourly * hours
        cost = ComputeCost(
            total,
            total,
            ONE,
            ZERO,
            hours,
            steady=share == ONE,
            hours_unclear=share is None,
            hourly=hourly,
        )
        doubt = (
            any_plan or server.region in unread or (server.region, family(server.type)) in reserved
        )
        costs.append(_nothing_to_save(cost) if doubt else cost)
    return costs


def compute_costs(inventory: AwsInventory, prices: Mapping[str, ServicePrices]) -> AwsCosts:
    """The cost of every resource. `prices` holds the file of each Region in use, by Region."""
    for region, found in prices.items():
        if found.region != region:
            raise ValueError("the prices are of another Region")
    cost = inventory.cost
    billed = bool(cost.lines)
    unread = frozenset(r.region for r in inventory.regions if "commitments" in r.unread)
    limits = [Limit.SHARED_COMMITMENTS]
    unused_plans = rounding = ZERO
    month = _hours(*_month(cost.month)) if billed and cost.month else HOURS_PER_MONTH

    claims: _Claims = defaultdict(list)
    _add_disks(claims, inventory.disks, prices, cost)
    disks_new = [False] * len(inventory.disks)
    _add_databases(claims, inventory, prices, month)
    _add_buckets(claims, inventory, prices)

    parts: Mapping[tuple[Hashable, ...], Decimal | None]
    bill = _Bill(inventory) if billed else None
    if bill:
        parts = bill.split(claims)
        disks_new = bill.new_disks(claims)
        servers = bill.servers(prices)
        limits += [Limit.MONTHLY_TOTALS, Limit.NEW_FOR_OLD, Limit.SAME_DISCOUNT]
        unused_plans, rounding = _apply_commitments(inventory, servers, bill)
        if rounding:
            limits.append(Limit.PLAN_NEARLY_USED)
        if any(one and one.hours_shared for one in servers):
            limits.append(Limit.HOURS_SHARED)
        if not bill.net and any(a.type.lower().endswith("discount") for a in cost.adjustments):
            limits.append(Limit.DISCOUNTS_MISSING)
        if cost.warnings:
            limits.append(Limit.BILL_RESTATED)
        if any(
            one is None
            and server.state in RUNNING
            and _server_pool(server) == "default"
            and is_newer_than_bill(server, cost)
            for server, one in zip(inventory.servers, servers, strict=True)
        ):
            limits.append(Limit.UNBILLED_SERVERS)
        if any(disks_new) or any(
            billed_share(one, cost) < MIN_BILLED_SHARE for one in inventory.databases
        ):
            limits.append(Limit.NEW_STORAGE)
        if bill.by_usage and not cost.servers_by_payment:
            limits.append(Limit.PAYMENTS_MISSING)
    else:
        limits.append(Limit.LIST_PRICES)
        listed: dict[tuple[Hashable, ...], Decimal | None] = {}
        for found_claims in claims.values():
            for claim in found_claims:
                before = listed.get(claim.slot, ZERO)
                missing = before is None or claim.listed is None
                listed[claim.slot] = None if missing else before + claim.listed
        parts = listed
        servers = _list_servers(inventory, prices, unread)

    if unread:
        limits.append(Limit.COMMITMENTS_UNREAD)
    computes = _database_computes(inventory, claims, parts, bill, month)
    summary = summarise(inventory)
    plans = [
        c for c in inventory.commitments if c.kind == "savings_plan" and c.description in EC2_PLANS
    ]
    return AwsCosts(
        basis=Basis.BILL if billed else Basis.LIST,
        month_hours=month,
        bill=(summary.net_monthly_cost if bill and bill.net else summary.monthly_cost),
        credits=summary.credits,
        servers=tuple(servers),
        disks=tuple(parts.get(("disk", index)) for index in range(len(inventory.disks))),
        disks_new=tuple(disks_new),
        databases=tuple(
            DatabaseCost(computes.get(index), parts.get(("storage", index)))
            for index in range(len(inventory.databases))
        ),
        buckets=tuple(
            tuple(parts.get(("bucket", index, at)) for at in range(len(bucket.storage)))
            for index, bucket in enumerate(inventory.buckets)
        ),
        unmatched=tuple(
            Unmatched(*key, amount)
            for key, amount in sorted(bill.left.items() if bill else ())
            if amount
        ),
        unused_plans=unused_plans,
        plans_nearly_used=rounding,
        flexible_plans=bool(plans) and all(one.description == "Compute" for one in plans),
        limits=tuple(limits),
    )
