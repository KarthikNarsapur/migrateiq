"""What an Azure estate costs today, what replaces it on AWS, and what that costs.

Pure: the caller gives the inventory and the two price files of the target Region. For a file
without any cost it can add Azure's list prices, and then every cost of today is an estimate. The
rules and their limits: docs/azure-move.md.

An AWS amount of None is "not priced", with a reason beside it, and never zero. AWS amounts are USD
a month. Amounts are rounded once, when the result is built, so a total can differ by a cent from
the sum of its items.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from enum import StrEnum
from typing import Final

from migrateiq.core.aws_costs import (
    GP3_IOPS,
    GP3_MIBPS,
    MIN_HISTORY_HOURS,
    disk_items,
    list_disk,
)
from migrateiq.core.aws_move import (
    CONTEXT,
    MIN_PRICED_SHARE,
    MIN_REAL_TO_LIST,
    NOT_PRICED_NEEDS,
    Candidate,
    billing_gb,
    candidates,
    cents,
    tier_share,
)
from migrateiq.core.azure_inventory import (
    AzureInventory,
    AzureServer,
    AzureSummary,
    Database,
    Disk,
    ScaleSet,
    StorageAccount,
    summarise,
)
from migrateiq.core.azure_list_cost import (
    databases_cost,
    disk_cost,
    machine_cost,
    storage_cost,
)
from migrateiq.core.azure_prices import AzurePrices
from migrateiq.core.inventory import Environment, Server
from migrateiq.core.price_snapshot import SnapshotPricingProvider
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
    classify_os,
    size_servers,
)

# The window of the usage figures, and the share of it from which a server counts as always on.
USAGE_WINDOW: Final = timedelta(days=14)
WINDOW_HOURS: Final = 14 * 24
ALWAYS_ON_SHARE: Final = Decimal("0.95")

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
# Microsoft's own advice for the move from DTU to vCore.
DTUS_PER_VCORE: Final = 100
PREMIUM_DTUS_PER_VCORE: Final = 125
# Memory for each vCore by the hardware in the SKU, such as GP_Gen5 or HS_MOPRMS. The last two are
# those of Managed Instance: premium series, and the same with more memory.
SQL_GIB_PER_VCORE: Final = {
    "GEN5": Decimal("5.1"),
    "PRMS": Decimal("5.1"),
    "MOPRMS": Decimal("10.2"),
    "DC": Decimal("4.5"),
    "G8IM": Decimal(7),
    "G8IH": Decimal("13.6"),
}
# SQL Server 2022 Standard uses at most 128 GiB for its data. Its limit of 48 vCPU needs no check:
# they have more memory than that on any hardware above.
STANDARD_EDITION_GIB: Final = 128
MANY_DATABASES: Final = 30  # on one RDS for SQL Server instance. Not checked (docs/azure-move.md)
# Blobs alone cost about as much on S3. Below this share, much of the cost is from something else.
MIN_BLOB_TO_COST: Final = Decimal("0.8")


class Kind(StrEnum):
    """The values are the names of the lists in the file."""

    SERVER = "servers"
    SCALE_SET = "scale_sets"
    DISK = "disks"
    DATABASE = "databases"
    STORAGE = "storage_accounts"


class Reason(StrEnum):
    """Why an item is not compared. Without an AWS price it has at least one of the first group."""

    DEALLOCATED = "deallocated"
    STOPPED = "stopped_database"
    NO_SERVERS = "no_servers"  # a scale set with none at the moment
    GPU = "gpu"
    WINDOWS_ON_ARM = "windows_on_arm"
    SIZE_UNKNOWN = "size_unknown"
    PERFORMANCE_UNKNOWN = "performance_unknown"
    STORAGE_UNKNOWN = "storage_unknown"
    POOL_NOT_IN_FILE = "pool_not_in_file"
    DATA_WAREHOUSE = "data_warehouse"
    CLUSTER = "cluster"
    TOO_LARGE = "too_large"
    TOO_FAST = "too_fast"
    NO_BLOBS = "no_blobs"
    TIER_NOT_MAPPED = "tier_not_mapped"
    NOT_PRICED = "not_priced"  # it has a mapping, and the price file has no price for it

    NEW = "created_after_the_month_began"
    NO_COST = "no_cost"  # none in the file for last month, or zero or less
    COUNT_CAN_DIFFER = "count_can_differ"  # a scale set had other numbers of servers last month
    PRICE_FAR_BELOW_COST = "price_far_below_cost"  # more in the cost than the price is for
    COST_NOT_ONLY_BLOBS = "cost_not_only_blobs"
    SECOND_REGION = "second_region"
    PREMIUM_STORAGE = "premium_storage"
    ZONE_COPIES = "zone_copies"  # of a disk
    NO_AZURE_PRICE = "no_azure_price"  # only in an estimate: no list price fits it


class Note(StrEnum):
    """What a reader must know about an amount."""

    STOPPED = "stopped_and_billed"
    STATE_UNKNOWN = "state_unknown"
    PART_TIME = "ran_part_of_the_time"
    SHORT_HISTORY = "short_history"
    ALLOCATED = "sized_on_allocated"
    NO_DISK = "no_disk_in_file"  # what its root disk costs is in no figure
    SPOT = "spot_at_on_demand_price"
    NEW_LICENCE_COST = "new_licence_cost"  # the customer owns a licence, and AWS charges for one
    OS_LICENCE = "os_licence_not_priced"
    DATABASE_LICENCE = "database_licence_not_priced"
    OS_UNKNOWN = "os_unknown"
    NO_SAVINGS_PLAN = "no_savings_plan_price"
    UNATTACHED = "unattached"
    LOWER_PERFORMANCE = "lower_performance"
    SHARED = "shared_by_several_servers"
    ONE_SERVER = "one_server_for_several_databases"
    CHECK_EDITION = "check_enterprise_features"
    ABOVE_STANDARD_EDITION = "above_standard_edition"
    HARDWARE_UNKNOWN = "hardware_unknown"
    MANY_DATABASES = "many_databases"
    MAXIMUM_STORAGE = "maximum_storage"
    STORAGE_ABOVE_LIMIT = "storage_above_limit"
    PERFORMANCE_NOT_INCLUDED = "performance_not_included"
    SERVERLESS = "serverless_at_its_maximum"
    REPLICAS = "replicas_not_included"
    TODAY_HAS_BACKUPS = "today_has_backups"
    TODAY_HAS_REQUESTS = "today_has_requests"  # and files, queues and tables
    SLOWER_STORAGE = "slower_storage"


class AlsoNotPriced(StrEnum):
    """Besides NOT_PRICED_NEEDS of an AWS move."""

    BOTH_SIDES = "both_sides_at_the_same_time"
    DATA_OUT_OF_AZURE = "data_out_of_azure"


NOT_PRICED: Final[tuple[StrEnum, ...]] = (*NOT_PRICED_NEEDS, *AlsoNotPriced)


class NoSaving(StrEnum):
    NOTHING_COMPARED = "nothing_compared"
    NO_USD = "no_usd"
    SHARE_TOO_SMALL = "share_too_small"
    TOO_FEW_PRICES = "too_few_azure_prices"  # only in an estimate


@dataclass(frozen=True, slots=True)
class AzureMoveItem:
    kind: Kind
    # The ID in the file. For Azure SQL databases it is that of their logical server, which has no
    # entry. A PostgreSQL server can have the same ID: `resources` tells them apart.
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
    aws_savings_plan: Decimal | None  # servers and scale sets only
    reasons: tuple[Reason, ...]  # empty exactly when the item is compared
    notes: tuple[Note, ...]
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
    no_saving: NoSaving | None


@dataclass(frozen=True, slots=True)
class AzureDataToMove:
    """An upper estimate for one copy, except for what `unknown_sizes` counts."""

    disks_gb: Decimal
    databases_gb: Decimal
    blobs_gb: Decimal
    total_gb: Decimal
    unknown_sizes: int


@dataclass(frozen=True, slots=True)
class AzureMovePlan:
    target_region: str
    items: tuple[AzureMoveItem, ...]
    totals: tuple[CurrencyTotal, ...]
    not_analysed: tuple[NotAnalysed, ...]
    comparison: Comparison
    # Everything with an AWS price, compared or not.
    aws_on_demand: Decimal | None
    aws_savings_plan: Decimal | None
    without_aws_price: int
    data: AzureDataToMove
    not_priced: tuple[StrEnum, ...]
    summary: AzureSummary  # with the warnings of the file and its unread parts
    estimated: bool  # the cost of today is not from a bill but from Azure's list prices
    customer_presentable: bool


@dataclass(slots=True)
class _Raw:
    """An item before its cost of today is known, and before rounding."""

    kind: Kind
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
    reasons: set[Reason] = field(default_factory=set)
    notes: set[Note] = field(default_factory=set)
    low: bool = False
    licence_cost: bool = False  # the licences on the bill can only be Windows
    databases: Sequence[Database] = ()
    # Filled from the bill.
    currency: str | None = None
    today: Decimal | None = None
    usd: Decimal | None = None
    seen: set[str] = field(default_factory=set)

    def with_plan(self) -> Decimal | None:
        """The price in a total with Savings Plans, which are for servers only."""
        return self.savings_plan if self.kind in (Kind.SERVER, Kind.SCALE_SET) else self.on_demand

    def rounded(self) -> AzureMoveItem:
        return AzureMoveItem(
            kind=self.kind,
            id=self.id,
            region=self.region,
            resources=self.resources,
            target=self.target,
            count=self.count,
            multi_az=self.multi_az,
            currency=self.currency,
            today=_cents(self.today),
            today_usd=_cents(self.usd),
            aws_on_demand=_cents(self.on_demand),
            aws_savings_plan=_cents(self.savings_plan),
            reasons=tuple(reason for reason in Reason if reason in self.reasons),
            notes=tuple(note for note in Note if note in self.notes),
            confidence=Confidence.LOW if self.low else Confidence.NORMAL,
        )


def _cents(value: Decimal | None) -> Decimal | None:
    return None if value is None else cents(value)


def _sum(amounts: Iterable[Decimal]) -> Decimal:
    return sum(amounts, Decimal(0))


def _known_sum(amounts: Sequence[Decimal | None]) -> Decimal | None:
    """None without any amount, and as soon as one is missing."""
    known = [amount for amount in amounts if amount is not None]
    return _sum(known) if known and len(known) == len(amounts) else None


# ---------------------------------------------------------------------------
# Servers
# ---------------------------------------------------------------------------


class _ArmOnly:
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


def _os_text(machine: AzureServer | ScaleSet) -> str:
    """What `classify_os` needs to see Windows, Red Hat and SUSE."""
    if machine.os == "unknown" and machine.architecture == "arm64":
        return "linux"
    if machine.os != "linux":
        return machine.os
    image = machine.image if isinstance(machine, AzureServer) else None
    text = f"linux {image or ''} {machine.licence or ''}"
    return text if classify_os(text).family is OsFamily.LINUX else "linux"


def _pays_for_sql(server: AzureServer) -> bool:
    if server.sql_edition is not None:
        return server.sql_edition.casefold() not in {"developer", "express"}
    return (server.image or "").casefold().startswith("microsoftsqlserver/")


def _machine(machine: AzureServer | ScaleSet) -> tuple[_Raw, Server | None]:
    """The item, and what to size. None when it has a reason."""
    server = machine if isinstance(machine, AzureServer) else None
    raw = _Raw(
        Kind.SERVER if server else Kind.SCALE_SET,
        machine.id,
        machine.region,
        (machine.id,),
        frozenset({machine.id}),
        (server.created_at if server else None,),
        licence_cost=machine.os == "windows",
    )
    if isinstance(machine, ScaleSet):
        raw.count = machine.count
        raw.reasons.add(Reason.COUNT_CAN_DIFFER)
    reason = None
    if server and server.state == "deallocated":
        reason = Reason.DEALLOCATED
    elif not raw.count:
        reason = Reason.NO_SERVERS
    elif machine.gpus:
        reason = Reason.GPU
    elif machine.vcpus is None or machine.memory_gib is None:
        reason = Reason.SIZE_UNKNOWN
    elif machine.architecture == "arm64" and machine.os == "windows":
        reason = Reason.WINDOWS_ON_ARM
    if machine.spot:
        raw.notes.add(Note.SPOT)
    if machine.os == "windows" and (machine.licence or "").casefold().startswith("windows"):
        raw.notes.add(Note.NEW_LICENCE_COST)
    if machine.os == "unknown":
        raw.notes.add(Note.OS_UNKNOWN)
    if server:
        if server.state == "stopped":
            raw.notes.add(Note.STOPPED)
        elif server.state == "other":
            raw.notes.add(Note.STATE_UNKNOWN)
        if _pays_for_sql(server):
            raw.notes.add(Note.DATABASE_LICENCE)
        used = [one.hours for one in (server.cpu, server.memory) if one]
        if used and min(used) < MIN_HISTORY_HOURS:
            raw.notes.add(Note.SHORT_HISTORY)
    if reason or machine.vcpus is None or machine.memory_gib is None:
        raw.reasons.update({reason} if reason else ())
        return raw, None
    return raw, Server(
        name=machine.name,
        os=_os_text(machine),
        vcpu=machine.vcpus,
        memory_gb=machine.memory_gib,
        storage_gb=0.0,  # disks are items of their own
        cpu_utilisation_pct=server.cpu.p95 if server and server.cpu else None,
        memory_utilisation_pct=server.memory.p95 if server and server.memory else None,
        environment=Environment.UNSPECIFIED,
    )


def _ran_part_time(server: AzureServer, collected_at: datetime) -> bool:
    """Not known of a stopped server. A new one had no chance to run all the time."""
    if server.state != "running" or (
        server.created_at is not None and collected_at - server.created_at < USAGE_WINDOW
    ):
        return False
    hours = max((one.hours for one in (server.cpu, server.memory) if one), default=WINDOW_HOURS)
    return hours < ALWAYS_ON_SHARE * WINDOW_HOURS


def _price_server(raw: _Raw, sizing: ServerSizing, prices: ServicePrices) -> None:
    if sizing.sized_on_allocated_capacity:
        raw.notes.add(Note.ALLOCATED)
    if "os_licence_not_priced" in sizing.notes:
        raw.notes.add(Note.OS_LICENCE)
    elif LICENCE_NOT_PRICED_NOTES.intersection(sizing.notes):
        raw.notes.add(Note.DATABASE_LICENCE)
    if OS_UNRECOGNISED_NOTE in sizing.notes:
        raw.notes.add(Note.OS_UNKNOWN)
    if sizing.status is not SizingStatus.SIZED or sizing.instance_type is None:
        no_fit = sizing.status is SizingStatus.NO_FIT
        raw.reasons.add(Reason.TOO_LARGE if no_fit else Reason.NOT_PRICED)
        return
    raw.target = sizing.instance_type
    monthly = sizing.compute_on_demand_monthly
    raw.on_demand = None if monthly is None else monthly * raw.count
    operation = "RunInstances:0002" if sizing.os_family is OsFamily.WINDOWS else "RunInstances"
    hourly = prices.ec2_savings_plan(raw.target, operation, Plan.COMPUTE, 1, Payment.NO_UPFRONT)
    if hourly is None:
        raw.notes.add(Note.NO_SAVINGS_PLAN)
    else:
        raw.savings_plan = hourly * HOURS_PER_MONTH * raw.count


def _servers(
    inventory: AzureInventory, prices: ServicePrices, sizes: PricingProvider
) -> list[_Raw]:
    found = []
    x86: list[tuple[_Raw, Server]] = []
    arm: list[tuple[_Raw, Server]] = []
    with_disk = {server for disk in inventory.disks for server in disk.attached_to}
    machines: list[AzureServer | ScaleSet] = [*inventory.servers, *inventory.scale_sets]
    for machine in machines:
        raw, server = _machine(machine)
        found.append(raw)
        if isinstance(machine, AzureServer):
            if _ran_part_time(machine, inventory.collected_at):
                raw.notes.add(Note.PART_TIME)
            if machine.id not in with_disk:
                raw.notes.add(Note.NO_DISK)
        if server:
            (arm if machine.architecture == "arm64" else x86).append((raw, server))
    for wanted, provider, graviton in ((x86, sizes, False), (arm, _ArmOnly(sizes), True)):
        options = SizingOptions(prefer_graviton=graviton)
        report = size_servers([server for _, server in wanted], provider, options)
        for (raw, _), sizing in zip(wanted, report.results, strict=True):
            _price_server(raw, sizing, prices)
    unsure = {
        Note.PART_TIME,
        Note.NO_DISK,
        Note.ALLOCATED,
        Note.SHORT_HISTORY,
        Note.OS_LICENCE,
        Note.DATABASE_LICENCE,
        Note.OS_UNKNOWN,
    }
    for raw in found:
        raw.low = bool(raw.notes & unsure)
        # The category of licences also has those of SQL Server, Red Hat and SUSE.
        raw.licence_cost &= Note.DATABASE_LICENCE not in raw.notes
    return found


# ---------------------------------------------------------------------------
# Disks
# ---------------------------------------------------------------------------


def _volume(disk: Disk) -> tuple[str, int, int] | Reason:
    """Type, IOPS and MiB/s of the EBS volume."""
    if disk.size_gib > MAX_VOLUME_GIB:
        return Reason.TOO_LARGE
    shared = len(disk.attached_to) > 1  # only io2 can be attached to several servers
    if disk.type.startswith("Standard") and not shared:
        return "gp3", GP3_IOPS, GP3_MIBPS
    if disk.iops is None or disk.throughput_mibps is None:
        return Reason.PERFORMANCE_UNKNOWN
    mibps = disk.throughput_mibps
    iops = max(disk.iops, mibps * IOPS_PER_MIBPS)
    gp3_iops = max(GP3_IOPS, min(GP3_MAX_IOPS, disk.size_gib * GP3_IOPS_PER_GIB))
    if not shared and iops <= gp3_iops and mibps <= GP3_MAX_MIBPS:
        return "gp3", iops, mibps
    if iops <= min(IO2_MAX_IOPS, disk.size_gib * IO2_IOPS_PER_GIB) and mibps <= IO2_MAX_MIBPS:
        return "io2", iops, mibps
    return Reason.TOO_FAST


def _disk(disk: Disk, prices: ServicePrices) -> _Raw:
    raw = _Raw(
        Kind.DISK, disk.id, disk.region, (disk.id,), frozenset({disk.id}), (disk.created_at,)
    )
    if disk.state == "unattached":
        raw.notes.add(Note.UNATTACHED)
    if disk.type.endswith("_ZRS"):
        raw.reasons.add(Reason.ZONE_COPIES)
    if len(disk.attached_to) > 1:
        raw.notes.add(Note.SHARED)
    volume = _volume(disk)
    if isinstance(volume, Reason):
        raw.reasons.add(volume)
        return raw
    raw.target, iops, mibps = volume
    if (disk.iops or 0) > iops or (disk.throughput_mibps or 0) > mibps:
        raw.notes.add(Note.LOWER_PERFORMANCE)
    raw.on_demand = list_disk(prices, disk_items(raw.target, disk.size_gib, iops, mibps))
    if raw.on_demand is None:
        raw.reasons.add(Reason.NOT_PRICED)
    return raw


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------

_SQL_ENGINE = ("sqlserver-se", "license-included")
_ENGINES: Final[Mapping[str, tuple[str, str | None]]] = {
    "postgresql": ("postgres", None),
    "mysql": ("mysql", None),
}
_WITH_STANDBYS = {"businesscritical", "premium"}  # of Azure SQL. The price has them


def _is_warehouse(database: Database) -> bool:
    return database.kind == "sql_database" and database.tier.casefold() == "datawarehouse"


def _group(database: Database) -> tuple[str, str]:
    """What becomes one RDS instance: a logical server, or the database itself."""
    if database.kind in ("sql_database", "sql_pool") and not _is_warehouse(database):
        return "sql", database.id.rpartition("/")[0]
    return database.kind, database.id


def _outside(members: Iterable[Database]) -> list[Database]:
    """Those with their own size and storage: a database in a pool uses those of the pool."""
    members = tuple(members)
    ids = {one.id for one in members}
    return [one for one in members if one.pool_id is None or one.pool_id not in ids]


def _vcores(database: Database) -> Decimal | None:
    if database.capacity is None:
        return None
    capacity = Decimal(str(database.capacity))
    if database.capacity_unit == "vcores":
        return capacity
    premium = database.tier.casefold() == "premium"
    return capacity / (PREMIUM_DTUS_PER_VCORE if premium else DTUS_PER_VCORE)


def _sql_memory(database: Database, vcores: Decimal) -> tuple[Decimal, bool]:
    """GiB, and whether the hardware is known. DTUs have none of their own."""
    parts = ["GEN5"] if database.capacity_unit == "dtus" else database.sku.upper().split("_")
    known = next((SQL_GIB_PER_VCORE[part] for part in parts if part in SQL_GIB_PER_VCORE), None)
    return vcores * (known or SQL_GIB_PER_VCORE["GEN5"]), known is not None


class _Databases:
    def __init__(self, prices: ServicePrices) -> None:
        self._prices = prices
        self._classes: dict[tuple[str, Deployment], list[Candidate]] = {}

    def item(self, key: tuple[str, str], members: Sequence[Database]) -> _Raw:
        first, own = members[0], _outside(members)
        raw = _Raw(
            Kind.DATABASE,
            key[1],
            first.region,
            tuple(sorted(one.id for one in members)),
            frozenset(one.id for one in members if one.pool_id is None),
            tuple(one.created_at for one in own),
            databases=members,
        )
        sql = first.kind not in _ENGINES
        raw.low = sql
        raw.notes.add(Note.TODAY_HAS_BACKUPS)
        raw.multi_az = any(
            one.high_availability or (sql and one.tier.casefold() in _WITH_STANDBYS) for one in own
        )
        vcores = _known_sum([_vcores(one) for one in own])
        storage = _known_sum(
            [None if one.storage_gib is None else Decimal(str(one.storage_gib)) for one in own]
        )
        if _is_warehouse(first):
            raw.reasons.add(Reason.DATA_WAREHOUSE)
        elif first.nodes > 1:
            raw.reasons.add(Reason.CLUSTER)
        elif key[0] != "sql" and first.state == "stopped":
            raw.reasons.add(Reason.STOPPED)
        elif any(one.pool_id is not None for one in own):
            raw.reasons.add(Reason.POOL_NOT_IN_FILE)
        elif vcores is None or (not sql and first.memory_gib is None):
            raw.reasons.add(Reason.SIZE_UNKNOWN)
        elif storage is None:
            raw.reasons.add(Reason.STORAGE_UNKNOWN)
        if raw.reasons or vcores is None or storage is None:
            return raw
        if sql:
            found = [_sql_memory(one, _vcores(one) or Decimal(0)) for one in own]
            memory = _sum(size for size, _ in found)
            raw.notes |= {Note.CHECK_EDITION, Note.MAXIMUM_STORAGE}
            if not all(known for _, known in found):
                raw.notes.add(Note.HARDWARE_UNKNOWN)
            if memory > STANDARD_EDITION_GIB:
                raw.notes.add(Note.ABOVE_STANDARD_EDITION)
            if sum(one.kind == "sql_database" for one in members) > MANY_DATABASES:
                raw.notes.add(Note.MANY_DATABASES)
        else:
            memory = Decimal(str(first.memory_gib))
        self._notes(raw, own, storage)
        burstable = not sql and first.tier.casefold() == "burstable"
        self._price(raw, _ENGINES.get(first.kind, _SQL_ENGINE), vcores, memory, storage, burstable)
        return raw

    @staticmethod
    def _notes(raw: _Raw, own: Sequence[Database], storage: Decimal) -> None:
        for note, applies in {
            Note.ONE_SERVER: len(raw.resources) > 1,
            Note.STORAGE_ABOVE_LIMIT: storage > MAX_DATABASE_GIB,
            Note.SERVERLESS: any(one.serverless for one in own),
            Note.NEW_LICENCE_COST: any(one.licence == "BasePrice" for one in own),
            # Multi-AZ has one copy.
            Note.REPLICAS: any(one.replicas > 1 for one in own),
            Note.PERFORMANCE_NOT_INCLUDED: any((one.iops or 0) > GP3_IOPS for one in own),
        }.items():
            if applies:
                raw.notes.add(note)
        raw.low |= Note.STORAGE_ABOVE_LIMIT in raw.notes

    def _price(
        self,
        raw: _Raw,
        engine: tuple[str, str | None],
        vcores: Decimal,
        memory: Decimal,
        storage: Decimal,
        burstable: bool,
    ) -> None:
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
            raw.reasons.add(Reason.TOO_LARGE)
        elif cheapest is None or not isinstance(disk, TieredPrice):
            raw.reasons.add(Reason.NOT_PRICED)
        else:
            raw.target = cheapest.name
            raw.on_demand = cheapest.price * HOURS_PER_MONTH + disk.cost(
                max(storage, Decimal(MIN_DATABASE_GIB))
            )


def _databases(databases: Iterable[Database], prices: ServicePrices) -> list[_Raw]:
    groups: dict[tuple[str, str], list[Database]] = defaultdict(list)
    for database in sorted(databases, key=lambda one: one.id):
        groups[_group(database)].append(database)
    rds = _Databases(prices)
    return [rds.item(key, members) for key, members in groups.items()]


# ---------------------------------------------------------------------------
# Blob storage
# ---------------------------------------------------------------------------

# Azure's tiers in lower case to the storage types of S3. Page blobs ("Standard" and "P4" to "P60")
# are mostly disks of servers, and have no mapping. "Untiered" is an account of the first version.
_S3_TYPES: Final = {
    "hot": "StandardStorage",
    "untiered": "StandardStorage",
    "premium": "StandardStorage",
    "cool": "StandardIAStorage",
    "cold": "GlacierInstantRetrievalStorage",
    "archive": "GlacierStorage",
}


def _storage(accounts: Sequence[StorageAccount], prices: ServicePrices) -> list[_Raw]:
    """The price tiers count all accounts together, and each account gets its share."""
    sizes = [
        [(_S3_TYPES.get(blob.tier.casefold()), blob) for blob in one.blobs or () if blob.size_bytes]
        for one in accounts
    ]
    everything: dict[str | None, int] = defaultdict(int)
    for blobs in sizes:
        for s3_type, blob in blobs:
            everything[s3_type] += blob.size_bytes
    found = []
    for account, blobs in zip(accounts, sizes, strict=True):
        raw = _Raw(Kind.STORAGE, account.id, account.region, (account.id,), frozenset({account.id}))
        raw.notes.add(Note.TODAY_HAS_REQUESTS)
        fast = any(blob.tier.casefold() == "premium" for _, blob in blobs)
        if fast:
            raw.notes.add(Note.SLOWER_STORAGE)
        if fast or account.sku.casefold().startswith("premium"):
            raw.reasons.add(Reason.PREMIUM_STORAGE)
        if "G" in account.sku.upper().rpartition("_")[2]:  # GRS, RAGRS, GZRS and RAGZRS
            raw.reasons.add(Reason.SECOND_REGION)
        if account.blobs is None:
            raw.reasons.add(Reason.SIZE_UNKNOWN)
        elif not blobs:
            raw.reasons.add(Reason.NO_BLOBS)
        elif any(s3_type is None for s3_type, _ in blobs):
            raw.reasons.add(Reason.TIER_NOT_MAPPED)
        else:
            raw.on_demand = _known_sum(
                [
                    tier_share(
                        prices.bucket_storage(s3_type or ""), blob.size_bytes, everything[s3_type]
                    )
                    for s3_type, blob in blobs
                ]
            )
            if raw.on_demand is None:
                raw.reasons.add(Reason.NOT_PRICED)
        found.append(raw)
    return found


# ---------------------------------------------------------------------------
# The bill
# ---------------------------------------------------------------------------

LICENCES: Final = "Virtual Machines Licenses"
_MACHINES = frozenset({"Virtual Machines"})
_CATEGORIES: Final[Mapping[Kind, frozenset[str]]] = {
    Kind.SERVER: _MACHINES,
    Kind.SCALE_SET: _MACHINES,
    Kind.DISK: frozenset({"Storage"}),
    Kind.STORAGE: frozenset({"Storage"}),
    Kind.DATABASE: frozenset(
        {
            "SQL Database",
            "SQL Managed Instance",
            "Azure Database for PostgreSQL",
            "Azure Database for MySQL",
            "SQL Data Warehouse",
            "Azure Synapse Analytics",
        }
    ),
}


def _read_bill(inventory: AzureInventory, raw: Sequence[_Raw]) -> Mapping[tuple[str, str], Decimal]:
    """Gives each item its cost of today. The rest, by currency and category, is the result."""
    owners = {(str(one.kind), resource): one for one in raw for resource in one.resources}
    rest: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for subscription in inventory.subscriptions:
        currency = subscription.cost.currency
        if currency is None:
            continue
        for entry in subscription.cost.resources:
            owner = owners.get((entry.list or "", entry.id or ""))
            if (
                owner is None
                or entry.id is None
                or entry.category not in _CATEGORIES[owner.kind]
                and not (entry.category == LICENCES and owner.licence_cost)
            ):
                rest[currency, entry.category] += entry.amount
                continue
            owner.currency = currency
            owner.seen.add(entry.id)
            owner.today = (owner.today or Decimal(0)) + entry.amount
            usd = entry.amount if currency == "USD" else entry.usd
            if usd is not None:  # in all entries of a subscription or in none
                owner.usd = (owner.usd or Decimal(0)) + usd
    return rest


def _check_both_sides(inventory: AzureInventory, raw: Iterable[_Raw]) -> None:
    months = {s.key: s.cost.month for s in inventory.subscriptions}
    for one in raw:
        month = months[one.id.split("/", 1)[0]]
        # As text, because year 1 has no month before it.
        start = f"{month}-01T00:00:00+00:00"
        if month and any(created and created.isoformat() > start for created in one.created):
            one.reasons.add(Reason.NEW)
        if one.today is None or one.today <= 0 or not one.billed <= one.seen:
            one.reasons.add(Reason.NO_COST)
        if one.on_demand is None or one.usd is None:
            continue
        if one.on_demand < one.usd * MIN_REAL_TO_LIST:
            one.reasons.add(Reason.PRICE_FAR_BELOW_COST)
        other = one.reasons & {Reason.SECOND_REGION, Reason.PREMIUM_STORAGE}
        if one.kind is Kind.STORAGE and not other and one.on_demand < one.usd * MIN_BLOB_TO_COST:
            one.reasons.add(Reason.COST_NOT_ONLY_BLOBS)


# ---------------------------------------------------------------------------
# Without a bill: Azure's list prices
# ---------------------------------------------------------------------------

# These speak of a bill: what else is in it, and which month it is of.
_OF_A_BILL = {Reason.COUNT_CAN_DIFFER, Note.TODAY_HAS_BACKUPS, Note.TODAY_HAS_REQUESTS}
# Without a cost worth naming, so a missing price of them says nothing about the estimate.
_FREE = {Reason.DEALLOCATED, Reason.STOPPED, Reason.NO_SERVERS, Reason.NO_BLOBS}


def without_cost(inventory: AzureInventory) -> bool:
    return all(one.cost.currency is None for one in inventory.subscriptions)


def _estimate(
    inventory: AzureInventory, raw: Iterable[_Raw], prices: Mapping[str, AzurePrices]
) -> None:
    """Gives each item its list price as the cost of today. `prices` is by Azure region."""
    # An ID is unique only within its list.
    servers = {one.id: one for one in inventory.servers}
    sets = {one.id: one for one in inventory.scale_sets}
    disks = {one.id: one for one in inventory.disks}
    accounts = {one.id: one for one in inventory.storage_accounts}
    for one in raw:
        one.reasons -= _OF_A_BILL
        one.notes -= _OF_A_BILL
        region = prices.get(one.region)
        amount = None
        if region is None:
            pass
        elif one.kind is Kind.SERVER:
            amount = machine_cost(servers[one.id], region)
        elif one.kind is Kind.SCALE_SET:
            amount = machine_cost(sets[one.id], region)
        elif one.kind is Kind.DISK:
            amount = disk_cost(disks[one.id], region)
        elif one.kind is Kind.STORAGE:
            amount = storage_cost(accounts[one.id], region)
        else:
            amount = databases_cost(one.databases, region)
        if amount:
            one.currency, one.today, one.usd = "USD", amount, amount
        elif not one.reasons & _FREE:
            one.reasons.add(Reason.NO_AZURE_PRICE)


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def _share(raw: Iterable[_Raw], amount: Callable[[_Raw], Decimal | None]) -> Decimal | None:
    """The compared part of the analysed cost. A refund has no part in it."""
    costs = [(max(amount(one) or Decimal(0), Decimal(0)), not one.reasons) for one in raw]
    whole = _sum(cost for cost, _ in costs)
    return _sum(cost for cost, compared in costs if compared) / whole if whole else None


def _totals(
    raw: Sequence[_Raw], rest: Mapping[tuple[str, str], Decimal]
) -> tuple[CurrencyTotal, ...]:
    found = []
    currencies = {one.currency for one in raw if one.currency} | {currency for currency, _ in rest}
    for currency in sorted(currencies):
        items = [one for one in raw if one.currency == currency]
        whole = _sum(one.today or Decimal(0) for one in items)
        compared = cents(_sum(one.today or Decimal(0) for one in items if not one.reasons))
        analysed = cents(whole)
        total = cents(whole + _sum(cost for (name, _), cost in rest.items() if name == currency))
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


def _too_few_prices(raw: Iterable[_Raw]) -> bool:
    """Without a price an item has no cost here, so the share of the cost does not show it. Its AWS
    price shows whether it is a large one."""
    items = [one for one in raw if not one.reasons & _FREE]
    known = [one for one in items if one.usd is not None]
    aws, known_aws = (_sum(one.on_demand or Decimal(0) for one in some) for some in (items, known))
    return len(known) < MIN_PRICED_SHARE * len(items) or known_aws < MIN_PRICED_SHARE * aws


def _compare(raw: Sequence[_Raw], estimated: bool) -> Comparison:
    items = [one for one in raw if not one.reasons]
    today = _known_sum([one.usd for one in items])
    on_demand = _known_sum([one.on_demand for one in items])
    plan = _known_sum([one.with_plan() for one in items])
    share = _share(raw, lambda one: one.usd)
    gap = None
    if not items:
        gap = NoSaving.NOTHING_COMPARED
    elif any(one.today is not None and one.usd is None for one in raw):
        gap = NoSaving.NO_USD
    elif estimated and _too_few_prices(raw):
        gap = NoSaving.TOO_FEW_PRICES
    elif share is None or share < MIN_PRICED_SHARE:
        gap = NoSaving.SHARE_TOO_SMALL

    def saving(aws: Decimal | None) -> Decimal | None:
        return None if gap or today is None or aws is None else cents(today) - cents(aws)

    return Comparison(
        items=len(items),
        today_usd=_cents(today),
        low_confidence_usd=None
        if today is None
        else cents(_sum(one.usd or Decimal(0) for one in items if one.low)),
        aws_on_demand=_cents(on_demand),
        aws_savings_plan=_cents(plan),
        saving_on_demand=saving(on_demand),
        saving_savings_plan=saving(plan),
        no_saving=gap,
    )


def _data(inventory: AzureInventory) -> AzureDataToMove:
    disks = Decimal(sum(one.size_gib for one in inventory.disks))
    known, unknown = Decimal(0), 0
    for one in _outside(inventory.databases):
        if one.storage_gib is None:
            unknown += 1
        else:
            known += Decimal(str(one.storage_gib)) * one.nodes
    accounts = inventory.storage_accounts
    blobs = billing_gb(sum(b.size_bytes for one in accounts for b in one.blobs or ()))
    return AzureDataToMove(
        disks_gb=cents(disks),
        databases_gb=cents(known),
        blobs_gb=cents(blobs),
        total_gb=cents(disks + known + blobs),
        unknown_sizes=unknown + sum(one.blobs is None for one in accounts),
    )


def plan_azure_move(
    inventory: AzureInventory,
    prices: ServicePrices,
    sizes: PricingProvider,
    target_region: str,
    list_prices: Mapping[str, AzurePrices] | None = None,
) -> AzureMovePlan:
    """Map the estate to `target_region` and compare the cost.

    `list_prices`, by Azure region, are only for an inventory without any cost: an estimate is
    never mixed with a bill. Raises ValueError otherwise, and when a price file is for another
    Region.
    """
    if list_prices is not None and not without_cost(inventory):
        raise ValueError("the inventory has a cost of its own")
    if any(one.region != region for region, one in (list_prices or {}).items()):
        raise ValueError("a price file is not for its Azure region")
    if prices.region != target_region or sizes.region != target_region:
        raise ValueError("a price file is not for the target Region")
    with localcontext(CONTEXT):
        return _plan(inventory, prices, sizes, target_region, list_prices)


def _plan(
    inventory: AzureInventory,
    prices: ServicePrices,
    sizes: PricingProvider,
    target_region: str,
    list_prices: Mapping[str, AzurePrices] | None,
) -> AzureMovePlan:
    raw = [
        *_servers(inventory, prices, sizes),
        *(_disk(disk, prices) for disk in inventory.disks),
        *_databases(inventory.databases, prices),
        *_storage(inventory.storage_accounts, prices),
    ]
    order = list(Kind)
    raw.sort(key=lambda one: (order.index(one.kind), one.id, one.resources))
    rest: Mapping[tuple[str, str], Decimal] = {}
    if list_prices is None:
        rest = _read_bill(inventory, raw)
        _check_both_sides(inventory, raw)
    else:
        _estimate(inventory, raw, list_prices)
    priced = [one for one in raw if one.on_demand is not None]
    return AzureMovePlan(
        target_region=target_region,
        items=tuple(one.rounded() for one in raw),
        totals=_totals(raw, rest),
        not_analysed=tuple(
            NotAnalysed(currency, category, cents(amount))
            for (currency, category), amount in sorted(
                rest.items(), key=lambda one: (one[0][0], -one[1], one[0][1])
            )
            if amount
        ),
        comparison=_compare(raw, list_prices is not None),
        aws_on_demand=_cents(_known_sum([one.on_demand for one in priced])),
        aws_savings_plan=_cents(_known_sum([one.with_plan() for one in priced])),
        without_aws_price=len(raw) - len(priced),
        data=_data(inventory),
        not_priced=NOT_PRICED,
        summary=summarise(inventory),
        estimated=list_prices is not None,
        customer_presentable=prices.presentable
        and all(one.presentable for one in (list_prices or {}).values())
        and isinstance(sizes, SnapshotPricingProvider)
        and sizes.presentable,
    )
