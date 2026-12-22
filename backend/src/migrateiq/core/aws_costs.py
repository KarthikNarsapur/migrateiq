"""What each server, disk, database and bucket costs a month, from the bill or from list prices.

Cost Explorer gives a total per Region and usage type, never per resource. Each total is split over
the resources that match it, so one resource's cost is always an estimate. What matches nothing is
kept as `Unmatched`: the parts can never add up to more than the bill. Rules and known limits:
docs/aws-cost-optimisation.md.

Amounts here are exact. Round once, where they are shown.
"""

from __future__ import annotations

import re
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
    Commitment,
    Database,
    Disk,
    summarise,
)
from migrateiq.core.service_prices import (
    S3_USAGE,
    Deployment,
    Payment,
    Plan,
    ServicePrices,
    TieredPrice,
)
from migrateiq.core.sizing import HOURS_PER_MONTH

ZERO = Decimal(0)
ONE = Decimal(1)
_STEP = Decimal("1e-10")  # the last digit of the bill
_GIB = Decimal(2**30)

GP3_IOPS = 3_000  # included in the price of every EBS gp3 volume, and so is the throughput
GP3_MIBPS = 125
# Two amounts of the bill, the inventory or the price list that should be equal may differ by 2 %.
# A total below this share of its list price was partly paid for by a commitment, or has a private
# price. The file does not say which, so no saving is claimed on it.
NEARLY: Final = Decimal("0.98")

RUNNING = frozenset({"pending", "running"})
EC2_PLANS = frozenset({"Compute", "EC2Instance"})

# ---------------------------------------------------------------------------
# Cost Explorer's names. NOT YET SEEN IN A REAL FILE: this is the one place to correct them.
# A name that is not here is counted as unmatched, never guessed.
# ---------------------------------------------------------------------------

# "APS3-", "EU-"; us-east-1 has none. Local Zones have two prefixes, so they match nothing.
_PREFIX = re.compile(r"^[A-Z0-9]+-(?=[A-Z])", re.ASCII)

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
# How server hours were paid for. A name that is not here counts as a commitment, which can only
# make a saving smaller.
_PURCHASES = {"On Demand Instances": "on_demand", "Savings Plans": "plan"}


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
    # can be saved.
    on_demand: Decimal
    # The same two groups as shares of the hours. The rest is reserved or not known.
    on_demand_share: Decimal
    plan_share: Decimal
    hours: Decimal
    # It ran through the whole month, so its hours are known and not an assumption.
    steady: bool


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
    databases: tuple[DatabaseCost, ...]
    # One amount for each entry of the bucket's `storage`.
    buckets: tuple[tuple[Decimal | None, ...], ...]
    unmatched: tuple[Unmatched, ...]
    # Every Savings Plan of the customer covers all EC2 types, so it follows a server that changes.
    flexible_plans: bool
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


def _add_disks(claims: _Claims, disks: Iterable[Disk], prices: Mapping[str, ServicePrices]) -> None:
    for index, disk in enumerate(disks):
        items = disk_items(disk.type, disk.size_gib, disk.iops, disk.throughput_mibps)
        for item, quantity in items.items():
            region = prices.get(disk.region)
            listed = list_disk(region, {item: quantity}) if region else None
            number = None if quantity is None else Decimal(quantity)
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


def _add_databases(
    claims: _Claims, inventory: AwsInventory, prices: Mapping[str, ServicePrices], hours: Decimal
) -> None:
    for index, (one, deployment) in enumerate(
        zip(inventory.databases, deployments(inventory), strict=True)
    ):
        if deployment is None:
            continue
        region = prices.get(one.region)
        if one.class_name is not None and one.status != "stopped":
            hourly = (
                region.database_on_demand(one.class_name, one.engine, one.licence, deployment)
                if region
                else None
            )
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
            if is_aurora(one.engine):
                optimised = "io_optimized_" if deployment is Deployment.IO_OPTIMIZED else ""
                name = f"aurora {optimised}{item}"
            elif one.engine.startswith("sqlserver-") and deployment is Deployment.MULTI_AZ:
                name = f"mirror {item}"
            else:
                name = f"{deployment} {item}"
            claims["rds", one.region, name].append(
                _Claim(("storage", index), number, price.cost(number) if priced else None)
            )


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

    amount: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    hours: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))


def _down(amount: Decimal) -> Decimal:
    """Shares are cut, not rounded, so that they never add up to more than the whole."""
    return amount.quantize(_STEP, rounding=ROUND_DOWN)


def _look_up(region: str, service: str, usage_type: str) -> tuple[_Key, int] | None:
    """The pool of a cost line and its factor. None when the tables above do not know it."""
    short = _SERVICES.get(service, "")
    usage = _PREFIX.sub("", usage_type, count=1)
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
    return [_down(matched * weight / whole) for weight in weights]


def _paid_at_list(pool: _Pool, claims: Sequence[_Claim]) -> bool:
    quantity = sum((claim.quantity or ZERO for claim in claims), ZERO)
    if not quantity or any(claim.listed is None for claim in claims):
        return False
    listed = sum((claim.listed or ZERO for claim in claims), ZERO) / quantity
    return pool.amortized >= pool.usage * listed * NEARLY


def _month(month: str) -> tuple[datetime, datetime]:
    year, number = map(int, month.split("-"))
    after = (year + 1, 1) if number == 12 else (year, number + 1)
    return datetime(year, number, 1, tzinfo=UTC), datetime(*after, 1, tzinfo=UTC)


def _hours(start: datetime, end: datetime) -> Decimal:
    return max(Decimal(int((end - start).total_seconds())) / 3600, ZERO)


def _server_pool(server: AwsServer) -> str:
    return server.tenancy if server.lifecycle == "on-demand" else server.lifecycle


def _server_costs(
    paid: _Hours, servers: Sequence[AwsServer], start: datetime, end: datetime
) -> list[ComputeCost | None]:
    """Give each server the hours it surely ran, then share what is left among those that were
    started during or after the month, because they may have run before. Never more than the month.
    """
    month = _hours(start, end)
    billed = sum(paid.hours.values(), ZERO)
    amount = sum(paid.amount.values(), ZERO)
    if billed <= 0:
        return [None] * len(servers)
    certain = [_hours(max(server.launched_at, start), end) for server in servers]
    known = sum(certain, ZERO)
    room = month * len(servers) - known
    if known > billed:
        ran = [hours * billed / known for hours in certain]
    else:
        share = min(ONE, (billed - known) / room) if room else ZERO
        ran = [hours + (month - hours) * share for hours in certain]
    return [
        ComputeCost(
            total=_down(amount * hours / billed),
            on_demand=_down(paid.amount["on_demand"] * hours / billed),
            on_demand_share=paid.hours["on_demand"] / billed,
            plan_share=paid.hours["plan"] / billed,
            hours=hours,
            steady=sure == month and known * NEARLY <= billed,
        )
        if hours
        else None
        for sure, hours in zip(certain, ran, strict=True)
    ]


class _Bill:
    def __init__(self, inventory: AwsInventory) -> None:
        cost = inventory.cost
        self.inventory = inventory
        # A sum of some net amounts and some others would be neither.
        self.net = all(line.net_amortized is not None for line in cost.lines)
        self.pools: dict[_Key, _Pool] = {}
        self.left: dict[tuple[str, str, Reason], Decimal] = defaultdict(Decimal)
        self.by_usage: dict[tuple[str, str], _Pool] = {}  # EC2 server hours, one per usage type
        for line in cost.lines:
            net = line.net_amortized
            amount = net if self.net and net is not None else line.amortized
            known = _look_up(line.region, line.service, line.usage_type)
            if known is None or known[0] == (_FEE,):
                if known or line.service.startswith(_PLAN_FEE_SERVICE):
                    reason = Reason.COMMITMENT_FEE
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

    def servers(self, prices: Mapping[str, ServicePrices]) -> list[ComputeCost | None]:
        inventory = self.inventory
        start, end = _month(inventory.cost.month or "")
        wanted: dict[_Key, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        for index, server in enumerate(inventory.servers):
            if server.state in RUNNING:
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
                costs = _server_costs(paid[key, operation], servers, start, end)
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
        for (region, usage_type), pool in self.by_usage.items():
            known = _look_up(region, pool.service, usage_type)
            if known is None or pool.amount < 0 or pool.usage <= 0:
                continue
            key, _ = known
            parts = rows.get((region, usage_type))
            if parts:
                # The parts are before discounts, and AWS may have restated the month in between.
                whole = max(pool.amortized, sum((part.amortized for part in parts), ZERO))
                for part in parts:
                    entry = paid[key, part.operation]
                    kind = _PURCHASES.get(part.purchase, "committed")
                    if whole > 0:
                        entry.amount[kind] += part.amortized * pool.amount / whole
                    entry.hours[kind] += part.usage
            elif len(wanted.get(key, {})) == 1:
                # Without that list the operating system is known only if there is just one.
                operation = next(iter(wanted[key]))
                found = prices.get(region)
                listed = found.ec2_on_demand(key[2], operation) if found else None
                claim = _Claim((), ONE, listed)
                on_demand = key[3] == "default" and _paid_at_list(pool, [claim])
                kind = "on_demand" if on_demand else "committed"
                entry = paid[key, operation]
                entry.amount[kind] += pool.amount
                entry.hours[kind] += pool.usage
        return paid


# ---------------------------------------------------------------------------
# Commitments the customer already has
# ---------------------------------------------------------------------------


def _nothing_to_save(cost: ComputeCost) -> ComputeCost:
    return replace(cost, on_demand=ZERO, on_demand_share=ZERO)


def _reserved(commitments: Iterable[Commitment], kind: str) -> dict[tuple[str | None, str], int]:
    counts: dict[tuple[str | None, str], int] = defaultdict(int)
    for one in commitments:
        if one.kind == kind:
            counts[one.region, family(one.description)] += one.count or 1
    return counts


def _apply_commitments(
    inventory: AwsInventory,
    prices: Mapping[str, ServicePrices],
    costs: list[ComputeCost | None],
    month: Decimal,
) -> None:
    """Take out on-demand costs that a commitment newer than the bill, or one that was not fully
    used, pays for from now on."""
    reserved = _reserved(inventory.commitments, "reserved_server")
    used: dict[tuple[str | None, str], Decimal] = defaultdict(Decimal)
    plans_used = ZERO
    for row in inventory.cost.servers_by_payment:
        known = _look_up(row.region, _EC2_SERVICES[0], row.usage_type)
        if row.purchase == "Savings Plans":
            plans_used += row.amortized
        elif row.purchase in _PURCHASES or known is None or not _is_server(known[0]):
            continue
        elif known[0][3] != "spot":
            used[row.region, family(known[0][2])] += row.usage
    # Reserved hours are counted, not weighed by size, so a small doubt stops the saving.
    spare = {key for key, count in reserved.items() if count * month * NEARLY > used[key]}
    plans = sum(
        (
            one.hourly_commitment or ZERO
            for one in inventory.commitments
            if one.kind == "savings_plan" and one.description in EC2_PLANS
        ),
        ZERO,
    )
    unused = max(plans * month - plans_used, ZERO)

    coverable = ZERO
    can_be_covered = set()
    for index, (server, cost) in enumerate(zip(inventory.servers, costs, strict=True)):
        if cost is None:
            continue
        if (server.region, family(server.type)) in spare:
            costs[index] = _nothing_to_save(cost)
        elif unused and (found := prices.get(server.region)):
            # The lowest rate a plan can have: the more it covers, the smaller the saving.
            rate = found.ec2_savings_plan(
                server.type, server.operation, Plan.INSTANCE, 3, Payment.ALL_UPFRONT
            )
            if rate is not None:
                can_be_covered.add(index)
                coverable += rate * cost.hours * cost.on_demand_share
    if not unused or not coverable:
        return
    left = max(ONE - unused / coverable, ZERO)
    for index in can_be_covered:
        cost = costs[index]
        if cost is not None:
            costs[index] = replace(
                cost,
                on_demand=cost.on_demand * left,
                on_demand_share=cost.on_demand_share * left,
                plan_share=cost.plan_share + cost.on_demand_share * (ONE - left),
            )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _list_servers(
    inventory: AwsInventory, prices: Mapping[str, ServicePrices], unread: frozenset[str]
) -> list[ComputeCost | None]:
    """Without a bill nothing says what a commitment pays for, so any that may apply counts."""
    reserved = _reserved(inventory.commitments, "reserved_server")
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
        total = hourly * HOURS_PER_MONTH
        cost = ComputeCost(total, total, ONE, ZERO, HOURS_PER_MONTH, steady=True)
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
    month = _hours(*_month(cost.month)) if billed and cost.month else HOURS_PER_MONTH

    claims: _Claims = defaultdict(list)
    _add_disks(claims, inventory.disks, prices)
    _add_databases(claims, inventory, prices, month)
    _add_buckets(claims, inventory, prices)

    parts: Mapping[tuple[Hashable, ...], Decimal | None]
    bill = _Bill(inventory) if billed else None
    if bill:
        parts = bill.split(claims)
        servers = bill.servers(prices)
        _apply_commitments(inventory, prices, servers, month)
        if not bill.net and any(a.type.lower().endswith("discount") for a in cost.adjustments):
            limits.append(Limit.DISCOUNTS_MISSING)
        if cost.warnings:
            limits.append(Limit.BILL_RESTATED)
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

    reserved = _reserved(inventory.commitments, "reserved_database")
    database_plan = any(
        one.kind == "savings_plan" and one.description.startswith("Database")
        for one in inventory.commitments
    )
    computes: dict[int, ComputeCost] = {}
    for key, found_claims in claims.items():
        if key[0] != "rds" or len(key) != 4:
            continue
        pool = bill.pools.get(key) if bill else None
        ran = min(ONE, pool.usage / (month * len(found_claims))) if pool else ONE
        doubt = (
            database_plan
            or (key[1], family(key[2])) in reserved
            # A bill shows a commitment in the price; a list price does not.
            or (not _paid_at_list(pool, found_claims) if pool else key[1] in unread)
        )
        for claim in found_claims:
            total = parts.get(claim.slot)
            if total is not None:
                one = ComputeCost(total, total, ONE, ZERO, month * ran, steady=ran >= NEARLY)
                computes[int(str(claim.slot[1]))] = _nothing_to_save(one) if doubt else one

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
        flexible_plans=bool(plans) and all(one.description == "Compute" for one in plans),
        limits=tuple(limits),
    )
