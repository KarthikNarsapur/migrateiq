"""What it costs to move an AWS estate to another Region, another account, or both.

Pure: the caller gives the inventory, the prices of the Regions and the customer's choices. The
rules, the limits and what a real account must still confirm: docs/aws-move.md.

A price of None is "not priced", with a reason beside it, and never zero. Amounts are USD a month
unless the name says otherwise. They stay unrounded until the result is built, so a total can
differ by a cent from the sum of its rounded lines. "GB" is AWS's billing GB, 2**30 bytes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from enum import StrEnum
from typing import Final

from migrateiq.core.aws_costs import GP3_IOPS, GP3_MIBPS, family, size_units
from migrateiq.core.aws_inventory import (
    AwsInventory,
    AwsServer,
    Bucket,
    Commitment,
    CostLine,
    Database,
    Disk,
    resource_regions,
)
from migrateiq.core.aws_usage import TRANSFER, Usage, dearest, fits, read_usage, usage_group
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.service_prices import (
    S3_USAGE,
    USAGE_PREFIX,
    Deployment,
    ServicePrices,
    Size,
    TieredPrice,
    _database_key,
)
from migrateiq.core.sizing import HOURS_PER_MONTH, PREVIOUS_GENERATION_FAMILIES

# 30.42 days: the same month as the monthly prices.
DAYS_PER_MONTH: Final = HOURS_PER_MONTH / 24
MAX_BOTH_SIDES_DAYS: Final = 365
# The real cost of a service is carried over by the ratio of list prices only when at least this
# share of it has both prices. The rest is taken to follow the same ratio: if that is wrong by a
# quarter for the missing fifth, the estimate is wrong by 5%. The estimate for the whole move needs
# the same share of the real cost, for the same reason.
MIN_PRICED_SHARE: Final = Decimal("0.8")
# The real cost must also fit the list prices of the same things for a whole month. Above 1 / 0.8,
# more than a fifth of it comes from something else, such as servers that are gone. Below 0.2, no
# discount explains it (AWS's largest Savings Plan discount is 72%): most did not run last month.
MAX_REAL_TO_LIST: Final = 1 / MIN_PRICED_SHARE
MIN_REAL_TO_LIST: Final = Decimal("0.2")
# Below this the real cost is clearly under the list price. A short month alone is not: February
# has 672 of the 730 hours, which is 0.92.
FULL_PRICE_TO_LIST: Final = Decimal("0.9")
# What a commitment takes off the list price. The file does not name its term. One year without
# upfront is often near 30%, three years near 50%. Too low a value gives a warning too many, too
# high a value hides one.
COMMITMENT_DISCOUNT: Final = Decimal("0.5")
BYTES_PER_GB: Final = 2**30


class NotIncluded(StrEnum):
    """What a move can also need, and has no price here."""

    SNAPSHOTS = "snapshots_and_images"  # also backups, and the temporary copies a move makes
    # Load balancers, NAT gateways, public IP addresses, VPN and Direct Connect.
    NETWORK = "network_components"
    # To the internet, between zones and to other Regions.
    TARGET_TRANSFER = "data_transfer_at_the_target"
    # S3 and disk requests, retrieval from archive classes and early deletion.
    REQUESTS = "requests"
    ENCRYPTION_KEYS = "encryption_keys"  # and copying data that is encrypted with them
    CHANGES = "changes_during_the_move"  # they are transferred again
    WORK = "tools_and_downtime"  # also testing and people's time
    LICENCES = "licences"  # and AWS Marketplace subscriptions, which can be tied to an account
    # What is left of the first three when the bill has the rest.
    BACKUPS = "backups_and_temporary_copies"
    OTHER_NETWORK = "other_network_components"
    OTHER_TRANSFER = "transfer_to_other_regions"
    # Only in the same Region:
    ZONE_TRANSFER = "transfer_between_zones"  # when servers or databases copy data directly
    OBJECT_COPIES = "object_copy_requests"  # S3 requests, for the new account
    SHARED_SNAPSHOTS = "shared_snapshots"  # and their storage while both exist
    ENCRYPTION_AGAIN = "encryption_again"  # with a key of the new account, and key requests


SAME_REGION_NOT_PRICED: Final = (
    NotIncluded.ZONE_TRANSFER,
    NotIncluded.OBJECT_COPIES,
    NotIncluded.SHARED_SNAPSHOTS,
    NotIncluded.ENCRYPTION_AGAIN,
)
_WITH_THE_BILL: Final = {
    NotIncluded.SNAPSHOTS: NotIncluded.BACKUPS,
    NotIncluded.NETWORK: NotIncluded.OTHER_NETWORK,
    NotIncluded.TARGET_TRANSFER: NotIncluded.OTHER_TRANSFER,
}
NOT_PRICED_NEEDS: Final = tuple(
    one for one in NotIncluded if one not in {*SAME_REGION_NOT_PRICED, *_WITH_THE_BILL.values()}
)

_CENT = Decimal("0.01")
_SHARE = Decimal("0.0001")
# Enough digits for the largest amounts a file can hold, whatever the caller's context is.
CONTEXT = Context(prec=50)


class Service(StrEnum):
    SERVERS = "servers"
    DISKS = "disks"
    DATABASES = "databases"
    BUCKETS = "buckets"
    # Priced from the usage types of the bill, not from resources.
    LOAD_BALANCERS = "load_balancers"
    NAT_GATEWAYS = "nat_gateways"
    ADDRESSES = "addresses"
    SNAPSHOTS = "snapshots"
    FILE_SYSTEMS = "file_systems"
    TRANSFER = "data_transfer"


class Reason(StrEnum):
    """Why an item has no price today, at the target, or both."""

    TODAY_NOT_PRICED = "today_not_priced"
    TARGET_NOT_PRICED = "target_not_priced"  # no usable price: it may well be sold there
    NOT_OFFERED = "not_offered"  # not in the target Region's price list
    SPOT = "spot"
    OTHER_LIFECYCLE = "other_lifecycle"
    TENANCY = "tenancy"
    SERVERLESS = "serverless"
    SIZE_UNKNOWN = "size_unknown"
    NOT_MEASURED = "not_measured"  # a bucket with no size and no object count: it may be empty
    CLUSTER_NOT_IN_FILE = "cluster_not_in_file"


class Note(StrEnum):
    """What a reader must know about an amount that is there."""

    STOPPED = "stopped"  # nothing to pay for the server itself
    DELETED = "deleted"
    EMPTY = "empty"
    PRICED_WITH_CLUSTER = "priced_with_cluster"
    REQUESTS_NOT_INCLUDED = "requests_not_included"
    PERFORMANCE_NOT_INCLUDED = "performance_not_included"
    CLUSTER_NOT_IN_FILE = "cluster_not_in_file"  # Aurora: the storage is in no price
    DEAREST_KIND = "dearest_kind"  # the usage type does not tell which of several things it is


class BlockerKind(StrEnum):
    SERVER_TYPE = "server_type"
    DATABASE_CLASS = "database_class"
    DISK_TYPE = "disk_type"
    DATABASE_STORAGE = "database_storage"
    STORAGE_CLASS = "storage_class"


class BlockerNote(StrEnum):
    # The price list does not say which engine versions a class runs. An old one may need an
    # upgrade first.
    ENGINE_VERSION_NOT_CHECKED = "engine_version_not_checked"


class EstimateNote(StrEnum):
    """A warning that must be shown with the estimate."""

    # Today's real cost can be lower because of a commitment that stays behind. The estimate then
    # still has that discount, and is too low.
    DISCOUNT_MAY_NOT_MOVE = "discount_may_not_move"
    # The real cost is clearly below the list price, and the commitments in the file are too small
    # to explain it. It can be a discount shared from another account, a negotiated one, or a
    # server that was off.
    UNKNOWN_DISCOUNT_MAY_NOT_MOVE = "unknown_discount_may_not_move"
    COMMITMENTS_UNREAD = "commitments_unread"  # there may be such a commitment


class EstimateGap(StrEnum):
    """Why the real cost of a service is not carried over to the target."""

    NO_BILL = "no_bill"
    PART_UNREAD = "part_unread"
    NO_REAL_COST = "no_real_cost"
    NOTHING_TO_COMPARE = "nothing_to_compare"
    STOPPED = "all_stopped"  # nothing to pay on either side now, so there is no ratio
    SIZE_UNKNOWN = "size_unknown"  # something without a price can be of any size
    SHARE_TOO_SMALL = "share_too_small"
    BILL_FAR_FROM_LIST = "bill_far_from_list"


class NoEstimate(StrEnum):
    """Why there is no estimate for the whole move."""

    NO_BILL = "no_bill"
    NO_REAL_COST = "no_real_cost"
    SHARE_TOO_SMALL = "share_too_small"


class TransferStatus(StrEnum):
    PRICED = "priced"
    NOT_PRICED = "not_priced"
    SAME_REGION = "same_region"  # no charge between Regions, but see SAME_REGION_NOT_PRICED


class TiedTo(StrEnum):
    REGION = "region"
    ACCOUNT = "account"


@dataclass(frozen=True, slots=True)
class MoveChoices:
    source_regions: tuple[str, ...]
    target_region: str
    same_account: bool
    both_sides_days: int

    def __post_init__(self) -> None:
        sources = set(self.source_regions)
        if not sources or len(sources) != len(self.source_regions):
            raise ValueError("a move needs its source Regions, each once")
        if self.target_region not in REGION_NAMES:
            raise ValueError("the target Region of the move is not known")
        if self.same_account and self.target_region in sources:
            raise ValueError("a move in one account needs another Region")
        days = self.both_sides_days
        if type(days) is not int or not 0 <= days <= MAX_BOTH_SIDES_DAYS:
            raise ValueError("the days of running both sides of the move are out of range")


@dataclass(frozen=True, slots=True)
class MoveItem:
    service: Service
    region: str
    id: str
    cluster: bool  # an RDS cluster and an instance can have the same id
    today: Decimal | None
    target: Decimal | None
    # Empty exactly when both prices are there.
    reasons: tuple[Reason, ...]
    notes: tuple[Note, ...]


@dataclass(frozen=True, slots=True)
class Estimate:
    """The amount and its warnings are one value, so that neither is shown alone."""

    amount: Decimal
    notes: tuple[EstimateNote, ...]


@dataclass(frozen=True, slots=True)
class ServiceTotal:
    """One service in one source Region."""

    service: Service
    region: str
    # List prices of the items that have both, so that the two can be compared.
    list_today: Decimal
    list_target: Decimal
    compared: int
    not_compared: int
    # From the bill, for the usage that the items above stand for. None without a bill.
    real_today: Decimal | None
    # `real_today` times the ratio of the list prices. It assumes the same discounts at the target.
    estimated_target: Estimate | None
    priced_share: Decimal | None
    estimate_gap: EstimateGap | None


@dataclass(frozen=True, slots=True)
class NotAnalysed:
    region: str
    service: str
    cost: Decimal


@dataclass(frozen=True, slots=True)
class Bill:
    """`total` = every `real_today` + `not_analysed` + `staying`."""

    month: str | None
    after_discounts: bool  # net amounts, which AWS gives for every line or for none
    total: Decimal
    not_analysed: tuple[NotAnalysed, ...]
    staying: Decimal  # in Regions that do not move
    # Credits, refunds and taxes by type. In no other figure here.
    adjustments: Mapping[str, Decimal]


@dataclass(frozen=True, slots=True)
class Blocker:
    kind: BlockerKind
    region: str
    name: str
    detail: str  # operating system code, or engine and deployment
    resources: tuple[str, ...]
    alternative: str | None
    notes: tuple[BlockerNote, ...]  # about the alternative


@dataclass(frozen=True, slots=True)
class DataToMove:
    """One source Region. An upper estimate, except for what `unknown_sizes` counts."""

    region: str
    disks_gb: Decimal
    databases_gb: Decimal
    buckets_gb: Decimal
    file_systems_gb: Decimal | None  # EFS. None for a file that does not list them
    total_gb: Decimal
    unknown_sizes: int
    transfer_cost: Decimal | None  # once, not a month
    transfer_status: TransferStatus


@dataclass(frozen=True, slots=True)
class BothSides:
    """The target's list prices for the days that both sides run."""

    days: int
    cost: Decimal | None  # for the whole period
    not_priced: int  # items that this cost leaves out


@dataclass(frozen=True, slots=True)
class AffectedCommitment:
    commitment: Commitment
    tied_to: tuple[TiedTo, ...]


@dataclass(frozen=True, slots=True)
class Gaps:
    unread: Mapping[str, tuple[str, ...]]  # source Regions only
    bill_status: str
    bill_warnings: tuple[str, ...]
    buckets_without_region: tuple[str, ...]
    buckets_not_measured: int  # in no price and no share. They may simply be empty
    not_priced_needs: tuple[NotIncluded, ...]
    same_region_not_priced: tuple[NotIncluded, ...]


@dataclass(frozen=True, slots=True)
class MovePlan:
    items: tuple[MoveItem, ...]
    services: tuple[ServiceTotal, ...]
    list_today: Decimal
    list_target: Decimal
    bill: Bill | None
    blockers: tuple[Blocker, ...]
    data: tuple[DataToMove, ...]
    transfer_total: Decimal | None  # of the Regions with a priced transfer
    both_sides: BothSides
    commitments: tuple[AffectedCommitment, ...]
    gaps: Gaps
    customer_presentable: bool


# ---------------------------------------------------------------------------
# What the bill calls the things priced here
# ---------------------------------------------------------------------------

_VOLUMES = ("GP2-Storage", "GP3-Storage", "PIOPS-Storage", "PIOPS", "PIOPS-Storage-IO2")
_USAGE: Final[Mapping[str, tuple[Service, re.Pattern[str]]]] = {
    "Amazon Elastic Compute Cloud - Compute": (Service.SERVERS, re.compile(r"BoxUsage(?::.*)?")),
    "EC2 - Other": (
        Service.DISKS,
        re.compile(r"EBS:Volume(?:Usage|P-IOPS|P-Throughput)(?:\..*)?"),
    ),
    "Amazon Relational Database Service": (
        Service.DATABASES,
        re.compile(
            r"(?:InstanceUsage|InstanceUsageIOOptimized|Multi-AZUsage|MirrorUsage"
            r"|Multi-AZClusterUsage):.*"
            rf"|RDS:(?:Multi-AZ-|Mirror-|Multi-AZCluster-)?(?:{'|'.join(_VOLUMES)}"
            r"|IO2-PIOPS|StorageUsage)"
            r"|Aurora:(?:StorageUsage|IO-OptimizedStorageUsage)"
        ),
    ),
}
_BUCKET_SERVICES = {"Amazon Simple Storage Service", "Amazon S3 Glacier Deep Archive"}
_BUCKET_USAGE = frozenset(S3_USAGE.values())


_BILLED: Final[Mapping[str, Service]] = {
    "load_balancer": Service.LOAD_BALANCERS,
    "nat_gateway": Service.NAT_GATEWAYS,
    "public_address": Service.ADDRESSES,
    "disk": Service.SNAPSHOTS,  # the only item of this group that is priced by the bill
    "file_system": Service.FILE_SYSTEMS,
    TRANSFER: Service.TRANSFER,
}


def _analysed(line: CostLine) -> Service | None:
    """The service of a line that the items stand for, or None."""
    if group := usage_group(line):
        return _BILLED[group]
    usage = USAGE_PREFIX.sub("", line.usage_type)
    if line.service in _BUCKET_SERVICES:
        return Service.BUCKETS if usage in _BUCKET_USAGE else None
    service, pattern = _USAGE.get(line.service, (None, None))
    return service if pattern and pattern.fullmatch(usage) else None


# ---------------------------------------------------------------------------
# Prices of one Region, and what its price list does not have
# ---------------------------------------------------------------------------

_NOT_LISTED = "not in price list"  # scripts/build_service_prices.py, `_Units.finish`
# Gaps about an entry that does have an On-Demand price.
_HARMLESS = ("some rows lack", "not stated")


class _Market:
    def __init__(self, prices: ServicePrices) -> None:
        self.prices = prices
        gaps = prices.coverage_gaps()
        self._unlisted = {item for item, reason in gaps if reason == _NOT_LISTED}
        # What is sold without a usable price, by "ec2 m5.large" or "databases db.m7i.large". The
        # value is what the gap is about: an operation code, with or without a deployment, or
        # nothing for all of it.
        self._unclear: dict[tuple[str, str], list[str]] = defaultdict(list)
        for item, reason in gaps:
            if not reason.startswith(_HARMLESS) and item.count(" "):
                group, name, *rest = item.split(" ", 2)
                about = "".join(rest)
                self._unclear[group, name].append("" if about == "on demand" else about)

    def lacks_unit(self, label: str) -> bool:
        """AWS's price list for the Region does not have the item at all."""
        return label in self._unlisted

    def names(self, group: str, name: str) -> bool:
        """A gap says that it is sold, in some form."""
        return (group, name) in self._unclear

    def unclear(self, group: str, name: str, key: str) -> bool:
        """A gap is about this operation, such as "RunInstances" or "0002 single"."""
        found = self._unclear.get((group, name), ())
        return any(not about or f"{key} ".startswith(f"{about} ") for about in found)


def _not_sold(
    group: str,
    name: str,
    key: str,
    source: _Market,
    target: _Market,
    prices: tuple[Decimal | None, Decimal | None],
    size: Callable[[ServicePrices], Size | None],
) -> bool:
    """The source sells it and the target's price list does not have it.

    What the source does not list either proves nothing, and neither does a target entry whose
    price the builder left out.
    """
    today, at_target = prices
    if at_target is not None or target.unclear(group, name, key):
        return False
    if today is not None:
        return True
    # Only the whole type or class can be compared.
    if size(target.prices) is not None or target.names(group, name):
        return False
    return size(source.prices) is not None or source.names(group, name)


# ---------------------------------------------------------------------------
# The closest type that the target does sell
# ---------------------------------------------------------------------------

# Families that differ only in size and processor. Accelerated, storage and Mac types are not
# here: vCPU and memory do not say what those are bought for.
_GENERAL = re.compile(r"(?:db\.)?((a|c|m|r|t|x|z)\d+)([a-z]*)(-flex)?\.(.+)", re.ASCII)
_OLD_LOCAL_DISKS = {"c1", "c3", "m1", "m2", "m3", "r3", "x1"}


@dataclass(frozen=True, slots=True)
class _Traits:
    shared_cpu: bool  # full speed for part of the time only
    local_disk: bool
    metal: bool


def _traits(name: str) -> _Traits | None:
    match = _GENERAL.fullmatch(name)
    if match is None:
        return None
    family, letter, suffix, flex, size = match.groups()
    return _Traits(
        shared_cpu=letter == "t" or flex is not None,
        local_disk="d" in suffix or family in _OLD_LOCAL_DISKS,
        metal=size.startswith("metal"),
    )


@dataclass(frozen=True, slots=True)
class Candidate:
    vcpu: int
    memory_gib: Decimal
    price: Decimal
    name: str
    size: Size
    traits: _Traits


def candidates(
    names: Iterable[str],
    size_of: Callable[[str], Size | None],
    price_of: Callable[[str], Decimal | None],
) -> list[Candidate]:
    """What the target sells, smallest first and then cheapest."""
    found = []
    for name in names:
        traits, size, price = _traits(name), size_of(name), price_of(name)
        family = name.removeprefix("db.").split(".")[0]
        if (
            traits is None
            or size is None
            or price is None
            or size.vcpu is None
            or size.memory_gib is None
            or size.architecture is None
            or size.current_generation is False
            or family in PREVIOUS_GENERATION_FAMILIES
        ):
            continue
        found.append(Candidate(size.vcpu, size.memory_gib, price, name, size, traits))
    return sorted(found, key=lambda c: (c.vcpu, c.memory_gib, c.price, c.name))


def _closest(name: str, size: Size | None, candidates: Iterable[Candidate]) -> str | None:
    traits = _traits(name)
    if traits is None or size is None or size.architecture is None:
        return None
    if size.vcpu is None or size.memory_gib is None:
        return None
    for one in candidates:
        if (
            one.vcpu >= size.vcpu
            and one.memory_gib >= size.memory_gib
            and one.size.architecture is size.architecture
            and one.traits.metal == traits.metal
            and one.traits.local_disk >= traits.local_disk
            and one.traits.shared_cpu <= traits.shared_cpu
        ):
            return one.name
    return None


# ---------------------------------------------------------------------------
# One resource
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Thing:
    """What the target may not sell. `engine`, `licence` and `deployment` are for databases."""

    kind: BlockerKind
    region: str
    name: str
    detail: str = ""
    engine: str = ""
    licence: str | None = None
    deployment: Deployment = Deployment.SINGLE_AZ


@dataclass(frozen=True, slots=True)
class _Part:
    today: Decimal | None
    target: Decimal | None
    missing: _Thing | None = None  # set when the target does not sell it


@dataclass(frozen=True, slots=True)
class _Raw:
    """An item before rounding."""

    service: Service
    region: str
    id: str
    cluster: bool
    today: Decimal | None
    target: Decimal | None
    reasons: tuple[Reason, ...] = ()
    notes: tuple[Note, ...] = ()
    # For the priced share. Zero for what has nothing to pay and for what the bill shows under a
    # usage that is not analysed.
    vcpu: int = 0
    gb: Decimal = Decimal(0)
    unknown: bool = False  # part of it has no price and no known size

    def rounded(self) -> MoveItem:
        return MoveItem(
            self.service,
            self.region,
            self.id,
            self.cluster,
            None if self.today is None else cents(self.today),
            None if self.target is None else cents(self.target),
            self.reasons,
            self.notes,
        )


def cents(value: Decimal) -> Decimal:
    # The first step removes what a division leaves in the last digit, which
    # could otherwise turn an exact half cent into a little less.
    return round(value, 12).quantize(_CENT, rounding=ROUND_HALF_UP)


def billing_gb(size_bytes: int) -> Decimal:
    return Decimal(size_bytes) / BYTES_PER_GB


def tier_share(price: TieredPrice | None, size: int, everything: int) -> Decimal | None:
    """What `size` bytes cost when the tiers count `everything` that is stored."""
    return None if price is None else price.cost(billing_gb(everything)) * size / everything


# Servers behind one database price.
_SERVERS: Final = {Deployment.MULTI_AZ: 2, Deployment.CLUSTER: 3}


def _is_aurora(database: Database) -> bool:
    return database.engine.startswith("aurora")


class _Estate:
    """Prices each resource, and remembers what the target does not sell."""

    def __init__(self, sources: Mapping[str, _Market], target: _Market) -> None:
        self._sources = sources
        self._target = target
        self._missing: dict[_Thing, set[str]] = defaultdict(set)

    def _item(
        self,
        service: Service,
        resource: AwsServer | Disk | Database,
        parts: Iterable[_Part],
        notes: tuple[Note, ...] = (),
        vcpu: int | None = 0,
        gb: Decimal = Decimal(0),
    ) -> _Raw:
        parts = tuple(parts)
        cluster = isinstance(resource, Database) and resource.kind == "cluster"
        today = _sum(part.today for part in parts)
        target = _sum(part.target for part in parts)
        self._remember(resource.id, parts)
        return _Raw(
            service,
            resource.region,
            resource.id,
            cluster,
            today,
            target,
            _why(parts),
            notes,
            vcpu or 0,
            gb,
            vcpu is None and (today is None or target is None),
        )

    def _unpriced(
        self,
        service: Service,
        resource: AwsServer | Disk | Database,
        reason: Reason,
        gb: int = 0,
        unknown: bool = False,
    ) -> _Raw:
        cluster = isinstance(resource, Database) and resource.kind == "cluster"
        return _Raw(
            service,
            resource.region,
            resource.id,
            cluster,
            None,
            None,
            (reason,),
            gb=Decimal(gb),
            unknown=unknown,
        )

    def _remember(self, resource: str, parts: Iterable[_Part]) -> None:
        for part in parts:
            if part.missing is not None:
                self._missing[part.missing].add(resource)

    def billed(self, usage: Usage) -> _Raw:
        """One usage type of the bill. A price at the target for the same usage."""
        quantity = max(usage.quantity, Decimal(0))
        today = dearest(self._sources[usage.region].prices, usage)
        target = dearest(self._target.prices, usage)
        reasons = [] if today else [Reason.TODAY_NOT_PRICED]
        cost = today.cost(quantity) if today else Decimal(0)
        if not cost or not fits(usage.amount / cost):
            today = None  # billed in another unit, or something else than we take it for
            reasons = [Reason.TODAY_NOT_PRICED]
        if target is None:
            gone = any(self._target.lacks_unit(f"{usage.group} {item}") for item in usage.items)
            reasons.append(Reason.NOT_OFFERED if gone else Reason.TARGET_NOT_PRICED)
        return _Raw(
            _BILLED[usage.group],
            usage.region,
            f"{usage.service} {usage.name}",
            cluster=False,
            today=today.cost(quantity) if today else None,
            target=target.cost(quantity) if target else None,
            reasons=tuple(reasons),
            notes=(Note.DEAREST_KIND,) if len(usage.items) > 1 else (),
            # The rest of the service can then not speak for it.
            unknown=today is None,
        )

    def _units(
        self,
        thing: _Thing,
        label: str,
        quantity: Decimal,
        price: Callable[[ServicePrices], TieredPrice | None],
    ) -> _Part:
        today, target = price(self._sources[thing.region].prices), price(self._target.prices)
        gone = today is not None and target is None and self._target.lacks_unit(label)
        return _Part(
            None if today is None else today.cost(quantity),
            None if target is None else target.cost(quantity),
            thing if gone else None,
        )

    # -- Servers and disks --------------------------------------------------

    def server(self, server: AwsServer) -> _Raw:
        if server.state == "shutting-down":
            return self._item(Service.SERVERS, server, (), (Note.DELETED,))
        source = self._sources[server.region]

        def hourly(market: _Market) -> Decimal | None:
            return market.prices.ec2_on_demand(server.type, server.operation)

        prices = hourly(source), hourly(self._target)
        gone = _not_sold(
            "ec2",
            server.type,
            server.operation,
            source,
            self._target,
            prices,
            lambda p: p.ec2_size(server.type),
        )
        thing = _Thing(BlockerKind.SERVER_TYPE, server.region, server.type, server.operation)
        part = _Part(*(p and p * HOURS_PER_MONTH for p in prices), thing if gone else None)
        reason = None
        if server.tenancy != "default":
            reason = Reason.TENANCY
        elif server.lifecycle != "on-demand":
            reason = Reason.SPOT if server.lifecycle == "spot" else Reason.OTHER_LIFECYCLE
        if server.state in {"stopping", "stopped"} or reason:
            self._remember(server.id, (part,))  # it cannot start at the target either
            if reason:
                return self._unpriced(Service.SERVERS, server, reason)
            return self._item(Service.SERVERS, server, (), (Note.STOPPED,))
        size = source.prices.ec2_size(server.type)
        return self._item(Service.SERVERS, server, (part,), vcpu=size.vcpu if size else None)

    def disk(self, disk: Disk) -> _Raw:
        if disk.state in {"deleting", "deleted"}:
            return self._item(Service.DISKS, disk, (), (Note.DELETED,))
        wanted = {f"{disk.type}_gb_month": disk.size_gib}
        if disk.type == "gp3":
            if disk.iops is None or disk.throughput_mibps is None:
                return self._unpriced(Service.DISKS, disk, Reason.SIZE_UNKNOWN, disk.size_gib)
            wanted["gp3_iops_month"] = max(disk.iops - GP3_IOPS, 0)
            wanted["gp3_mibps_month"] = max(disk.throughput_mibps - GP3_MIBPS, 0)
        elif disk.type in {"io1", "io2"}:
            if disk.iops is None:
                return self._unpriced(Service.DISKS, disk, Reason.SIZE_UNKNOWN, disk.size_gib)
            wanted[f"{disk.type}_iops_month"] = disk.iops
        thing = _Thing(BlockerKind.DISK_TYPE, disk.region, disk.type)
        parts = [
            self._units(thing, f"disk {item}", Decimal(quantity), lambda p, i=item: p.disk(i))
            for item, quantity in wanted.items()
            if quantity
        ]
        notes = (Note.REQUESTS_NOT_INCLUDED,) if disk.type == "standard" else ()
        return self._item(Service.DISKS, disk, parts, notes, gb=Decimal(disk.size_gib))

    # -- Databases ----------------------------------------------------------

    def databases(self, databases: Iterable[Database]) -> list[_Raw]:
        databases = tuple(databases)
        clusters = {(d.region, d.id) for d in databases if d.kind == "cluster"}
        # A file can say on the cluster only that Aurora is I/O-Optimized.
        optimized = {
            (d.region, d.id if d.kind == "cluster" else d.cluster_id)
            for d in databases
            if _is_aurora(d)
            and d.storage_type == "aurora-iopt1"
            and (d.kind == "cluster" or d.cluster_id is not None)
        }
        return [self._database(d, clusters, optimized) for d in databases]

    def _database(
        self,
        database: Database,
        clusters: set[tuple[str, str]],
        optimized: set[tuple[str, str | None]],
    ) -> _Raw:
        kind = Service.DATABASES
        aurora, whole = _is_aurora(database), database.kind == "cluster"
        if database.status == "deleting":
            return self._item(kind, database, (), (Note.DELETED,))
        if not aurora and database.cluster_id is not None:
            if (database.region, database.cluster_id) not in clusters:
                return self._unpriced(kind, database, Reason.CLUSTER_NOT_IN_FILE, unknown=True)
            return self._item(kind, database, (), (Note.PRICED_WITH_CLUSTER,))
        if aurora:
            own = database.id if whole else database.cluster_id
            deployment = (
                Deployment.IO_OPTIMIZED
                if (database.region, own) in optimized or database.storage_type == "aurora-iopt1"
                else Deployment.SINGLE_AZ
            )
        elif whole:
            deployment = Deployment.CLUSTER
        else:
            deployment = Deployment.MULTI_AZ if database.multi_az else Deployment.SINGLE_AZ

        parts: list[_Part] = []
        notes: list[Note] = []
        vcpu: int | None = 0
        gb = Decimal(0)
        if database.class_name == "db.serverless":
            return self._unpriced(kind, database, Reason.SERVERLESS)
        if database.class_name is None and not aurora:
            return self._unpriced(kind, database, Reason.SIZE_UNKNOWN, unknown=True)
        if database.class_name is not None and not (aurora and whole):
            hours = self._database_hours(database, database.class_name, deployment)
            if database.status == "stopped":
                self._remember(database.id, (hours,))
                notes.append(Note.STOPPED)
            else:
                parts.append(hours)
                size = self._sources[database.region].prices.database_size(database.class_name)
                vcpu = size.vcpu * _SERVERS.get(deployment, 1) if size and size.vcpu else None
        if whole or not aurora:  # an Aurora instance has no storage of its own
            storage = self._database_storage(database, deployment)
            if storage is None:
                self._remember(database.id, parts)
                return self._unpriced(kind, database, Reason.SIZE_UNKNOWN, unknown=True)
            parts += storage
            gb = Decimal(str(database.storage_gib))
            if aurora and deployment is not Deployment.IO_OPTIMIZED:
                notes.append(Note.REQUESTS_NOT_INCLUDED)
            elif database.storage_type == "gp3" and (
                (database.iops or 0) > GP3_IOPS or (database.throughput_mibps or 0) > GP3_MIBPS
            ):
                notes.append(Note.PERFORMANCE_NOT_INCLUDED)
        orphan = aurora and not whole and (database.region, database.cluster_id) not in clusters
        if orphan:
            notes.append(Note.CLUSTER_NOT_IN_FILE)
        item = self._item(kind, database, parts, tuple(notes), vcpu, gb)
        return replace(item, unknown=True) if orphan else item

    def _database_hours(self, database: Database, name: str, deployment: Deployment) -> _Part:
        source = self._sources[database.region]

        def hourly(market: _Market) -> Decimal | None:
            return market.prices.database_on_demand(
                name, database.engine, database.licence, deployment
            )

        prices = hourly(source), hourly(self._target)
        gone = _not_sold(
            "databases",
            name,
            # The operation code is private to the price module, which has no other use for it.
            _database_key(database.engine, database.licence, deployment) or "",
            source,
            self._target,
            prices,
            lambda p: p.database_size(name),
        )
        thing = _Thing(
            BlockerKind.DATABASE_CLASS,
            database.region,
            name,
            f"{database.engine}, {deployment}",
            database.engine,
            database.licence,
            deployment,
        )
        return _Part(*(p and p * HOURS_PER_MONTH for p in prices), thing if gone else None)

    def _database_storage(self, database: Database, deployment: Deployment) -> list[_Part] | None:
        """None when the file does not say what there is to price."""
        engine, storage = database.engine, database.storage_type
        if database.storage_gib is None:
            return None
        wanted = {"storage_gb_month": Decimal(str(database.storage_gib))}
        if _is_aurora(database):
            optimized = "io_optimized_" if deployment is Deployment.IO_OPTIMIZED else ""
            prefix = f"aurora {optimized}"
        else:
            if storage is None or (storage in {"io1", "io2"} and database.iops is None):
                return None
            wanted = {f"{storage}_gb_month": wanted["storage_gb_month"]}
            if storage in {"io1", "io2"}:
                wanted[f"{storage}_iops_month"] = Decimal(database.iops or 0)
            mirrored = engine.startswith("sqlserver-") and deployment is Deployment.MULTI_AZ
            prefix = f"{'mirror' if mirrored else deployment} "
        thing = _Thing(
            BlockerKind.DATABASE_STORAGE,
            database.region,
            storage or "aurora",
            f"{engine}, {deployment}",
        )

        def price(prices: ServicePrices, item: str) -> TieredPrice | None:
            found = prices.database_storage(engine, deployment, item)
            return found if isinstance(found, TieredPrice) else None

        return [
            self._units(thing, f"database {prefix}{item}", quantity, lambda p, i=item: price(p, i))
            for item, quantity in wanted.items()
        ]

    # -- Buckets ------------------------------------------------------------

    def buckets(self, buckets: Iterable[Bucket]) -> list[_Raw]:
        """The tiers count all storage of a Region, so each bucket gets its share of the total."""
        buckets = tuple(buckets)
        # Bytes by what they are charged as: today in each Region, at the target all together.
        today: dict[tuple[str, str], int] = defaultdict(int)
        target: dict[str, int] = defaultdict(int)
        for bucket in buckets:
            for one in bucket.storage:
                usage = S3_USAGE.get(one.class_name, "")
                today[bucket.region or "", usage] += one.size_bytes
                target[usage] += one.size_bytes

        found = []
        for bucket in buckets:
            region = bucket.region or ""
            parts = []
            for one in bucket.storage:
                if not one.size_bytes:
                    continue
                usage = S3_USAGE.get(one.class_name, "")
                before = self._sources[region].prices.bucket_storage(one.class_name)
                after = self._target.prices.bucket_storage(one.class_name)
                gone = (
                    before is not None
                    and after is None
                    and self._target.lacks_unit(f"bucket {usage}")
                )
                thing = _Thing(BlockerKind.STORAGE_CLASS, region, one.class_name)
                parts.append(
                    _Part(
                        tier_share(before, one.size_bytes, today[region, usage]),
                        tier_share(after, one.size_bytes, target[usage]),
                        thing if gone else None,
                    )
                )
            self._remember(bucket.name, parts)
            # AWS reports no size for an empty bucket, and none for one it has not measured yet.
            unknown = not bucket.storage and bucket.objects != 0
            missing = Reason.NOT_MEASURED if bucket.objects is None else Reason.SIZE_UNKNOWN
            found.append(
                _Raw(
                    Service.BUCKETS,
                    region,
                    bucket.name,
                    False,
                    None if unknown else _sum(part.today for part in parts),
                    None if unknown else _sum(part.target for part in parts),
                    (missing,) if unknown else _why(parts),
                    () if unknown or parts else (Note.EMPTY,),
                    gb=billing_gb(sum(one.size_bytes for one in bucket.storage)),
                    # Without a count of objects either, it may be empty: `buckets_not_measured`.
                    unknown=unknown and bucket.objects is not None,
                )
            )
        return found

    # -- Blockers -----------------------------------------------------------

    def blockers(self) -> tuple[Blocker, ...]:
        target = self._target.prices
        sold: dict[tuple[str, ...], list[Candidate]] = {}

        def alternative(thing: _Thing) -> str | None:
            source = self._sources[thing.region].prices
            if thing.kind is BlockerKind.SERVER_TYPE:
                key: tuple[str, ...] = (thing.detail,)
                if key not in sold:
                    sold[key] = candidates(
                        target.ec2_types(),
                        target.ec2_size,
                        lambda name: target.ec2_on_demand(name, thing.detail),
                    )
                return _closest(thing.name, source.ec2_size(thing.name), sold[key])
            if thing.kind is BlockerKind.DATABASE_CLASS:
                key = (thing.engine, thing.licence or "", thing.deployment)
                if key not in sold:
                    sold[key] = candidates(
                        target.database_classes(),
                        target.database_size,
                        lambda name: target.database_on_demand(
                            name, thing.engine, thing.licence, thing.deployment
                        ),
                    )
                return _closest(thing.name, source.database_size(thing.name), sold[key])
            return None

        # Things that differ only in the licence are one line for the reader.
        found: dict[tuple[BlockerKind, str, str, str, str | None], set[str]] = defaultdict(set)
        for thing, resources in self._missing.items():
            key = (thing.kind, thing.region, thing.name, thing.detail, alternative(thing))
            found[key] |= resources
        order = list(BlockerKind)
        return tuple(
            Blocker(
                kind,
                region,
                name,
                detail,
                tuple(sorted(resources)),
                other,
                (BlockerNote.ENGINE_VERSION_NOT_CHECKED,)
                if other and kind is BlockerKind.DATABASE_CLASS
                else (),
            )
            for (kind, region, name, detail, other), resources in sorted(
                found.items(), key=lambda f: (order.index(f[0][0]), *f[0][1:4], f[0][4] or "")
            )
        )


def _sum(amounts: Iterable[Decimal | None]) -> Decimal | None:
    """None as soon as one amount is missing."""
    total = Decimal(0)
    for amount in amounts:
        if amount is None:
            return None
        total += amount
    return total


def _why(parts: Iterable[_Part]) -> tuple[Reason, ...]:
    reasons = set()
    for part in parts:
        if part.today is None:
            reasons.add(Reason.TODAY_NOT_PRICED)
        if part.target is None:
            reasons.add(Reason.NOT_OFFERED if part.missing else Reason.TARGET_NOT_PRICED)
    return tuple(reason for reason in Reason if reason in reasons)


# ---------------------------------------------------------------------------
# Data to move
# ---------------------------------------------------------------------------


def _database_sizes(databases: Iterable[Database]) -> list[float | None]:
    """The size of each set of data, once: copies in other zones are not moved on their own."""
    sizes: list[float | None] = []
    clusters: list[Database] = []
    members: dict[str, list[Database]] = defaultdict(list)
    for one in databases:
        if one.status == "deleting":
            continue
        if one.kind == "cluster":
            clusters.append(one)
        elif one.cluster_id is not None:
            members[one.cluster_id].append(one)
        elif not _is_aurora(one):
            sizes.append(one.storage_gib)
        else:
            sizes.append(None)

    def largest(rows: list[Database]) -> float | None:
        # Every server of a Multi-AZ cluster reports the size of the whole cluster.
        known = [r.storage_gib for r in rows if r.storage_gib is not None and not _is_aurora(r)]
        return max(known, default=None)

    for one in clusters:
        rows = members.get(one.id, [])
        sizes.append(largest(rows) if one.storage_gib is None else one.storage_gib)
    for name in members.keys() - {one.id for one in clusters}:
        sizes.append(largest(members[name]))
    return sizes


def _data(region: str, target: str, parts: AwsInventory, market: _Market | None) -> DataToMove:
    """`parts` holds only what is in `region`."""
    disks = Decimal(sum(d.size_gib for d in parts.disks if d.state not in {"deleting", "deleted"}))
    sizes = _database_sizes(parts.databases)
    databases = sum((Decimal(str(size)) for size in sizes if size is not None), Decimal(0))
    buckets = billing_gb(
        sum(
            one.size_bytes
            for bucket in parts.buckets
            for one in bucket.storage
            if not one.class_name.endswith("Overhead")  # charged for, but not data
        )
    )
    files = billing_gb(
        sum(f.standard_bytes + f.infrequent_bytes + f.archive_bytes for f in parts.file_systems)
    )
    total = disks + databases + buckets + files
    unknown = sum(size is None for size in sizes)
    unknown += sum(not b.storage and b.objects != 0 for b in parts.buckets)
    cost: Decimal | None = None
    if region == target:
        status = TransferStatus.SAME_REGION
    elif not total and not unknown:
        cost, status = Decimal(0), TransferStatus.PRICED
    else:
        price = market.prices.region_out(target) if market else None
        cost = price.cost(total) if price and total else None
        status = TransferStatus.NOT_PRICED if cost is None else TransferStatus.PRICED
    return DataToMove(
        region,
        disks,
        databases,
        buckets,
        files if parts.has_network else None,
        total,
        unknown,
        cost,
        status,
    )


def _rounded_data(data: DataToMove) -> DataToMove:
    return DataToMove(
        data.region,
        cents(data.disks_gb),
        cents(data.databases_gb),
        cents(data.buckets_gb),
        None if data.file_systems_gb is None else cents(data.file_systems_gb),
        cents(data.total_gb),
        data.unknown_sizes,
        None if data.transfer_cost is None else cents(data.transfer_cost),
        data.transfer_status,
    )


# ---------------------------------------------------------------------------
# The bill, and the totals
# ---------------------------------------------------------------------------


def _read_bill(
    inventory: AwsInventory, sources: set[str], priced: Container[str]
) -> tuple[Bill | None, Mapping[tuple[Service, str], Decimal]]:
    """The bill, and the real cost of what the items stand for. In a Region that is not
    in `priced`, what is priced from the bill stays "not analysed"."""
    cost = inventory.cost
    if not cost.lines:
        return None, {}
    net = all(line.net_amortized is not None for line in cost.lines)
    analysed: dict[tuple[Service, str], Decimal] = defaultdict(Decimal)
    rest: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    staying = total = Decimal(0)
    # Any other name, such as "global", is a cost that belongs to no Region.
    stay = ({status.region for status in inventory.regions} | REGION_NAMES.keys()) - sources
    for line in cost.lines:
        amount = line.amortized if line.net_amortized is None or not net else line.net_amortized
        total += amount
        if line.region in stay:
            staying += amount
        elif (
            line.region in sources
            and (service := _analysed(line))
            and (service not in _BILLED.values() or line.region in priced)
        ):
            analysed[service, line.region] += amount
        else:
            rest[line.region, line.service] += amount
    adjustments: dict[str, Decimal] = defaultdict(Decimal)
    for one in cost.adjustments:
        adjustments[one.type] += one.amount
    bill = Bill(
        month=cost.month,
        after_discounts=net,
        total=cents(total),
        not_analysed=tuple(
            NotAnalysed(region, service, cents(amount))
            for (region, service), amount in sorted(rest.items(), key=lambda r: (-r[1], r[0]))
            if amount
        ),
        staying=cents(staying),
        adjustments={name: cents(amount) for name, amount in sorted(adjustments.items())},
    )
    return bill, analysed


def _service_total(
    service: Service,
    region: str,
    items: list[_Raw],
    real: Decimal | None,
    unread: bool,
    notes: tuple[EstimateNote, ...],
    explained: Decimal | None,
) -> ServiceTotal:
    """`explained` is what the commitments in the file can save. None: a discount needs no note."""
    both = [i for i in items if i.today is not None and i.target is not None]
    today = sum((i.today or Decimal(0) for i in both), Decimal(0))
    target = sum((i.target or Decimal(0) for i in both), Decimal(0))

    # The smallest of three shares: vCPU, GB, and the list price where there is one today.
    known = sum((i.today or Decimal(0) for i in items), Decimal(0))
    shares = [
        (Decimal(sum(i.vcpu for i in both)), sum(i.vcpu for i in items)),
        (sum((i.gb for i in both), Decimal(0)), sum((i.gb for i in items), Decimal(0))),
        (today, known),
    ]
    share = min((part / whole for part, whole in shares if whole), default=None)

    gap = None
    if real is None:
        gap = EstimateGap.NO_BILL
    elif unread:
        gap = EstimateGap.PART_UNREAD
    elif real <= 0:
        gap = EstimateGap.NO_REAL_COST
    elif not today:
        stopped = len(both) == len(items) and any(Note.STOPPED in i.notes for i in items)
        gap = EstimateGap.STOPPED if stopped else EstimateGap.NOTHING_TO_COMPARE
    elif any(i.unknown for i in items):
        gap = EstimateGap.SIZE_UNKNOWN
    elif share is None or share < MIN_PRICED_SHARE:
        gap = EstimateGap.SHARE_TOO_SMALL
    elif not MIN_REAL_TO_LIST <= real / today <= MAX_REAL_TO_LIST:
        gap = EstimateGap.BILL_FAR_FROM_LIST
    elif explained is not None and (real + explained) / today < FULL_PRICE_TO_LIST:
        notes += (EstimateNote.UNKNOWN_DISCOUNT_MAY_NOT_MOVE,)
    return ServiceTotal(
        service=service,
        region=region,
        list_today=cents(today),
        list_target=cents(target),
        compared=len(both),
        not_compared=len(items) - len(both),
        real_today=None if real is None else cents(real),
        estimated_target=None
        if gap or real is None
        else Estimate(cents(real * target / today), notes),
        priced_share=None if share is None else share.quantize(_SHARE, rounding=ROUND_HALF_UP),
        estimate_gap=gap,
    )


def no_estimate(plan: MovePlan) -> NoEstimate | None:
    """None when the services with an estimate carry enough of the real cost to speak for all."""
    if plan.bill is None:
        return NoEstimate.NO_BILL
    costs = [(max(one.real_today or Decimal(0), Decimal(0)), one) for one in plan.services]
    whole = sum((cost for cost, _ in costs), Decimal(0))
    if not whole:
        return NoEstimate.NO_REAL_COST
    estimated = sum((cost for cost, one in costs if one.estimated_target), Decimal(0))
    return NoEstimate.SHARE_TOO_SMALL if estimated < whole * MIN_PRICED_SHARE else None


def _affected(commitments: Iterable[Commitment], to: MoveChoices) -> tuple[AffectedCommitment, ...]:
    found = []
    for one in commitments:
        if one.region is not None and one.region not in to.source_regions:
            continue
        # Compute and SageMaker plans have no Region and follow the usage to any other.
        regional = (
            one.kind != "savings_plan" or one.region is not None or one.description == "EC2Instance"
        )
        tied = []
        if regional and one.region != to.target_region:
            tied.append(TiedTo.REGION)
        if not to.same_account:
            tied.append(TiedTo.ACCOUNT)
        if tied:
            found.append(AffectedCommitment(one, tuple(tied)))
    never = datetime.max.replace(tzinfo=UTC)
    return tuple(
        sorted(
            found,
            key=lambda a: (
                a.commitment.ends_at or never,
                a.commitment.kind,
                a.commitment.description,
                a.commitment.region or "",
                a.commitment.product or "",
                a.commitment.count or 0,
                a.commitment.hourly_commitment or 0,
                a.commitment.payment,
            ),
        )
    )


def _discounts(commitment: Commitment) -> set[Service]:
    """What the commitment can make cheaper. An unknown plan can be about anything."""
    if commitment.kind == "reserved_server":
        return {Service.SERVERS}
    if commitment.kind == "reserved_database":
        return {Service.DATABASES}
    plans = {
        "Compute": {Service.SERVERS},
        "EC2Instance": {Service.SERVERS},
        "Database": {Service.DATABASES},
        "SageMaker": set(),
    }
    return plans.get(commitment.description, {Service.SERVERS, Service.DATABASES})


def _covers(commitment: Commitment, service: Service, region: str) -> bool:
    return service in _discounts(commitment) and commitment.region in {None, region}


def _explained(
    service: Service, region: str, inventory: AwsInventory, items: Iterable[_Raw]
) -> Decimal | None:
    """USD a month that the commitments in the file can take off the list price. A reservation can
    do so only for the size units it has, and only for machines of its family."""
    if service is Service.SERVERS:
        types = {s.id: s.type for s in inventory.servers if s.region == region}
    elif service is Service.DATABASES:
        types = {d.id: d.class_name or "" for d in inventory.databases if d.region == region}
    else:
        return None  # commitments discount servers and databases only
    saved = Decimal(0)
    bought: dict[str, int] = defaultdict(int)
    for one in inventory.commitments:
        if not _covers(one, service, region):
            continue
        if one.kind.startswith("reserved"):
            bought[family(one.description)] += (size_units(one.description) or 1) * (one.count or 1)
        else:
            replaced = (one.hourly_commitment or 0) / (1 - COMMITMENT_DISCOUNT)
            saved += replaced * COMMITMENT_DISCOUNT * HOURS_PER_MONTH
    units: dict[str, int] = defaultdict(int)
    listed: dict[str, Decimal] = defaultdict(Decimal)
    for item in items:
        name = types.get(item.id)
        if name and item.today:
            units[family(name)] += size_units(name) or 1
            listed[family(name)] += item.today
    for name, count in bought.items():
        if units[name]:
            share = min(Decimal(count) / units[name], Decimal(1))
            saved += listed[name] * share * COMMITMENT_DISCOUNT
    return saved


def _estimate_notes(
    service: Service, region: str, affected: Iterable[AffectedCommitment], unread: bool
) -> tuple[EstimateNote, ...]:
    notes = []
    if any(_covers(a.commitment, service, region) for a in affected):
        notes.append(EstimateNote.DISCOUNT_MAY_NOT_MOVE)
    if unread and service in {Service.SERVERS, Service.DATABASES}:
        notes.append(EstimateNote.COMMITMENTS_UNREAD)
    return tuple(notes)


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def _in_region(inventory: AwsInventory, region: str) -> AwsInventory:
    return replace(
        inventory,
        regions=tuple(r for r in inventory.regions if r.region == region),
        servers=tuple(s for s in inventory.servers if s.region == region),
        disks=tuple(d for d in inventory.disks if d.region == region),
        databases=tuple(d for d in inventory.databases if d.region == region),
        buckets=tuple(b for b in inventory.buckets if b.region == region),
        commitments=(),
        file_systems=tuple(f for f in inventory.file_systems if f.region == region),
    )


def _needs(billed: set[Service]) -> tuple[NotIncluded, ...]:
    """What the bill has a cost for is not named as missing."""
    network = {Service.LOAD_BALANCERS, Service.NAT_GATEWAYS, Service.ADDRESSES}
    there = {
        NotIncluded.SNAPSHOTS: Service.SNAPSHOTS in billed,
        NotIncluded.NETWORK: bool(network & billed),
        NotIncluded.TARGET_TRANSFER: Service.TRANSFER in billed,
    }
    return tuple(_WITH_THE_BILL[one] if there.get(one) else one for one in NOT_PRICED_NEEDS)


def plan_move(
    inventory: AwsInventory, prices: Mapping[str, ServicePrices], choices: MoveChoices
) -> MovePlan:
    """Compare today with the target. `prices` needs the target and every source Region in use.

    Raises ValueError when the choices do not fit the file or a price file is missing.
    """
    with localcontext(CONTEXT):
        return _plan(inventory, prices, choices)


def _plan(
    inventory: AwsInventory, prices: Mapping[str, ServicePrices], choices: MoveChoices
) -> MovePlan:
    sources = sorted(choices.source_regions)
    known = {r.region for r in inventory.regions} | {b.region for b in inventory.buckets}
    if not known.issuperset(sources):
        raise ValueError("a source Region of the move is not in the inventory")
    parts = {region: _in_region(inventory, region) for region in sources}
    used = resource_regions(inventory) & set(sources)
    for region in used | {choices.target_region}:
        if region not in prices or prices[region].region != region:
            raise ValueError("the price file of a Region is missing")
    markets = {region: _Market(prices[region]) for region in used | {choices.target_region}}

    estate = _Estate(markets, markets[choices.target_region])
    raw = [estate.server(s) for p in parts.values() for s in p.servers]
    raw += [estate.disk(d) for p in parts.values() for d in p.disks]
    raw += [r for p in parts.values() for r in estate.databases(p.databases)]
    raw += estate.buckets(b for p in parts.values() for b in p.buckets)
    # An older file does not say which of these exist, so there they are a cost and no more.
    from_bill = markets.keys() & parts.keys() if inventory.has_network else set()
    # What was free last month is free at the target too, so it has no part in the ratio.
    raw += [
        estate.billed(usage)
        for usage in read_usage(inventory).values()
        if usage.region in from_bill and usage.amount > 0
    ]
    order = list(Service)
    raw.sort(key=lambda i: (order.index(i.service), i.region, i.id, i.cluster, i.today or 0))

    bill, real = _read_bill(inventory, set(sources), from_bill)
    unread = {
        status.region: tuple(sorted(status.unread))
        for status in sorted(inventory.regions, key=lambda r: r.region)
        if status.unread and status.region in parts
    }
    lost_buckets = tuple(sorted(b.name for b in inventory.buckets if b.region is None))
    rows: dict[tuple[Service, str], list[_Raw]] = defaultdict(list)
    for item in raw:
        rows[item.service, item.region].append(item)
    affected = _affected(inventory.commitments, choices)
    services = tuple(
        _service_total(
            service,
            region,
            rows.get((service, region), []),
            None if bill is None else real.get((service, region), Decimal(0)),
            # A bucket without its Region can be in any of them, and be the largest one.
            (service not in _BILLED.values() and service in unread.get(region, ()))
            or (service is Service.BUCKETS and bool(lost_buckets)),
            _estimate_notes(service, region, affected, "commitments" in unread.get(region, ())),
            _explained(service, region, inventory, rows.get((service, region), [])),
        )
        for service in Service
        for region in sources
        if (service, region) in rows or (service, region) in real
    )
    both = [i for i in raw if i.today is not None and i.target is not None]

    data = [_data(r, choices.target_region, p, markets.get(r)) for r, p in parts.items()]
    transfers = [d.transfer_cost for d in data if d.transfer_cost is not None]
    # Traffic goes to one of the two sides.
    twice = [i for i in raw if i.service is not Service.TRANSFER]
    at_target = [i.target for i in twice if i.target is not None]
    days = choices.both_sides_days
    overlap = sum(at_target, Decimal(0)) * days / DAYS_PER_MONTH
    same_region = choices.target_region in parts
    return MovePlan(
        items=tuple(item.rounded() for item in raw),
        services=services,
        list_today=cents(sum((i.today or Decimal(0) for i in both), Decimal(0))),
        list_target=cents(sum((i.target or Decimal(0) for i in both), Decimal(0))),
        bill=bill,
        blockers=estate.blockers(),
        data=tuple(map(_rounded_data, data)),
        transfer_total=cents(sum(transfers, Decimal(0))) if transfers else None,
        both_sides=BothSides(
            days=days,
            cost=cents(overlap) if at_target or not twice or not days else None,
            not_priced=len(twice) - len(at_target),
        ),
        commitments=affected,
        gaps=Gaps(
            unread=unread,
            bill_status=inventory.cost.status,
            bill_warnings=inventory.cost.warnings,
            buckets_without_region=lost_buckets,
            buckets_not_measured=sum(Reason.NOT_MEASURED in i.reasons for i in raw),
            not_priced_needs=_needs({service for service, _ in real}),
            same_region_not_priced=SAME_REGION_NOT_PRICED if same_region else (),
        ),
        customer_presentable=all(
            m.prices.source == AWS_PRICE_LIST_SOURCE for m in markets.values()
        ),
    )
