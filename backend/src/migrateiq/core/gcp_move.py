"""What a Google Cloud estate costs today, what replaces it on AWS, and what that costs.

Pure: the caller gives the inventory and the two price files of the target Region. The cost of today
is only that of the customer's own bill. The rules, Google's figures with their pages, and the
limits: docs/gcp-move.md.

An AWS amount of None is "not priced", with a reason beside it, and never zero. AWS amounts are USD
a month. Amounts are rounded once, when the result is built, so a total can differ by a cent from
the sum of its items.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final

from migrateiq.core.aws_costs import MIN_HISTORY_HOURS, disk_items, list_disk
from migrateiq.core.aws_move import (
    CONTEXT,
    NOT_PRICED_NEEDS,
    billing_gb,
    candidates,
    cents,
    tier_share,
)
from migrateiq.core.estate_move import (
    MAX_DATABASE_GIB,
    Comparison,
    CurrencyTotal,
    NotAnalysed,
    RawItem,
    Rds,
    check_cost,
    compare,
    gp3_iops,
    known_sum,
    not_analysed,
    optional_cents,
    price_servers,
    ran_part_time,
    rds_speed,
    server_price,
    sum_of,
    totals,
    volume,
)
from migrateiq.core.estate_move import MoveItem as GcpMoveItem
from migrateiq.core.gcp_inventory import (
    LAST_DAY_OF_CHANGES,
    WARNING_MONTH_INCOMPLETE,
    AlloyDbCluster,
    AlloyDbInstance,
    BillingAccount,
    Bucket,
    Commitment,
    CostLine,
    GcpDisk,
    GcpInventory,
    GcpServer,
    GcpSummary,
    NodeGroup,
    PriceItem,
    SpannerInstance,
    SqlInstance,
    summarise,
)
from migrateiq.core.inventory import Environment, Server
from migrateiq.core.price_snapshot import SnapshotPricingProvider
from migrateiq.core.pricing import Architecture, Category, OsFamily, PricingProvider
from migrateiq.core.service_prices import Deployment, ServicePrices, TieredPrice
from migrateiq.core.sizing import (
    BURSTABLE_BASELINE_PCT,
    FLEX_SUFFIX,
    HOURS_PER_MONTH,
    PREVIOUS_GENERATION_FAMILIES,
    classify_os,
)

__all__ = ["GcpMoveItem", "GcpMovePlan", "has_usable_bill", "plan_gcp_move"]


class Kind(StrEnum):
    """The values are the names of the lists in the file. The instances of AlloyDB are in the item
    of their cluster."""

    SERVER = "servers"
    DISK = "disks"
    SQL = "sql_instances"
    ALLOYDB = "alloydb_clusters"
    SPANNER = "spanner_instances"
    BUCKET = "buckets"
    NODE_GROUP = "node_groups"


class Reason(StrEnum):
    """Why an item is not compared. Without an AWS price it has at least one of the first group."""

    STOPPED = "stopped"
    SOLE_TENANT = "sole_tenant"
    GPU = "gpu"
    WINDOWS_ON_ARM = "windows_on_arm"
    SIZE_UNKNOWN = "size_unknown"
    DISK_TYPE_UNKNOWN = "disk_type_unknown"
    PERFORMANCE_UNKNOWN = "performance_unknown"
    TOO_MANY_SERVERS = "too_many_servers"  # more than one volume can be attached to
    EDITION_UNKNOWN = "edition_unknown"
    STORAGE_UNKNOWN = "storage_unknown"
    TEMPORARY_COPY = "temporary_copy"  # of a database, for a change of its version
    NO_INSTANCES = "no_instances"
    APPLICATION_CHANGE = "application_change"  # Spanner has no equal
    TOO_LARGE = "too_large"
    TOO_FAST = "too_fast"
    NO_OBJECTS = "no_objects"
    CLASS_NOT_MAPPED = "class_not_mapped"
    NOT_PRICED = "not_priced"  # it has a mapping, and the price file has no price for it

    NEW = "created_after_the_month_began"
    NO_COST = "no_cost"  # none in the file for last month, or zero or less
    BILL_INCOMPLETE = "bill_incomplete"  # the bill does not have the whole month
    TWO_BILLS = "two_bills"  # it changed its billing account in the month
    COMMITMENT_FEE_MISSING = "commitment_fee_missing"  # it looks cheaper than it is
    CHANGED = "changed_since_the_bill"  # the bill is for another type or size than it has now
    DISCOUNT_NOT_FINAL = "discount_not_final"  # Google can still add its sustained use discount
    PRICE_FAR_BELOW_COST = "price_far_below_cost"  # more in the cost than the price is for
    ZONE_COPIES = "zone_copies"  # of a disk
    STORAGE_POOL = "storage_pool"
    SECOND_REGION = "second_region"


class Note(StrEnum):
    """What a reader must know about an amount."""

    COMMITMENT_FEE = "commitment_fee_spread"
    DISCOUNT_SPREAD = "discount_spread"
    STATE_UNKNOWN = "state_unknown"
    PART_TIME = "ran_part_of_the_time"
    SHORT_HISTORY = "short_history"
    SMALLER = "made_smaller"  # than it is today, because it uses less
    ALLOCATED = "sized_on_allocated"
    FULL_CORES = "full_core_vcpus"  # counted twice: two vCPUs of AWS are one core
    NO_DISK = "no_disk_in_file"  # what its root disk costs is in no figure
    SHARED_CORE = "shared_core"
    SPOT = "spot_at_on_demand_price"
    LOCAL_SSD = "local_ssd_not_priced"
    KUBERNETES = "kubernetes_node"
    MANAGED_GROUP = "managed_group"
    NEW_LICENCE_COST = "new_licence_cost"  # the customer owns a licence, and AWS charges for one
    OS_LICENCE = "os_licence_not_priced"
    DATABASE_LICENCE = "database_licence_not_priced"
    OS_UNKNOWN = "os_unknown"
    NO_SAVINGS_PLAN = "no_savings_plan_price"
    UNATTACHED = "unattached"
    SPEED_FROM_SIZE = "speed_from_size"
    LOWER_PERFORMANCE = "lower_performance"
    SHARED = "shared_by_several_servers"
    ENTERPRISE_PLUS = "enterprise_plus"
    OLD_VERSION = "old_version"  # AWS can charge for its extended support
    REPLICA = "replica"
    SQL_SERVER = "check_sql_server"
    STORAGE_ABOVE_LIMIT = "storage_above_limit"
    PERFORMANCE_NOT_INCLUDED = "performance_not_included"
    CHECK_FEATURES = "check_alloydb_features"
    SOME_STOPPED = "some_instances_stopped"
    MINIMUM_OBJECT_SIZE = "minimum_object_size"  # S3 bills an object as at least 128 KB
    ARCHIVE_CAN_BE_CHEAPER = "archive_can_be_cheaper"  # with hours of waiting


class OtherCost(StrEnum):
    """What the bill has besides the use of last month. The first five are the kinds of the file."""

    TAX = "tax"
    EARLIER_MONTH = "earlier_month"
    ADJUSTMENT = "adjustment"
    ROUNDING = "rounding"
    OTHER = "other"
    COMMITMENT_UNUSED = "commitment_fees_unused"
    COMMITMENT_NOT_ASSIGNED = "commitment_fees_not_assigned"
    DISCOUNT_NOT_ASSIGNED = "discounts_not_assigned"
    ONE_TIME_CREDITS = "one_time_credits"
    NO_PRICE_ITEM = "no_price_item"


class AlsoNotPriced(StrEnum):
    """Besides NOT_PRICED_NEEDS of an AWS move."""

    BOTH_SIDES = "both_sides_at_the_same_time"
    DATA_OUT_OF_GOOGLE = "data_out_of_google"


NOT_PRICED: Final[tuple[StrEnum, ...]] = (*NOT_PRICED_NEEDS, *AlsoNotPriced)


class NoSaving(StrEnum):
    NO_BILL = "no_bill"
    BILL_WITHOUT_RESOURCES = "bill_without_resources"
    BILL_INCOMPLETE = "bill_incomplete"
    NOTHING_COMPARED = "nothing_compared"
    NO_USD = "no_usd"
    SHARE_TOO_SMALL = "share_too_small"


@dataclass(frozen=True, slots=True)
class GcpDataToMove:
    """An upper estimate for one copy, except for what `unknown_sizes` counts."""

    disks_gb: Decimal
    databases_gb: Decimal
    buckets_gb: Decimal
    total_gb: Decimal
    unknown_sizes: int


@dataclass(frozen=True, slots=True)
class CountedService:
    """Resources that only the bill names."""

    service: str
    count: int


@dataclass(frozen=True, slots=True)
class GcpMovePlan:
    target_region: str
    items: tuple[GcpMoveItem, ...]
    totals: tuple[CurrencyTotal, ...]
    not_analysed: tuple[NotAnalysed, ...]  # by the name of the service
    other_costs: tuple[NotAnalysed, ...]  # by OtherCost
    counted: tuple[CountedService, ...]
    # The customer pays them until they end, also after a move. The first to end is first.
    commitments: tuple[Commitment, ...]
    spend_based_commitments: bool  # the bill has fees of them. The file cannot have their end
    comparison: Comparison
    # Everything with an AWS price, compared or not.
    aws_on_demand: Decimal | None
    aws_savings_plan: Decimal | None
    without_aws_price: int
    data: GcpDataToMove
    not_priced: tuple[StrEnum, ...]
    summary: GcpSummary  # with the warnings of the file and its unread parts
    estimated: bool  # always False until there are list prices of Google: see `has_usable_bill`
    customer_presentable: bool


@dataclass(slots=True)
class _Raw(RawItem):
    billing_account: str | None = None
    windows_fee: bool = False  # the AWS price has the licence that Google bills
    sustained_use: bool = False  # Google gives its sustained use discount for this server
    # What the name of a price item can show, and the values that fit what the item is today.
    now: Mapping[str, Set[str]] = field(default_factory=dict)
    # The use that was billed, before credits, and the part of it for something else than `now`.
    billed_use: Decimal = Decimal(0)
    billed_for_other: Decimal = Decimal(0)


def _raw(kind: Kind, one: GcpServer | GcpDisk | SqlInstance | NodeGroup) -> _Raw:
    return _Raw(kind, one.id, one.region, (one.id,), frozenset({one.id}), (one.created_at,))


# ---------------------------------------------------------------------------
# Servers
# ---------------------------------------------------------------------------

# The vCPU that a shared-core type may use all the time, by the end of its name.
_SHARED_VCPU: Final = {
    "f1-micro": Decimal("0.2"),
    "g1-small": Decimal("0.5"),
    "micro": Decimal("0.25"),
    "small": Decimal("0.5"),
    "medium": Decimal(1),
}
_SHARED_TYPE = re.compile(r"(f1-micro|g1-small)|e2-(?:custom-)?(micro|small|medium)(?:-.*)?")
_SUSTAINED_USE_SERIES: Final = {"n1", "n2", "n2d", "c2", "m1", "m2", "f1", "g1", "custom"}
# A vCPU is a full core here (`compute/docs/cpu-platforms`). On AWS it is mostly half of one. Arm is
# not in the list, because a vCPU of Graviton is a full core too.
_FULL_CORE_SERIES: Final = {"t2d", "h3", "h4d"}
# Google alone names servers like this: the nodes of a cluster, also of Autopilot.
_NODE_NAME = re.compile(r"gk[e3]-")
# The custom machines of these have price items of their own.
_CUSTOM_SERIES: Final = {"n1", "n2", "n2d", "n4", "e2"}
_PAID_LINUX: Final = {"rhel-cloud", "rhel-sap-cloud", "suse-cloud", "suse-sap-cloud"}
_SQL_SERVER: Final = {"windows-sql-cloud", "linux-sql-cloud"}


def _paid_licences(server: GcpServer) -> dict[str, list[str]]:
    """Project to names, without those that the customer brings."""
    found: dict[str, list[str]] = defaultdict(list)
    for licence in server.licences:
        project, _, name = licence.partition("/")
        if not name.endswith("-byol") and "-byos" not in name:
            found[project].append(name)
    return found


def _os_text(server: GcpServer, paid: Mapping[str, object]) -> str:
    """What `classify_os` needs to see Windows, and a Linux with a licence."""
    if server.os == "unknown" and server.architecture != "arm64":
        return "unknown"
    if server.os == "windows":
        return "windows"
    return "linux suse rhel" if _PAID_LINUX.intersection(paid) else "ubuntu"


def _why_no_size(server: GcpServer) -> Reason | None:
    if server.state in ("stopped", "suspended"):
        return Reason.STOPPED
    if server.sole_tenant:
        return Reason.SOLE_TENANT
    if server.gpus:
        return Reason.GPU
    if server.vcpus is None or server.memory_gib is None:
        return Reason.SIZE_UNKNOWN
    if server.architecture == "arm64" and server.os == "windows":
        return Reason.WINDOWS_ON_ARM
    return None


def _series(server: GcpServer) -> str:
    series = server.machine_type.split("-")[0]
    return "n1" if series == "custom" else series


def _server_now(server: GcpServer) -> dict[str, Set[str]]:
    series = _series(server)
    now: dict[str, Set[str]] = {"series": {series, "m1"} if series == "m2" else {series}}
    if not server.custom:
        now["custom"] = {"no"}
    elif series in _CUSTOM_SERIES and not server.shared_core:
        now["custom"] = {"yes"}
    return now


def _server(server: GcpServer, inventory: GcpInventory, with_disk: set[str]) -> _Raw:
    raw = _raw(Kind.SERVER, server)
    reason = _why_no_size(server)
    if reason:
        raw.reasons.add(reason)
    paid = _paid_licences(server)
    windows = server.os == "windows"
    raw.windows_fee = windows and "windows-cloud" in paid
    raw.now = _server_now(server)
    raw.sustained_use = server.machine_type.split("-")[0] in _SUSTAINED_USE_SERIES
    used = [one.hours for one in (server.cpu, server.memory) if one]
    sql = [name for project in _SQL_SERVER for name in paid.get(project, ())]
    for note, applies in {
        Note.STATE_UNKNOWN: server.state == "other",
        Note.PART_TIME: server.state == "running"
        and ran_part_time(server.created_at, (server.cpu, server.memory), inventory.collected_at),
        Note.SHORT_HISTORY: bool(used) and min(used) < MIN_HISTORY_HOURS,
        Note.NO_DISK: server.id not in with_disk,
        Note.SHARED_CORE: server.shared_core,
        Note.SPOT: server.spot,
        Note.LOCAL_SSD: server.local_ssd_gib > 0,
        Note.KUBERNETES: server.kubernetes or _NODE_NAME.match(server.name) is not None,
        Note.FULL_CORES: _series(server) in _FULL_CORE_SERIES,
        Note.MANAGED_GROUP: server.managed_group is not None,
        Note.NEW_LICENCE_COST: windows and not raw.windows_fee,
        Note.DATABASE_LICENCE: any("express" not in name for name in sql),
        Note.OS_LICENCE: not windows and bool(_PAID_LINUX.intersection(paid)),
        Note.OS_UNKNOWN: server.os == "unknown",
    }.items():
        if applies:
            raw.notes.add(note)
    return raw


class _SharedCore:
    """The cheapest type for a server that may use only a part of a vCPU all the time.

    Google's CPU figure of such a server has no clear meaning, so it is not used, and the memory
    stays as it is."""

    def __init__(self, sizes: PricingProvider, prices: ServicePrices) -> None:
        self._sizes, self._prices = sizes, prices
        self._types = []
        for one in sizes.instance_types():
            baselines = BURSTABLE_BASELINE_PCT.get(one.family, {})
            percent = baselines.get(one.name.partition(".")[2])
            if (
                one.family in PREVIOUS_GENERATION_FAMILIES
                or one.family.endswith(FLEX_SUFFIX)
                or (percent is None and one.category is Category.BURSTABLE)
            ):
                continue
            always = Decimal(one.vcpu) * (Decimal(100) if percent is None else percent) / 100
            self._types.append((always, one))

    def price(self, raw: _Raw, server: GcpServer, system: OsFamily) -> None:
        shape = _SHARED_TYPE.fullmatch(server.machine_type)
        if shape is None:
            raw.reasons.add(Reason.SIZE_UNKNOWN)
            return
        wanted = _SHARED_VCPU[shape[1] or shape[2]]
        arm = server.architecture == "arm64"
        found = []
        for always, one in self._types:
            if (
                (one.architecture is Architecture.ARM64) == arm
                and always >= wanted
                and one.memory_gb >= (server.memory_gib or 0)
                and (price := self._sizes.instance_price(one.name, system))
            ):
                found.append((price.on_demand_hourly, one.name))
        if not found:
            raw.reasons.add(Reason.NOT_PRICED)
            return
        hourly, name = min(found)
        server_price(raw, name, hourly * HOURS_PER_MONTH, system, self._prices)


_UNSURE_SERVER: Final = {
    Note.PART_TIME,
    Note.NO_DISK,
    Note.ALLOCATED,
    Note.SHORT_HISTORY,
    Note.SHARED_CORE,
    Note.LOCAL_SSD,
    Note.OS_LICENCE,
    Note.DATABASE_LICENCE,
    Note.OS_UNKNOWN,
}


def _servers(inventory: GcpInventory, prices: ServicePrices, sizes: PricingProvider) -> list[_Raw]:
    found = []
    x86: list[tuple[RawItem, Server]] = []
    arm: list[tuple[RawItem, Server]] = []
    with_disk = {server for disk in inventory.disks for server in disk.attached_to}
    shared = _SharedCore(sizes, prices)
    for server in inventory.servers:
        raw = _server(server, inventory, with_disk)
        found.append(raw)
        if raw.reasons or server.vcpus is None or server.memory_gib is None:
            continue
        text = _os_text(server, _paid_licences(server))
        if server.shared_core:
            shared.price(raw, server, classify_os(text).family)
            continue
        (arm if server.architecture == "arm64" else x86).append(
            (
                raw,
                Server(
                    name=server.name,
                    os=text,
                    vcpu=server.vcpus,
                    memory_gb=server.memory_gib,
                    storage_gb=0.0,  # disks are items of their own
                    cpu_utilisation_pct=server.cpu.p95 if server.cpu else None,
                    memory_utilisation_pct=server.memory.p95 if server.memory else None,
                    environment=Environment.UNSPECIFIED,
                ),
            )
        )
    price_servers(x86, arm, prices, sizes)
    for raw in found:
        raw.low = bool(raw.notes & _UNSURE_SERVER)
    return found


# ---------------------------------------------------------------------------
# Disks
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _FromSize:
    """A speed that follows from the size: a base, a part for each GiB, and the most."""

    iops: tuple[int, Decimal, int]
    mibps: tuple[int, Decimal, int]

    def of(self, size_gib: int) -> tuple[int, int]:
        iops, mibps = (
            min(math.ceil(base + each * size_gib), most)
            for base, each, most in (self.iops, self.mibps)
        )
        return iops, mibps


# The higher one of reading and writing. The size of the server can lower them, which we do not
# take off, so the AWS price is never too low for it.
_FROM_SIZE: Final[Mapping[str, _FromSize]] = {
    "pd-standard": _FromSize((0, Decimal("1.5"), 15_000), (0, Decimal("0.12"), 1_200)),
    "pd-balanced": _FromSize((3_000, Decimal(6), 80_000), (140, Decimal("0.28"), 1_200)),
    "pd-ssd": _FromSize((6_000, Decimal(30), 100_000), (240, Decimal("0.48"), 1_200)),
}
# Provisioned IOPS to MiB/s, and provisioned MiB/s to IOPS, where only one of them is provisioned.
_MIBPS_OF_IOPS: Final[Mapping[str, Callable[[int], int]]] = {
    "pd-extreme": lambda iops: min(math.ceil(iops / 4), 4_000),
    "hyperdisk-extreme": lambda iops: min(math.ceil(iops / 4), 5_000),
}
_IOPS_OF_MIBPS: Final[Mapping[str, Callable[[int], int]]] = {
    "hyperdisk-throughput": lambda mibps: min(mibps * 4, 9_600),
    "hyperdisk-ml": lambda mibps: mibps * 16,
}
_BOTH_PROVISIONED: Final = {"hyperdisk-balanced", "hyperdisk-balanced-high-availability"}
MAX_SERVERS_PER_VOLUME: Final = 16  # io2 with Multi-Attach. Not checked (docs/gcp-move.md)


def _speed(disk: GcpDisk) -> tuple[int | None, int | None] | None:
    """IOPS and MiB/s. None for a type that we do not know."""
    if disk.type in _FROM_SIZE:
        return _FROM_SIZE[disk.type].of(disk.size_gib)
    iops, mibps = disk.iops, disk.throughput_mibps
    if disk.type in _MIBPS_OF_IOPS:
        return iops, None if iops is None else _MIBPS_OF_IOPS[disk.type](iops)
    if disk.type in _IOPS_OF_MIBPS:
        return None if mibps is None else _IOPS_OF_MIBPS[disk.type](mibps), mibps
    return (iops, mibps) if disk.type in _BOTH_PROVISIONED else None


def _disk(disk: GcpDisk, prices: ServicePrices) -> _Raw:
    raw = _raw(Kind.DISK, disk)
    raw.now = {"type": {disk.type}}
    shared = len(disk.attached_to) > 1
    if not disk.attached_to:
        raw.notes.add(Note.UNATTACHED)
    if shared:
        raw.notes.add(Note.SHARED)
    if len(disk.zones) > 1:
        raw.reasons.add(Reason.ZONE_COPIES)
    if disk.in_storage_pool:
        raw.reasons.add(Reason.STORAGE_POOL)
    if disk.type in _FROM_SIZE:
        raw.notes.add(Note.SPEED_FROM_SIZE)
    speed = _speed(disk)
    if speed is None:
        raw.reasons.add(Reason.DISK_TYPE_UNKNOWN)
        return raw
    if len(disk.attached_to) > MAX_SERVERS_PER_VOLUME:
        raw.reasons.add(Reason.TOO_MANY_SERVERS)
        return raw
    iops, mibps = speed
    formula = _FROM_SIZE.get(disk.type)
    if formula and iops is not None and not shared:
        # The base is one for all disks of a server, and most small disks never use it. When only
        # the base is too fast for gp3, the volume is gp3 at its limit, not an io2 many times the
        # price.
        limit = gp3_iops(disk.size_gib)
        if iops > limit >= math.ceil(formula.iops[1] * disk.size_gib):
            iops = limit
            raw.notes.add(Note.LOWER_PERFORMANCE)
    found = volume(disk.size_gib, iops, mibps, shared)
    if isinstance(found, str):
        raw.reasons.add(found)
        return raw
    target, iops, mibps = found
    raw.on_demand = list_disk(prices, disk_items(target, disk.size_gib, iops, mibps))
    if raw.on_demand is None:
        raw.reasons.add(Reason.NOT_PRICED)
    else:
        raw.target = target
    return raw


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------

_ENGINES: Final[Mapping[str, tuple[str, str | None]]] = {
    "postgresql": ("postgres", None),
    "mysql": ("mysql", None),
    "EXPRESS": ("sqlserver-ex", "license-included"),
    "WEB": ("sqlserver-web", "license-included"),
    "STANDARD": ("sqlserver-se", "license-included"),
    "ENTERPRISE": ("sqlserver-ee", "license-included"),
}
# AWS charges more for each vCPU of these. The list is not checked (docs/gcp-move.md).
_OLD_VERSION = re.compile(r"MYSQL_(?:5_\d|8_0)(?:_.*)?|POSTGRES_(?:9_\d|1[0-3])")


def _sql(one: SqlInstance, rds: Rds) -> _Raw:
    raw = _raw(Kind.SQL, one)
    raw.now = {"shared": {"yes" if one.shared_core else "no"}}
    if one.role != "read_pool":
        raw.now["copies"] = {"regional" if one.standby else "zonal"}
    if one.edition is not None:
        raw.now["edition"] = {one.edition}
    if one.vcpus is not None:
        raw.now["vcpus"] = {str(one.vcpus)}
    raw.multi_az = one.standby
    server = one.engine == "sqlserver"
    engine = _ENGINES.get(one.version.rpartition("_")[2] if server else one.engine)
    vcpus = 1 if one.vcpus is None and one.shared_core else one.vcpus
    included = rds_speed(engine[0] if engine else "", Decimal(one.storage_gib or 0))
    raw.low = server or bool(_OLD_VERSION.fullmatch(one.version))
    for note, applies in {
        Note.STATE_UNKNOWN: one.state == "other",
        Note.SHARED_CORE: one.shared_core,
        Note.ENTERPRISE_PLUS: one.edition == "enterprise_plus",
        Note.OLD_VERSION: raw.low and not server,
        Note.REPLICA: one.role in ("read_replica", "read_pool"),
        Note.SQL_SERVER: server,
        Note.STORAGE_ABOVE_LIMIT: (one.storage_gib or 0) > MAX_DATABASE_GIB,
        Note.PERFORMANCE_NOT_INCLUDED: (one.iops or 0) > included[0]
        or (one.throughput_mibps or 0) > included[1],
    }.items():
        if applies:
            raw.notes.add(note)
    raw.low |= not raw.notes.isdisjoint({Note.STORAGE_ABOVE_LIMIT, Note.PERFORMANCE_NOT_INCLUDED})
    if one.state == "stopped":
        raw.reasons.add(Reason.STOPPED)
    elif one.role == "green":
        raw.reasons.add(Reason.TEMPORARY_COPY)
    elif engine is None:
        raw.reasons.add(Reason.EDITION_UNKNOWN)
    elif vcpus is None or one.memory_gib is None:
        raw.reasons.add(Reason.SIZE_UNKNOWN)
    elif one.storage_gib is None:
        raw.reasons.add(Reason.STORAGE_UNKNOWN)
    else:
        memory = Decimal(str(one.memory_gib))
        storage = Decimal(one.storage_gib)
        rds.price(raw, engine, Decimal(vcpus), memory, storage, one.shared_core)
        if raw.on_demand is not None:
            # Each node of a read pool is an instance with its own copy.
            raw.count = one.nodes
            raw.on_demand *= one.nodes
    return raw


class _Aurora:
    """PostgreSQL with I/O-Optimized, which has no price for each request either."""

    def __init__(self, prices: ServicePrices) -> None:
        engine, deployment = "aurora-postgresql", Deployment.IO_OPTIMIZED
        found = candidates(
            prices.database_classes(),
            prices.database_size,
            lambda name: prices.database_on_demand(name, engine, None, deployment),
        )
        self._classes = sorted(
            (one for one in found if not one.traits.shared_cpu),
            key=lambda one: (one.price, one.name),
        )
        self._storage = prices.database_storage(engine, deployment, "storage_gb_month")

    def item(self, cluster: AlloyDbCluster, instances: Sequence[AlloyDbInstance]) -> _Raw:
        running = [one for one in instances if one.state != "stopped"]
        raw = _Raw(
            Kind.ALLOYDB,
            cluster.id,
            cluster.region,
            (cluster.id, *(one.id for one in instances)),
            frozenset({cluster.id, *(one.id for one in running)}),
            (cluster.created_at, *(one.created_at for one in running)),
            low=True,
            notes={Note.CHECK_FEATURES},
        )
        if len(running) < len(instances):
            raw.notes.add(Note.SOME_STOPPED)
        if any(one.state == "other" for one in (cluster, *running)):
            raw.notes.add(Note.STATE_UNKNOWN)
        if cluster.role == "secondary":
            raw.reasons.add(Reason.SECOND_REGION)
        if cluster.state == "stopped" or (instances and not running):
            raw.reasons.add(Reason.STOPPED)
        elif not instances:
            raw.reasons.add(Reason.NO_INSTANCES)
        elif cluster.storage_used_bytes is None:
            raw.reasons.add(Reason.STORAGE_UNKNOWN)
        else:
            self._price(raw, running, cluster.storage_used_bytes)
        return raw

    def _price(self, raw: _Raw, running: Sequence[AlloyDbInstance], used: int) -> None:
        if not self._classes or not isinstance(self._storage, TieredPrice):
            raw.reasons.add(Reason.NOT_PRICED)
            return
        nodes, largest, compute = 0, self._classes[0], Decimal(0)
        for one in running:
            if one.vcpus is None or one.memory_gib is None:
                raw.reasons.add(Reason.SIZE_UNKNOWN)
                return
            fitting = (
                own
                for own in self._classes
                if own.vcpu >= one.vcpus and own.memory_gib >= Decimal(str(one.memory_gib))
            )
            cheapest = next(fitting, None)
            if cheapest is None:
                raw.reasons.add(Reason.TOO_LARGE)
                return
            # The standby of a primary is a second instance, as in Aurora.
            count = 2 if one.standby else one.nodes
            nodes += count
            compute += cheapest.price * count
            largest = max(largest, cheapest, key=lambda own: own.price)
        raw.target, raw.count = largest.name, nodes
        raw.multi_az = nodes > 1
        raw.on_demand = compute * HOURS_PER_MONTH + self._storage.cost(billing_gb(used))


def _databases(inventory: GcpInventory, prices: ServicePrices) -> list[_Raw]:
    rds, aurora = Rds(prices), _Aurora(prices)
    instances: dict[str, list[AlloyDbInstance]] = defaultdict(list)
    for one in sorted(inventory.alloydb_instances, key=lambda one: one.id):
        instances[one.cluster_id].append(one)
    return [
        *(_sql(one, rds) for one in inventory.sql_instances),
        *(aurora.item(one, instances[one.id]) for one in inventory.alloydb_clusters),
        *(_spanner(one) for one in inventory.spanner_instances),
    ]


def _spanner(one: SpannerInstance) -> _Raw:
    raw = _Raw(Kind.SPANNER, one.id, one.config, (one.id,), frozenset({one.id}), (one.created_at,))
    raw.reasons.add(Reason.APPLICATION_CHANGE)
    return raw


def _node_group(one: NodeGroup) -> _Raw:
    raw = _raw(Kind.NODE_GROUP, one)
    raw.count = one.nodes
    raw.reasons.add(Reason.SOLE_TENANT)
    return raw


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------

_S3_TYPES: Final[Mapping[str, str]] = {
    "STANDARD": "StandardStorage",
    "REGIONAL": "StandardStorage",
    "MULTI_REGIONAL": "StandardStorage",
    "DURABLE_REDUCED_AVAILABILITY": "StandardStorage",
    "NEARLINE": "StandardIAStorage",
    "COLDLINE": "GlacierInstantRetrievalStorage",
    "ARCHIVE": "GlacierInstantRetrievalStorage",  # it answers at once too
}


_WITH_MINIMUM_SIZE: Final = {"StandardIAStorage", "GlacierInstantRetrievalStorage"}


def _bucket_class(text: str) -> str:
    """Of the name of a class or of a price item. The older classes are like Standard."""
    lower = text.casefold()
    return next((one for one in ("nearline", "coldline", "archive") if one in lower), "standard")


def _buckets(buckets: Sequence[Bucket], prices: ServicePrices) -> list[_Raw]:
    """The price tiers count all buckets together, and each bucket gets its share."""
    everything: dict[str | None, int] = defaultdict(int)
    for bucket in buckets:
        for size in bucket.sizes or ():
            everything[_S3_TYPES.get(size.storage_class)] += size.size_bytes
    found = []
    for bucket in buckets:
        raw = _Raw(
            Kind.BUCKET,
            bucket.id,
            bucket.location,
            (bucket.id,),
            frozenset({bucket.id}),
            (bucket.created_at,),
        )
        found.append(raw)
        sizes = [one for one in bucket.sizes or () if one.size_bytes]
        raw.now = {"class": {_bucket_class(one.storage_class) for one in sizes}}
        if any(_S3_TYPES.get(one.storage_class) in _WITH_MINIMUM_SIZE for one in sizes):
            raw.notes.add(Note.MINIMUM_OBJECT_SIZE)
        if any(one.storage_class == "ARCHIVE" for one in sizes):
            raw.notes.add(Note.ARCHIVE_CAN_BE_CHEAPER)
        if bucket.location_type in ("dual-region", "multi-region"):
            raw.reasons.add(Reason.SECOND_REGION)
        if bucket.sizes is None:
            raw.reasons.add(Reason.SIZE_UNKNOWN)
        elif not sizes:
            raw.reasons.add(Reason.NO_OBJECTS)
        elif bucket.location_type not in ("region", "dual-region", "multi-region") or any(
            one.storage_class not in _S3_TYPES for one in sizes
        ):
            raw.reasons.add(Reason.CLASS_NOT_MAPPED)
        else:
            types = [(_S3_TYPES[one.storage_class], one.size_bytes) for one in sizes]
            raw.on_demand = known_sum(
                [
                    tier_share(prices.bucket_storage(name), size, everything[name])
                    for name, size in types
                ]
            )
            if raw.on_demand is None:
                raw.reasons.add(Reason.NOT_PRICED)
    return found


# ---------------------------------------------------------------------------
# The bill: which line is for what
# ---------------------------------------------------------------------------

COMPUTE_ENGINE: Final = "6F81-5844-456A"


def _words(text: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{text})\b", re.IGNORECASE)


# The price items that the AWS price of an item is for: service, words of which it has one, and
# words of which it has none. A name that nobody knows is not in the cost of an item.
_PRICE_ITEMS: Final[Mapping[Kind, tuple[str, re.Pattern[str], re.Pattern[str]]]] = {
    Kind.SERVER: (
        COMPUTE_ENGINE,
        _words("core|ram|micro instance|small instance"),
        _words(r"licens\w*|gpu|tpu|ssd|sole tenancy|reserved|suspended"),
    ),
    Kind.DISK: (
        COMPUTE_ENGINE,
        _words("(?:pd|hyperdisk).* (?:capacity|iops|throughput)"),
        _words(r"snapshots?|\w*replication|pools?|images?"),
    ),
    Kind.SQL: (
        "9662-B51E-5089",
        _words(r"vcpus?|cpu|ram|storage|instance|micro|small|licens\w*"),
        _words(
            r"backups?|snapshots?|network|transfer|egress|ip|extended support|data cache|ssd"
            r"|iops|throughput"  # provisioned speed is not in the AWS price
        ),
    ),
    Kind.ALLOYDB: (
        "C49F-B7F2-7416",
        _words("vcpus?|cpu|ram|storage"),
        _words(r"backups?|network|transfer|egress|extended support|\w*cache"),
    ),
    Kind.BUCKET: (
        "95FF-2EF5-5EA1",
        _words("storage"),
        _words(
            r"operations?|retrieval|early delete|transfer|egress|replication|rapid|management"
            r"|inventory|insights?|tagging"
        ),
    ),
}
# "SSD" in the name of Cloud SQL's own storage: "SSD storage" or "SSD Storage".
_SQL_SSD = re.compile(r"(?<!local )\bssd storage\b", re.IGNORECASE)
_WINDOWS_FEE = re.compile(r"^licensing fee for windows server\b(?!.*\b(?:sql|byol)\b)", re.I)


class _Matches:
    """Whether a price item belongs to the cost of an item. Each question is answered once."""

    def __init__(self, items: Iterable[PriceItem]) -> None:
        self._items = {one.id: one for one in items}
        self._known: dict[tuple[Kind, str], bool] = {}
        self._shown: dict[tuple[Kind, str], dict[str, str]] = {}

    def __call__(self, raw: _Raw, price_item: str | None) -> bool:
        kind = Kind(raw.kind)
        if kind not in _PRICE_ITEMS:  # it has no AWS price: all of its cost is its own
            return True
        if price_item is None:
            return False
        if raw.windows_fee and _WINDOWS_FEE.search(self._items[price_item].name):
            return True
        key = kind, price_item
        if key not in self._known:
            self._known[key] = self._look(kind, self._items[price_item])
        return self._known[key]

    def is_other(self, raw: _Raw, price_item: str) -> bool:
        """Whether its name is for something else than the item is today."""
        key = Kind(raw.kind), price_item
        if key not in self._shown:
            self._shown[key] = _shown(key[0], self._items[price_item].name)
        return any(
            name in raw.now and value not in raw.now[name]
            for name, value in self._shown[key].items()
        )

    @staticmethod
    def _look(kind: Kind, item: PriceItem) -> bool:
        service, some, none = _PRICE_ITEMS[kind]
        name = _SQL_SSD.sub("storage", item.name) if kind is Kind.SQL else item.name
        return item.service_id == service and bool(some.search(name)) and not none.search(name)


# ---------------------------------------------------------------------------
# The bill: what it shows of the size
# ---------------------------------------------------------------------------

# An item may have had another type for this share of what was billed.
MAX_OTHER_SHARE: Final = Decimal("0.05")
# S3 and Cloud Storage cost about the same. Below this share of the cost, the bill was for more data
# than the bucket has now.
MIN_BUCKET_TO_COST: Final = Decimal("0.5")
# "N2D AMD Instance Core", "H4D-Megamem-192 Instance Ram", "M4Ultramem224 Instance Core"
_SERIES_WORD = re.compile(r"\b([a-z]\d+[a-z]?)(?:\b|(?=ultramem))", re.IGNORECASE)
_SERIES_NAMES: Final[Sequence[tuple[str, re.Pattern[str]]]] = (
    ("f1", _words("micro instance")),
    ("g1", _words("small instance")),
    ("c2", _words("compute[- ]optimized")),
    ("m1", _words("memory[- ]optimized")),  # and M2
    ("n1", _words("custom (?:extended )?instance")),
)
_DISK_TYPES: Final[Sequence[tuple[str, re.Pattern[str]]]] = (
    ("hyperdisk-balanced-high-availability", _words("hyperdisk balanced high availability")),
    ("hyperdisk-balanced", _words("hyperdisk balanced")),
    ("hyperdisk-extreme", _words("hyperdisk extreme")),
    ("hyperdisk-throughput", _words("hyperdisk throughput")),
    ("hyperdisk-ml", _words("hyperdisk ml")),
    ("pd-balanced", _words("balanced pd")),
    ("pd-ssd", _words("ssd backed pd")),
    ("pd-extreme", _words("extreme pd")),
    ("pd-standard", _words("storage pd")),
)
_SHARED_DATABASE = _words("(?:micro|small) instance")
_DATABASE_COMPUTE = _words("vcpu|ram")
_DATABASE_SIZE = re.compile(r"\b(\d+) vcpu \+", re.IGNORECASE)


def _first(names: Sequence[tuple[str, re.Pattern[str]]], text: str) -> str | None:
    return next((name for name, words in names if words.search(text)), None)


def _shown(kind: Kind, name: str) -> dict[str, str]:
    """What the name of a price item shows, with the keys of `_Raw.now`. What it does not show has
    no key. The bill has no quantity, so a size is in very few names."""
    found: dict[str, str | None] = {}
    if kind is Kind.SERVER and "licens" not in name.casefold():
        word = _SERIES_WORD.search(name)
        found["series"] = word[1].casefold() if word else _first(_SERIES_NAMES, name)
        if found["series"]:
            found["custom"] = "yes" if _words("custom").search(name) else "no"
    elif kind is Kind.DISK:
        found["type"] = _first(_DISK_TYPES, name)
    elif kind is Kind.SQL:
        lower = name.casefold()
        found["copies"] = next((one for one in ("regional", "zonal") if f" {one}" in lower), None)
        compute = _DATABASE_COMPUTE.search(name) is not None
        if "enterprise plus" in lower:
            found["edition"] = "enterprise_plus"
        elif compute:
            found["edition"] = "enterprise"
        if _SHARED_DATABASE.search(name):
            found["shared"] = "yes"
        elif compute:
            found["shared"] = "no"
        size = _DATABASE_SIZE.search(name)
        found["vcpus"] = size[1] if size else None
    elif kind is Kind.BUCKET:
        found["class"] = _bucket_class(name)
    return {key: value for key, value in found.items() if value is not None}


def _check_changed(raw: _Raw) -> None:
    """Last month's cost and today's size must belong together. What the bill does not show is in
    SIZE_TODAY of core/gcp_words.py."""
    if raw.on_demand is None:
        return
    if raw.billed_for_other > raw.billed_use * MAX_OTHER_SHARE or (
        raw.kind is Kind.BUCKET
        and Reason.SECOND_REGION not in raw.reasons  # that costs more at Google
        and raw.usd is not None
        and raw.on_demand < raw.usd * MIN_BUCKET_TO_COST
    ):
        raw.reasons.add(Reason.CHANGED)


# ---------------------------------------------------------------------------
# The bill: commitments
# ---------------------------------------------------------------------------

# The old and new fees of the flexible commitments of Compute Engine. Those of other products are
# not billed by Compute Engine.
_FLEXIBLE_FEES: Final = {
    "F61D-4D51-AAFC",
    "5515-81A8-03A2",
    "6723-40D7-8BDC",
    "B22F-51BE-D599",
}
_FAMILIES: Final[Sequence[tuple[str, re.Pattern[str]]]] = (
    ("licence", _words(r"rhel|red ?hat|sles|suse|licens\w*")),
    ("gpu", _words(r"nvidia|v?gpu|tpu\w*|[ag]\d\w*")),  # and the servers with GPUs: A2, G4
    ("ssd", _words("ssd")),
    ("memory", re.compile(r"\b(?:memory[- ]optimized|[mx]\d)", re.IGNORECASE)),
    ("compute", re.compile(r"\bcompute[- ]optimized\b", re.IGNORECASE)),  # C2 only
    ("storage", re.compile(r"\bz4", re.IGNORECASE)),
)
# The largest discount that Google names for a kind of commitment, for one and for three years. The
# larger it is, the less of a fee counts as used, and the lower is the cost of today.
_DISCOUNTS: Final[Mapping[str, tuple[Decimal, Decimal]]] = {
    "general": (Decimal("0.37"), Decimal("0.55")),
    "compute": (Decimal("0.37"), Decimal("0.60")),
    "storage": (Decimal("0.32"), Decimal("0.56")),
    "memory": (Decimal("0.41"), Decimal("0.70")),
    "gpu": (Decimal("0.65"), Decimal("0.65")),
    "ssd": (Decimal("0.55"), Decimal("0.55")),
    "licence": (Decimal("0.79"), Decimal("0.79")),
}
# Extended memory of a custom machine has the commitment price of other memory, and a list price
# more than twice as high. So a credit for it stands for less of a fee: 0.2 / 0.45 at three years.
_EXTENDED_MEMORY = _words("extended instance ram")
EXTENDED_SHARE: Final = Decimal("0.44")
_ONE_YEAR = re.compile(r"\b1 years?\b", re.IGNORECASE)
# Below this share of the credits, the fee that belongs to them is somewhere else.
MIN_COVERED: Final = Decimal("0.8")

_COMMITTED: Final = "COMMITTED_USAGE_DISCOUNT"
_COMMITTED_MONEY: Final = "COMMITTED_USAGE_DISCOUNT_DOLLAR_BASE"
_SUSTAINED: Final = "SUSTAINED_USAGE_DISCOUNT"


def _family(name: str) -> str:
    return next((family for family, words in _FAMILIES if words.search(name)), "general")


def _spend_based(line: CostLine, item: PriceItem | None) -> bool:
    """The rule of docs/gcp-inventory-format.md, "Commitment fees"."""
    return (
        item is None
        or item.service_id != COMPUTE_ENGINE
        or item.id in _FLEXIBLE_FEES
        or "dollar based" in item.name.casefold()
        or any(one.type == "FEE_UTILIZATION_OFFSET" for one in line.credits)
    )


@dataclass(slots=True)
class _Amount:
    """In the currency of the bill, and in USD when the bill has it."""

    own: Decimal = Decimal(0)
    usd: Decimal | None = None

    def add(self, own: Decimal, usd: Decimal | None) -> None:
        self.own += own
        if usd is not None:
            self.usd = (self.usd or Decimal(0)) + usd


# Enough places for any share of a bill, and few enough that no sum of them is rounded.
_PLACES: Final = Decimal(1).scaleb(-20)


def _split(amount: Decimal, weights: Sequence[Decimal]) -> list[Decimal]:
    """In proportion, and exactly the whole amount together."""
    everything = sum_of(weights)
    parts = [(amount * one / everything).quantize(_PLACES) for one in weights[1:]]
    return [amount - sum_of(parts), *parts]


@dataclass(slots=True)
class _Pool:
    """The fees and the credits of one project and one kind of commitment."""

    fees: dict[Decimal, _Amount] = field(default_factory=lambda: defaultdict(_Amount))
    # By the ID of the item. None is what is not in an item, by service.
    credits: dict[tuple[str | None, str], Decimal] = field(
        default_factory=lambda: defaultdict(Decimal)
    )


# ---------------------------------------------------------------------------
# The bill: the cost of each item
# ---------------------------------------------------------------------------

type _Rest = dict[tuple[str, str], Decimal]


class _Account:
    """Gives the items of one billing account their cost of today."""

    def __init__(
        self,
        account: BillingAccount,
        currency: str,
        owners: Mapping[tuple[str, str], _Raw],
        items: Mapping[str, PriceItem],
        matches: _Matches,
        final: bool,
    ) -> None:
        self._lines, self._currency = account.lines, currency
        self._final = final
        self._owners = {
            key: one for key, one in owners.items() if one.billing_account == account.key
        }
        self._raw = sorted(
            {id(one): one for one in self._owners.values()}.values(),
            key=lambda one: (str(one.kind), one.id),
        )
        self._by_project: dict[str, list[_Raw]] = defaultdict(list)
        for one in self._raw:
            self._by_project[one.id.split("/", 1)[0]].append(one)
        self._items, self._matches = items, matches
        self._pools: dict[tuple[str | None, str], _Pool] = defaultdict(_Pool)
        self._loose: dict[tuple[str | None, bool], _Amount] = defaultdict(_Amount)
        self.services: dict[str, Decimal] = defaultdict(Decimal)
        self.others: dict[OtherCost, Decimal] = defaultdict(Decimal)
        self.spend_based = False
        # Projects with a commitment discount that names no resource. None is the whole account.
        self._without_fee: set[str | None] = set()
        self.open_fees = _Amount()  # those in COMMITMENT_NOT_ASSIGNED: not compared either

    def read(self) -> None:
        for line in self._lines:
            self.others[OtherCost.ONE_TIME_CREDITS] += line.one_time
            if line.kind == "usage":
                self._usage(line)
            elif line.kind == "commitment_fee":
                self._fee(line)
            else:
                self.others[OtherCost(line.kind)] += line.lasting
        # Once for each project and not for each line: a bill can have 60,000 of these lines.
        for project in self._without_fee:
            for one in self._in(project):
                if one.kind is Kind.SERVER:
                    one.reasons.add(Reason.COMMITMENT_FEE_MISSING)
        # Before the fees: Google gives no sustained use discount for what a commitment covers.
        for (project, sustained), amount in sorted(
            self._loose.items(), key=lambda one: (one[0][0] or "", one[0][1])
        ):
            self._take_off(project, sustained, amount)
        for (project, _), pool in sorted(
            self._pools.items(), key=lambda one: (one[0][0] or "", one[0][1])
        ):
            self._spread(pool, project)
        self._check_sustained_use()

    def _check_sustained_use(self) -> None:
        """Google adds this discount at the end of the month. In the first days after it, a bill
        without any can still be too high."""
        if self._final or any(c.type == _SUSTAINED for one in self._lines for c in one.credits):
            return
        for one in self._raw:
            if one.sustained_use and one.today is not None:
                one.reasons.add(Reason.DISCOUNT_NOT_FINAL)

    def _in(self, project: str | None) -> list[_Raw]:
        """The items of a project. Without a project, those of the whole account."""
        return self._raw if project is None else self._by_project.get(project, [])

    def _service(self, item: PriceItem | None) -> str | None:
        return None if item is None else item.service

    def _add_rest(self, service: str | None, amount: Decimal) -> None:
        if service is None:
            self.others[OtherCost.NO_PRICE_ITEM] += amount
        else:
            self.services[service] += amount

    def _usage(self, line: CostLine) -> None:
        item = self._items.get(line.price_item or "")
        discounts = {one.type: -one.amount for one in line.credits if one.amount < 0}
        owner = self._owners.get((line.list or "", line.id or ""))
        loose = line.id is None and line.amount <= 0 and line.lasting < 0
        if loose and (discounts or item is None):
            # A discount on a line of its own.
            if {_COMMITTED, _COMMITTED_MONEY}.intersection(discounts):
                self._without_fee.add(line.project)
                self.others[OtherCost.DISCOUNT_NOT_ASSIGNED] += line.lasting
            else:
                self._loose[line.project, _SUSTAINED in discounts].add(
                    line.lasting, line.lasting_usd
                )
            return
        service = self._service(item)
        if owner is None or line.id is None or not self._matches(owner, line.price_item):
            owner = None
            self._add_rest(service, line.lasting)
        else:
            owner.currency = self._currency
            owner.seen.add(line.id)
            if item is not None and line.amount > 0:
                owner.billed_use += line.amount
                if self._matches.is_other(owner, item.id):
                    owner.billed_for_other += line.amount
            owner.today = (owner.today or Decimal(0)) + line.lasting
            if line.lasting_usd is not None:
                owner.usd = (owner.usd or Decimal(0)) + line.lasting_usd
        if owner and _COMMITTED_MONEY in discounts:
            owner.reasons.add(Reason.COMMITMENT_FEE_MISSING)
        if _COMMITTED in discounts:
            pool = self._pools[line.project, _family(item.name if item else "")]
            target = (str(owner.kind), owner.id) if owner else (None, service or "")
            extended = item is not None and _EXTENDED_MEMORY.search(item.name)
            pool.credits[target] += discounts[_COMMITTED] * (EXTENDED_SHARE if extended else 1)

    def _fee(self, line: CostLine) -> None:
        item = self._items.get(line.price_item or "")
        spend_based = _spend_based(line, item)
        self.spend_based |= spend_based and item is not None
        if spend_based or item is None or line.project is None:
            self.others[OtherCost.COMMITMENT_NOT_ASSIGNED] += line.lasting
            self.open_fees.add(line.lasting, line.lasting_usd)
            return
        family = _family(item.name)
        one_year, three_years = _DISCOUNTS[family]
        discount = one_year if _ONE_YEAR.search(item.name) else three_years
        self._pools[line.project, family].fees[discount].add(line.lasting, line.lasting_usd)

    def _take_off(self, project: str | None, sustained: bool, amount: _Amount) -> None:
        """A discount without a resource, in proportion to the cost, and never below zero."""
        items = [
            one
            for one in self._in(project)
            if one.today is not None and one.today > 0 and (one.sustained_use or not sustained)
        ]
        # A discount for everything is also for what is not an item.
        services = {} if sustained or project else {k: v for k, v in self.services.items() if v > 0}
        weights = [*(one.today or Decimal(0) for one in items), *services.values()]
        everything = sum_of(weights)
        taken = max(amount.own, -everything)
        self.others[OtherCost.DISCOUNT_NOT_ASSIGNED] += amount.own - taken
        if not taken:
            return
        usd = None if amount.usd is None else amount.usd * taken / amount.own
        self._give(items, list(services), weights, _Amount(taken, usd), Note.DISCOUNT_SPREAD)

    def _give(
        self,
        items: Sequence[_Raw],
        services: Sequence[str],
        weights: Sequence[Decimal],
        amount: _Amount,
        note: Note,
    ) -> None:
        own = _split(amount.own, weights)
        for one, part in zip(items, own, strict=False):
            one.today = (one.today or Decimal(0)) + part
            one.notes.add(note)
            one.low = True
        for service, part in zip(services, own[len(items) :], strict=True):
            self._add_rest(service or None, part)
        if amount.usd is not None:
            for one, part in zip(items, _split(amount.usd, weights), strict=False):
                one.usd = (one.usd or Decimal(0)) + part

    def _spread(self, pool: _Pool, project: str | None) -> None:
        """The used part of the fees goes to those with the credits. How much was used is not in
        the bill: a fee is worth its amount without the discount, and is used up to the credits."""
        items = {(str(one.kind), one.id): one for one in self._in(project)}
        targets = sorted(pool.credits, key=lambda one: (one[0] is None, one[0] or "", one[1]))
        weights = [pool.credits[one] for one in targets]
        everything = sum_of(weights)
        left, used = everything, _Amount()
        for discount, fee in sorted(pool.fees.items(), reverse=True):
            if fee.own <= 0:
                self.others[OtherCost.COMMITMENT_UNUSED] += fee.own
                continue
            worth = fee.own / (1 - discount)
            share = min(left / worth, Decimal(1))
            left -= worth * share
            own = (fee.own * share).quantize(_PLACES)
            used.add(own, None if fee.usd is None else fee.usd * share)
            self.others[OtherCost.COMMITMENT_UNUSED] += fee.own - own
        owners = [items[one[0], one[1]] for one in targets if one[0] is not None]
        if everything - left < everything * MIN_COVERED:
            for one in owners:
                one.reasons.add(Reason.COMMITMENT_FEE_MISSING)
        if used.own:
            services = [service for kind, service in targets if kind is None]
            self._give(owners, services, weights, used, Note.COMMITMENT_FEE)


def _choose_accounts(inventory: GcpInventory, owners: Mapping[tuple[str, str], _Raw]) -> None:
    """One bill for each item: that of its project, or the only one that names it."""
    named: dict[int, set[str]] = defaultdict(set)
    for account in inventory.billing_accounts:
        for line in account.lines:
            owner = owners.get((line.list or "", line.id or ""))
            if owner and line.kind == "usage":
                named[id(owner)].add(account.key)
    # Once for each account: the warnings go through its whole bill.
    incomplete = {
        one.key for one in inventory.billing_accounts if WARNING_MONTH_INCOMPLETE in one.warnings
    }
    of_project = {one.key: one.billing_account for one in inventory.projects}
    for raw in {id(one): one for one in owners.values()}.values():
        found = named[id(raw)]
        own = of_project[raw.id.split("/", 1)[0]]
        raw.billing_account = own if own in found or not found else min(found)
        if len(found) > 1:
            raw.reasons.add(Reason.TWO_BILLS)
        if found and raw.billing_account in incomplete:
            raw.reasons.add(Reason.BILL_INCOMPLETE)


def _owners(raw: Iterable[_Raw]) -> dict[tuple[str, str], _Raw]:
    """By list and ID of the resource."""
    found = {}
    for one in raw:
        for resource in one.resources:
            instance = one.kind is Kind.ALLOYDB and resource != one.id
            found["alloydb_instances" if instance else str(one.kind), resource] = one
    return found


@dataclass(slots=True)
class _Bill:
    """What is not the cost of an item, by currency."""

    services: _Rest = field(default_factory=lambda: defaultdict(Decimal))
    others: _Rest = field(default_factory=lambda: defaultdict(Decimal))  # by OtherCost
    spend_based: bool = False
    open_fees_usd: Decimal | None = Decimal(0)  # None when one account has fees without USD

    def open_fees(self) -> dict[str, Decimal]:
        return {
            currency: amount
            for (currency, other), amount in self.others.items()
            if other == OtherCost.COMMITMENT_NOT_ASSIGNED
        }


def _read_bill(inventory: GcpInventory, raw: Sequence[_Raw]) -> _Bill:
    """Gives each item its cost of today. The rest is the result."""
    owners = _owners(raw)
    _choose_accounts(inventory, owners)
    items = {one.id: one for one in inventory.price_items}
    matches = _Matches(inventory.price_items)
    found = _Bill()
    month = None
    final = inventory.collected_at.day > LAST_DAY_OF_CHANGES
    for account in inventory.billing_accounts:
        if account.currency is None:
            continue
        month = account.month
        bill = _Account(account, account.currency, owners, items, matches, final)
        bill.read()
        found.spend_based |= bill.spend_based
        fees = bill.open_fees
        if fees.own > 0 and fees.usd is None:
            found.open_fees_usd = None
        elif found.open_fees_usd is not None:
            found.open_fees_usd += fees.usd or Decimal(0)
        for service, amount in bill.services.items():
            found.services[account.currency, service] += amount
        for other, amount in bill.others.items():
            found.others[account.currency, other] += amount
    for one in raw:
        check_cost(one, month)
        _check_changed(one)
    return found


def _why_no_bill(inventory: GcpInventory) -> NoSaving | None:
    with_lines = [one for one in inventory.billing_accounts if one.currency is not None]
    detailed = [one for one in with_lines if one.status == "available"]
    if not with_lines:
        return NoSaving.NO_BILL
    if not detailed:
        return NoSaving.BILL_WITHOUT_RESOURCES
    if all(WARNING_MONTH_INCOMPLETE in one.warnings for one in detailed):
        return NoSaving.BILL_INCOMPLETE
    return None


def has_usable_bill(inventory: GcpInventory) -> bool:
    """Whether the file has the cost of single resources for a whole month.

    Without it there is no saving. This is the place for the estimate at Google's list prices, which
    we do not have yet: `plan_gcp_move` then takes them as `plan_azure_move` does, only for a file
    for which this is False, and gives each item its list price in place of `_read_bill`. So an
    estimate is never mixed with a bill.
    """
    return _why_no_bill(inventory) is None


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def _data(inventory: GcpInventory) -> GcpDataToMove:
    disks = Decimal(sum(one.size_gib for one in inventory.disks))
    # A replica is a copy of what its primary has.
    databases: list[Decimal | None] = [
        None if one.storage_gib is None else Decimal(one.storage_gib)
        for one in inventory.sql_instances
        if one.role == "primary"
    ]
    databases += (
        None if one.storage_used_bytes is None else billing_gb(one.storage_used_bytes)
        for one in (*inventory.alloydb_clusters, *inventory.spanner_instances)
    )
    known = sum_of(one for one in databases if one is not None)
    sizes = [size.size_bytes for one in inventory.buckets for size in one.sizes or ()]
    buckets = billing_gb(sum(sizes))
    return GcpDataToMove(
        disks_gb=cents(disks),
        databases_gb=cents(known),
        buckets_gb=cents(buckets),
        total_gb=cents(disks + known + buckets),
        unknown_sizes=databases.count(None) + sum(one.sizes is None for one in inventory.buckets),
    )


def _counted(inventory: GcpInventory) -> tuple[CountedService, ...]:
    found: dict[str, int] = defaultdict(int)
    for account in inventory.billing_accounts:
        for one in account.counted:
            found[one.service] += one.count
    return tuple(
        CountedService(service, count)
        for service, count in sorted(found.items(), key=lambda one: (-one[1], one[0]))
    )


def plan_gcp_move(
    inventory: GcpInventory, prices: ServicePrices, sizes: PricingProvider, target_region: str
) -> GcpMovePlan:
    """Map the estate to `target_region` and compare the cost with the bill of last month.

    Raises ValueError when a price file is for another Region.
    """
    if prices.region != target_region or sizes.region != target_region:
        raise ValueError("a price file is not for the target Region")
    with localcontext(CONTEXT):
        return _plan(inventory, prices, sizes, target_region)


def _plan(
    inventory: GcpInventory, prices: ServicePrices, sizes: PricingProvider, target_region: str
) -> GcpMovePlan:
    raw = [
        *_servers(inventory, prices, sizes),
        *(_disk(disk, prices) for disk in inventory.disks),
        *_databases(inventory, prices),
        *_buckets(inventory.buckets, prices),
        *(_node_group(one) for one in inventory.node_groups),
    ]
    order = list(Kind)
    raw.sort(key=lambda one: (order.index(Kind(one.kind)), one.id))
    bill = _read_bill(inventory, raw)
    # A service can have the name of a code, so they are added only here.
    rest: _Rest = defaultdict(Decimal, bill.services)
    for key, amount in bill.others.items():
        rest[key] += amount
    comparison = compare(raw, NoSaving, None, bill.open_fees_usd)
    gap = _why_no_bill(inventory)
    if gap:
        comparison = replace(comparison, no_saving=gap)
    priced = [one for one in raw if one.on_demand is not None]
    return GcpMovePlan(
        target_region=target_region,
        items=tuple(one.rounded(Reason, Note) for one in raw),
        totals=totals(raw, rest, bill.open_fees()),
        not_analysed=not_analysed(bill.services),
        other_costs=not_analysed(bill.others),
        counted=_counted(inventory),
        commitments=tuple(
            sorted(
                inventory.commitments,
                key=lambda one: (one.ends_at is None, str(one.ends_at), one.id),
            )
        ),
        spend_based_commitments=bill.spend_based,
        comparison=comparison,
        aws_on_demand=optional_cents(known_sum([one.on_demand for one in priced])),
        aws_savings_plan=optional_cents(known_sum([one.with_plan() for one in priced])),
        without_aws_price=len(raw) - len(priced),
        data=_data(inventory),
        not_priced=NOT_PRICED,
        summary=summarise(inventory),
        estimated=False,
        customer_presentable=prices.presentable
        and isinstance(sizes, SnapshotPricingProvider)
        and sizes.presentable,
    )
