"""Strict reader for the Google Cloud inventory file. docs/gcp-inventory-format.md is the contract.

The uploaded file is untrusted (CLAUDE.md rules 5 and 6). `parse_gcp_inventory` never raises on bad
input: it returns a `GcpInventory`, or a `GcpInventoryError` that names the place in the format and
never the content. One bad value refuses the whole file, because a list with a part missing would
give a wrong total.

Text may start with = + - or @. Any CSV or XLSX export must escape it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from migrateiq.core.inventory_checks import (
    MESSAGES,
    BadValueError,
    Check,
    Limits,
    Usage,
    anything,
    boolean,
    collector_version,
    decimal,
    integer,
    is_last_full_month,
    list_of,
    number,
    object_of,
    one_of,
    optional,
    pattern,
    read_document,
    require_unique,
    text,
    totals,
    unique,
    usage,
    utc_time,
    year_month,
)

FORMAT = "migrateiq-gcp-inventory"

MAX_BYTES = 20 * 1024 * 1024
# Checked before json.loads builds anything. The deepest valid value is
# file > billing_accounts > account > lines > line > credits > credit. The lists of the contract
# allow more entries than these counts, but a file with real names reaches MAX_BYTES first.
MAX_DEPTH = 7
MAX_CONTAINERS = 600_000
MAX_COMMAS = 1_200_000

MAX_PROJECTS = 500
MAX_BILLING_ACCOUNTS = 100
MAX_PRICE_ITEMS = 10_000
MAX_LINES = 60_000
MAX_CREDITS = 20
MAX_COUNTED = 10_000
MAX_SERVERS = 5_000
MAX_DISKS = 20_000
MAX_SQL_INSTANCES = 5_000
MAX_ALLOYDB_CLUSTERS = 1_000
MAX_ALLOYDB_INSTANCES = 5_000
MAX_SPANNER_INSTANCES = 1_000
MAX_BUCKETS = 10_000
MAX_COMMITMENTS = 2_000
MAX_NODE_GROUPS = 1_000
MAX_ATTACHMENTS = 2_500  # Google: a Hyperdisk ML volume can be read by 2,500 servers
MAX_LICENCES = 32
MAX_BUCKET_SIZES = 40
SHORT_TEXT = 64
LONG_TEXT = 256
ID_TEXT = 400
MAX_VCPUS = 10_000
MAX_MEMORY_GIB = 100_000
MAX_GPUS = 1_000
MAX_NODES = 1_000
MAX_GIB = 10_000_000
MAX_RATE = 10_000_000  # IOPS and MiB/s
MAX_BYTES_STORED = 10**18
MAX_COMMITTED = 10_000_000
MAX_PROCESSING_UNITS = 100_000_000
MAX_COUNT = 10**9

# Credits that end, or are a form of payment. Without them the cost of a month is what the customer
# pays in the long run. Every other type is a discount that belongs to the price.
ONE_TIME_CREDITS = frozenset({"PROMOTION"})
KNOWN_CREDITS = ONE_TIME_CREDITS | {
    "COMMITTED_USAGE_DISCOUNT",
    "COMMITTED_USAGE_DISCOUNT_DOLLAR_BASE",
    "DISCOUNT",
    "FEE_UTILIZATION_OFFSET",
    "FREE_TIER",
    "RESELLER_MARGIN",
    "SPENDING_BASED_DISCOUNT",
    "SUBSCRIPTION_BENEFIT",
    "SUSTAINED_USAGE_DISCOUNT",
}

WARNING_MONTH_INCOMPLETE = "month_incomplete"
WARNING_MONTH_NOT_FINAL = "month_not_final"
WARNING_UNKNOWN_CREDIT = "unknown_credit"
WARNING_NO_USD = "no_usd"
# The collector writes these two itself, in `notes`. With both, the cost of today can be too low.
WARNING_LATE_COSTS = "late_costs_missing"
WARNING_SMALL_COSTS = "small_costs_merged"
NOTES = (WARNING_LATE_COSTS, WARNING_SMALL_COSTS)
# Our own margin: Google makes the invoice "in early February" for January, without a day.
LAST_DAY_OF_CHANGES = 5

WITH_LINES = ("available", "standard_only")
WITHOUT_LINES = ("no_export", "no_data", "denied", "not_asked", "error")
# The bill can name a resource for these kinds, and a commitment for its fee. For the others the
# collector leaves it out.
KINDS_WITH_RESOURCE = ("usage", "earlier_month", "adjustment")
KINDS = (*KINDS_WITH_RESOURCE, "commitment_fee", "tax", "rounding", "other")

PARTS = frozenset(
    {
        "servers",
        "managed_groups",
        "kubernetes",
        "disks",
        "sql_instances",
        "alloydb",
        "spanner_instances",
        "buckets",
        "commitments",
        "node_groups",
        "sizes",
        "usage",
        "storage_used",
        "billing_account",
    }
)

_MESSAGES = {
    **MESSAGES,
    "not_an_inventory": "The file is not a MigrateIQ Google Cloud inventory.",
    "unknown_project": "An entry is in a project that the file does not list.",
    "unknown_billing_account": "A project has a billing account that the file does not list.",
    "unknown_price_item": "A cost has a price item that the file does not list.",
    "unknown_resource": "An entry names a resource that the file does not list.",
    "total_differs": "The costs do not add up to the total.",
}


@dataclass(frozen=True, slots=True)
class GcpInventoryError:
    code: str
    message: str
    # Place in the format, such as "servers[12].state". Never content from the file.
    where: str = ""


@dataclass(frozen=True, slots=True)
class Project:
    key: str
    name: str
    billing_account: str | None  # None: could not be read
    unread: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PriceItem:
    id: str
    service_id: str
    service: str
    name: str


@dataclass(frozen=True, slots=True)
class Credit:
    type: str
    amount: Decimal  # normally negative
    usd: Decimal | None


@dataclass(frozen=True, slots=True)
class CostLine:
    project: str | None
    list: str | None  # which list holds the resource: a server and a disk can have the same ID
    id: str | None
    price_item: str | None
    region: str | None
    kind: str
    amount: Decimal  # before credits
    usd: Decimal | None
    credits: tuple[Credit, ...]

    @property
    def net(self) -> Decimal:
        """What the line adds to the bill, after all credits."""
        return self.amount + sum((c.amount for c in self.credits), Decimal(0))

    @property
    def net_usd(self) -> Decimal | None:
        return _added_usd(self.usd, self.credits)

    @property
    def lasting(self) -> Decimal:
        """After the discounts that belong to the price, before credits that end."""
        return self.net - self.one_time

    @property
    def lasting_usd(self) -> Decimal | None:
        return _added_usd(self.usd, (c for c in self.credits if c.type not in ONE_TIME_CREDITS))

    @property
    def one_time(self) -> Decimal:
        found = (c.amount for c in self.credits if c.type in ONE_TIME_CREDITS)
        return sum(found, Decimal(0))


def _added_usd(usd: Decimal | None, credits: Iterable[Credit]) -> Decimal | None:
    # USD is in all amounts of a billing account or in none, so no credit is lost here.
    if usd is None:
        return None
    return usd + sum((c.usd for c in credits if c.usd is not None), Decimal(0))


@dataclass(frozen=True, slots=True)
class Counted:
    project: str | None
    service: str
    count: int


@dataclass(frozen=True, slots=True)
class BillingAccount:
    """`lines` hold each part of the bill once: their `net` adds up to `total` exactly."""

    key: str
    status: str
    month: str | None
    currency: str | None
    first_usage: datetime | None
    last_usage: datetime | None
    other_projects: bool | None
    total: Decimal | None
    total_usd: Decimal | None
    lines: tuple[CostLine, ...]
    counted: tuple[Counted, ...]
    notes: tuple[str, ...]  # what the collector could not do, from NOTES

    @property
    def warnings(self) -> tuple[str, ...]:
        """Reasons to doubt the amounts, none of which is a refusal."""
        if self.month is None:
            return ()
        found = []
        start, end = _bounds(self.month)
        # Google's month starts at midnight in US Pacific time: 07:00 or 08:00 UTC.
        if (
            self.first_usage is None
            or self.last_usage is None
            or self.first_usage >= start + timedelta(hours=32)
            or self.last_usage < end - timedelta(hours=16)
        ):
            found.append(WARNING_MONTH_INCOMPLETE)
        if any(c.type not in KNOWN_CREDITS for line in self.lines for c in line.credits):
            found.append(WARNING_UNKNOWN_CREDIT)
        if self.total_usd is None:
            found.append(WARNING_NO_USD)
        return (*found, *self.notes)


@dataclass(frozen=True, slots=True)
class GcpServer:
    id: str
    name: str
    region: str
    zone: str
    state: str
    machine_type: str
    vcpus: int | None
    memory_gib: float | None
    custom: bool
    shared_core: bool
    architecture: str | None
    gpus: int
    gpu_type: str | None
    local_ssd_gib: int
    os: str
    licences: tuple[str, ...]
    spot: bool
    sole_tenant: bool
    managed_group: str | None
    kubernetes: bool
    created_at: datetime | None
    cpu: Usage | None
    memory: Usage | None


@dataclass(frozen=True, slots=True)
class GcpDisk:
    id: str
    name: str
    region: str
    zones: tuple[str, ...]  # two: a copy in each
    type: str
    size_gib: int
    iops: int | None  # only what was provisioned, never what follows from the size
    throughput_mibps: int | None
    in_storage_pool: bool
    state: str
    attached_to: tuple[str, ...]  # can name a server that is not in the file
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class SqlInstance:
    id: str
    name: str
    region: str
    engine: str
    version: str
    edition: str | None
    role: str
    primary_id: str | None  # can name an instance that is not in the file
    state: str
    tier: str
    vcpus: int | None  # of one node, like memory_gib
    memory_gib: float | None
    shared_core: bool
    storage_type: str | None
    storage_gib: int | None
    storage_used_bytes: int | None
    iops: int | None
    throughput_mibps: int | None
    standby: bool
    nodes: int
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class AlloyDbCluster:
    id: str
    name: str
    region: str
    version: str | None
    role: str
    state: str
    trial: bool
    storage_used_bytes: int | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class AlloyDbInstance:
    id: str
    name: str
    region: str
    role: str
    state: str
    machine_type: str | None
    vcpus: int | None  # of one node, like memory_gib
    memory_gib: float | None
    standby: bool
    nodes: int
    created_at: datetime | None

    @property
    def cluster_id(self) -> str:
        return self.id.rsplit("/", 1)[0]


@dataclass(frozen=True, slots=True)
class SpannerInstance:
    id: str
    name: str
    config: str
    region: str | None  # None: more than one region, or a configuration of the customer
    edition: str | None
    processing_units: int | None
    autoscaling: bool
    free: bool
    state: str
    storage_used_bytes: int | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class BucketSize:
    storage_class: str
    kind: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class Bucket:
    id: str
    name: str
    location: str
    location_type: str
    default_class: str
    autoclass: bool
    sizes: tuple[BucketSize, ...] | None  # None: could not be read
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class Commitment:
    id: str
    name: str
    region: str
    state: str
    category: str
    type: str
    months: int | None
    vcpus: int
    memory_gib: float
    gpus: int
    local_ssd_gib: int
    licences: int
    auto_renew: bool
    starts_at: datetime | None
    ends_at: datetime | None


@dataclass(frozen=True, slots=True)
class NodeGroup:
    id: str
    name: str
    region: str
    zone: str
    state: str
    node_type: str | None
    nodes: int
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class GcpInventory:
    collector_version: str
    label: str
    collected_at: datetime
    projects: tuple[Project, ...]
    billing_accounts: tuple[BillingAccount, ...]
    price_items: tuple[PriceItem, ...]
    servers: tuple[GcpServer, ...]
    disks: tuple[GcpDisk, ...]
    sql_instances: tuple[SqlInstance, ...]
    alloydb_clusters: tuple[AlloyDbCluster, ...]
    alloydb_instances: tuple[AlloyDbInstance, ...]
    spanner_instances: tuple[SpannerInstance, ...]
    buckets: tuple[Bucket, ...]
    commitments: tuple[Commitment, ...]
    node_groups: tuple[NodeGroup, ...]


# ---------------------------------------------------------------------------
# The format
# ---------------------------------------------------------------------------

_GUID = re.compile(r"[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}")
_BILLING_ACCOUNT_ID = re.compile(
    r"(?<![0-9A-Za-z])[0-9A-Fa-f]{6}([-_])[0-9A-Fa-f]{6}\1[0-9A-Fa-f]{6}(?![0-9A-Za-z])"
)
# Starts only at the beginning of a word and is possessive, so hostile text takes linear time.
# Everything outside ASCII counts as a letter: Python's \w leaves out the vowel signs of Hindi.
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+\x80-\U0010ffff-])[A-Za-z0-9._%+\x80-\U0010ffff-]++"
    r"@[A-Za-z0-9\x80-\U0010ffff-]++(?:\.[A-Za-z0-9\x80-\U0010ffff-]++)++"
)
_REPLACEMENTS = ("PROJECT", "EMAIL", "ID")


def _redact(value: str) -> str:
    """A second line of defence. Project IDs and numbers are only known to the collector."""
    if "@" in value:
        value = _EMAIL.sub("EMAIL", value)
    return _BILLING_ACCOUNT_ID.sub("ID", _GUID.sub("ID", value))


_PROJECT_KEY = re.compile(r"p(?:[1-9][0-9]?|[1-4][0-9]{2}|500)")
_BILLING_KEY = re.compile(r"b(?:[1-9][0-9]?|100)")

_short = text(SHORT_TEXT, _redact)
_long = text(LONG_TEXT, _redact)
_id_text = text(ID_TEXT, _redact)
_location = pattern(re.compile(r"[a-z0-9-]{1,32}"))  # a region, a zone, or "us"
_code = pattern(re.compile(r"[a-z0-9_-]{1,64}"))  # a type or state of Google in lower case
_capital_code = pattern(re.compile(r"[A-Z][A-Z0-9_]{0,63}"))
_project_key = pattern(_PROJECT_KEY)
_billing_key = pattern(_BILLING_KEY)
_price_item_id = pattern(re.compile(r"[0-9A-Za-z]{4}-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}"))

_time_or_null = optional(utc_time)
_rate = optional(integer(0, MAX_RATE))
_bytes_or_null = optional(integer(0, MAX_BYTES_STORED))
_vcpus = optional(integer(1, MAX_VCPUS))
_memory = optional(number(MAX_MEMORY_GIB, above_zero=True))
_nodes = integer(1, MAX_NODES)


def _parts(value: str) -> list[str]:
    """Of an ID or a licence. A replaced value is the only thing in upper case."""
    rest = value
    for word in _REPLACEMENTS:
        rest = rest.replace(word, "")
    parts = value.split("/")
    if rest != rest.lower() or not all(part.strip() for part in parts):
        raise BadValueError("invalid_value")
    return parts


def _id(length: int) -> Check:
    """`length`: how many parts the ID has, the project key included."""

    def check(value: Any) -> str:
        found = _id_text(value)
        parts = _parts(found)
        if len(parts) != length or not _PROJECT_KEY.fullmatch(parts[0]):
            raise BadValueError("invalid_value")
        return found

    return check


def _any_id(value: Any) -> str:
    """Of a resource with a cost. The list decides which form is right: the ID must be in it."""
    found = _id_text(value)
    if not _PROJECT_KEY.fullmatch(_parts(found)[0]):
        raise BadValueError("invalid_value")
    return found


def _licence(value: Any) -> str:
    found = _long(value)
    if len(_parts(found)) != 2:
        raise BadValueError("invalid_value")
    return found


def _project_of(resource_id: str) -> str:
    return resource_id.split("/", 1)[0]


def _location_of(resource_id: str) -> str:
    return resource_id.split("/", 2)[1]


def _consistent[T](build: type[T], holds: Callable[[T], bool]) -> Callable[..., T]:
    def read(**fields: Any) -> T:
        found = build(**fields)
        if not holds(found):
            raise BadValueError("inconsistent")
        return found

    return read


def _zone_fits(item: GcpServer | NodeGroup) -> bool:
    return item.zone.startswith(f"{item.region}-") and _location_of(item.id) == item.zone


def _in_its_region(item: SqlInstance | AlloyDbCluster | AlloyDbInstance | Commitment) -> bool:
    return _location_of(item.id) == item.region


def _server_holds(server: GcpServer) -> bool:
    group = server.managed_group
    return (
        _zone_fits(server)
        and (server.vcpus is None) == (server.memory_gib is None)
        and (server.gpus == 0) == (server.gpu_type is None)
        and (
            group is None
            or (
                _project_of(group) == _project_of(server.id)
                and _location_of(group) in (server.zone, server.region)
            )
        )
    )


def _disk_holds(disk: GcpDisk) -> bool:
    return (
        1 <= len(disk.zones) <= 2
        and all(zone.startswith(f"{disk.region}-") for zone in disk.zones)
        and _location_of(disk.id) == (disk.zones[0] if len(disk.zones) == 1 else disk.region)
    )


_CUSTOM_TIER = re.compile(r"db-custom-(?:.*-)?([0-9]+)-([0-9]+)")  # db-custom-N4-2-4096: 4096 MB


def _tier_holds(instance: SqlInstance) -> bool:
    custom = _CUSTOM_TIER.fullmatch(instance.tier)
    if custom is None:
        return True
    vcpus, memory_mb = map(int, custom.groups())
    return instance.vcpus in (None, vcpus) and (
        instance.memory_gib is None or abs(instance.memory_gib - memory_mb / 1024) <= 0.01
    )


def _sql_holds(instance: SqlInstance) -> bool:
    primary = instance.primary_id
    return (
        _in_its_region(instance)
        and _tier_holds(instance)
        and (instance.nodes == 1 or instance.role == "read_pool")
        and (
            primary is None
            or (
                instance.role != "primary"
                and primary != instance.id
                and _project_of(primary) == _project_of(instance.id)
            )
        )
    )


def _alloydb_instance_holds(instance: AlloyDbInstance) -> bool:
    if instance.role == "read_pool":
        return _in_its_region(instance) and not instance.standby
    return _in_its_region(instance) and instance.nodes == 1


def _spanner_holds(instance: SpannerInstance) -> bool:
    kind, _, region = instance.config.partition("-")
    return _location_of(instance.id) == instance.config and instance.region == (
        region if kind == "regional" else None
    )


def _commitment_holds(commitment: Commitment) -> bool:
    start, end = commitment.starts_at, commitment.ends_at
    return _in_its_region(commitment) and (start is None or end is None or start <= end)


def _build_bucket(**fields: Any) -> Bucket:
    bucket = Bucket(**fields)
    if _location_of(bucket.id) != bucket.location:
        raise BadValueError("inconsistent")
    require_unique("sizes", ((size.storage_class, size.kind) for size in bucket.sizes or ()))
    return bucket


def _build_line(**fields: Any) -> CostLine:
    line = CostLine(**fields)
    require_unique("credits", ((credit.type,) for credit in line.credits))
    may_name_it = line.kind in KINDS_WITH_RESOURCE or (
        line.kind == "commitment_fee" and line.list == "commitments"
    )
    if (line.list is None) != (line.id is None) or (
        line.id is not None and not (may_name_it and line.project == _project_of(line.id))
    ):
        raise BadValueError("inconsistent")
    return line


def _bounds(month: str) -> tuple[datetime, datetime]:
    """Start of the month and of the next one, in UTC. The reader has checked the month before."""
    year, number_of_month = map(int, month.split("-"))
    following = (year + 1, 1) if number_of_month == 12 else (year, number_of_month + 1)
    return datetime(year, number_of_month, 1, tzinfo=UTC), datetime(*following, 1, tzinfo=UTC)


def _build_billing_account(**fields: Any) -> BillingAccount:
    account = BillingAccount(**fields)
    if account.status in WITHOUT_LINES:
        if any(
            value is not None and value != ()
            for name, value in fields.items()
            if name not in ("key", "status")
        ):
            raise BadValueError("inconsistent")
        return account
    if (
        account.month is None
        or account.currency is None
        or account.other_projects is None
        or account.total is None
        or not account.lines
        or (account.first_usage is None) != (account.last_usage is None)
        or (
            account.status == "standard_only"
            and (
                account.counted
                or account.notes
                or any(line.id is not None for line in account.lines)
            )
        )
    ):
        raise BadValueError("inconsistent")
    has_usd = account.total_usd is not None
    parts: list[CostLine | Credit] = [*account.lines]
    parts += (credit for line in account.lines for credit in line.credits)
    if any(
        (part.usd is not None) != has_usd or (account.currency == "USD" and part.usd != part.amount)
        for part in parts
    ):
        raise BadValueError("inconsistent")
    require_unique(
        "lines",
        ((e.project, e.list, e.id, e.price_item, e.region, e.kind) for e in account.lines),
    )
    require_unique("counted", ((entry.project, entry.service) for entry in account.counted))
    if sum((line.net for line in account.lines), Decimal(0)) != account.total:
        raise BadValueError("total_differs", ".total")
    if has_usd:
        in_usd = (line.net_usd for line in account.lines)
        if sum((usd for usd in in_usd if usd is not None), Decimal(0)) != account.total_usd:
            raise BadValueError("total_differs", ".total_usd")
    return account


_read_project = object_of(
    _consistent(
        Project,
        lambda project: (project.billing_account is None) == ("billing_account" in project.unread),
    ),
    {
        "key": _project_key,
        "name": _short,
        "billing_account": optional(_billing_key),
        "unread": unique(list_of(one_of(*PARTS), len(PARTS))),
    },
)

_MONEY: Mapping[str, Check] = {"amount": decimal, "usd": optional(decimal)}

_NAMED: Mapping[str, Check] = {"id": _id(3), "name": _long}
_RESOURCE: Mapping[str, Check] = {**_NAMED, "region": _location}

_LISTS: Mapping[str, Check] = {
    "servers": list_of(
        object_of(
            _consistent(GcpServer, _server_holds),
            {
                **_RESOURCE,
                "zone": _location,
                "state": one_of("running", "stopped", "suspended", "other"),
                "machine_type": _code,
                "vcpus": _vcpus,
                "memory_gib": _memory,
                "custom": boolean,
                "shared_core": boolean,
                "architecture": optional(one_of("x64", "arm64")),
                "gpus": integer(0, MAX_GPUS),
                "gpu_type": optional(_code),
                "local_ssd_gib": integer(0, MAX_GIB),
                "os": one_of("windows", "linux", "unknown"),
                "licences": unique(list_of(_licence, MAX_LICENCES)),
                "spot": boolean,
                "sole_tenant": boolean,
                "managed_group": optional(_id(3)),
                "kubernetes": boolean,
                "created_at": _time_or_null,
                "cpu": usage,
                "memory": usage,
            },
        ),
        MAX_SERVERS,
    ),
    "disks": list_of(
        object_of(
            _consistent(GcpDisk, _disk_holds),
            {
                **_RESOURCE,
                "zones": unique(list_of(_location, 2)),
                "type": _code,
                "size_gib": integer(1, MAX_GIB),
                "iops": _rate,
                "throughput_mibps": _rate,
                "in_storage_pool": boolean,
                "state": _code,
                "attached_to": unique(list_of(_id(3), MAX_ATTACHMENTS)),
                "created_at": _time_or_null,
            },
        ),
        MAX_DISKS,
    ),
    "sql_instances": list_of(
        object_of(
            _consistent(SqlInstance, _sql_holds),
            {
                **_RESOURCE,
                "engine": one_of("postgresql", "mysql", "sqlserver"),
                "version": _capital_code,
                "edition": optional(_code),
                "role": one_of("primary", "read_replica", "read_pool", "green"),
                "primary_id": optional(_id(3)),
                "state": one_of("running", "stopped", "other"),
                "tier": _short,  # Google writes some with a capital: db-perf-optimized-N-8
                "vcpus": _vcpus,
                "memory_gib": _memory,
                "shared_core": boolean,
                "storage_type": optional(_code),
                "storage_gib": optional(integer(0, MAX_GIB)),
                "storage_used_bytes": _bytes_or_null,
                "iops": _rate,
                "throughput_mibps": _rate,
                "standby": boolean,
                "nodes": _nodes,
                "created_at": _time_or_null,
            },
        ),
        MAX_SQL_INSTANCES,
    ),
    "alloydb_clusters": list_of(
        object_of(
            _consistent(AlloyDbCluster, _in_its_region),
            {
                **_RESOURCE,
                "version": optional(_capital_code),
                "role": one_of("primary", "secondary"),
                "state": one_of("running", "stopped", "other"),
                "trial": boolean,
                "storage_used_bytes": _bytes_or_null,
                "created_at": _time_or_null,
            },
        ),
        MAX_ALLOYDB_CLUSTERS,
    ),
    "alloydb_instances": list_of(
        object_of(
            _consistent(AlloyDbInstance, _alloydb_instance_holds),
            {
                **_RESOURCE,
                "id": _id(4),
                "role": one_of("primary", "read_pool", "secondary"),
                "state": one_of("running", "stopped", "other"),
                "machine_type": optional(_code),
                "vcpus": _vcpus,
                "memory_gib": _memory,
                "standby": boolean,
                "nodes": _nodes,
                "created_at": _time_or_null,
            },
        ),
        MAX_ALLOYDB_INSTANCES,
    ),
    "spanner_instances": list_of(
        object_of(
            _consistent(SpannerInstance, _spanner_holds),
            {
                **_NAMED,
                "config": _short,
                "region": optional(_location),
                "edition": optional(_code),
                "processing_units": optional(integer(0, MAX_PROCESSING_UNITS)),
                "autoscaling": boolean,
                "free": boolean,
                "state": _code,
                "storage_used_bytes": _bytes_or_null,
                "created_at": _time_or_null,
            },
        ),
        MAX_SPANNER_INSTANCES,
    ),
    "buckets": list_of(
        object_of(
            _build_bucket,
            {
                **_NAMED,
                "location": _location,
                "location_type": _code,
                "default_class": _capital_code,
                "autoclass": boolean,
                "sizes": optional(
                    list_of(
                        object_of(
                            BucketSize,
                            {
                                "storage_class": _capital_code,
                                "kind": one_of(
                                    "live", "noncurrent", "soft_deleted", "multipart", "other"
                                ),
                                "size_bytes": integer(0, MAX_BYTES_STORED),
                            },
                        ),
                        MAX_BUCKET_SIZES,
                    )
                ),
                "created_at": _time_or_null,
            },
        ),
        MAX_BUCKETS,
    ),
    "commitments": list_of(
        object_of(
            _consistent(Commitment, _commitment_holds),
            {
                **_RESOURCE,
                "state": one_of("active", "not_yet_active", "creating"),
                "category": one_of("machine", "licence", "unknown"),
                "type": _capital_code,
                "months": optional(integer(1, 120)),
                "vcpus": integer(0, MAX_COMMITTED),
                "memory_gib": number(MAX_COMMITTED),
                "gpus": integer(0, MAX_COMMITTED),
                "local_ssd_gib": integer(0, MAX_COMMITTED),
                "licences": integer(0, MAX_COMMITTED),
                "auto_renew": boolean,
                "starts_at": _time_or_null,
                "ends_at": _time_or_null,
            },
        ),
        MAX_COMMITMENTS,
    ),
    "node_groups": list_of(
        object_of(
            _consistent(NodeGroup, _zone_fits),
            {
                **_RESOURCE,
                "zone": _location,
                "state": _code,
                "node_type": optional(_code),
                "nodes": integer(0, MAX_NODES),
                "created_at": _time_or_null,
            },
        ),
        MAX_NODE_GROUPS,
    ),
}

_read_line = object_of(
    _build_line,
    {
        "project": optional(_project_key),
        "list": optional(one_of(*_LISTS)),
        "id": optional(_any_id),
        "price_item": optional(_price_item_id),
        "region": optional(_location),
        "kind": one_of(*KINDS),
        **_MONEY,
        "credits": list_of(object_of(Credit, {"type": _capital_code, **_MONEY}), MAX_CREDITS),
    },
)

_read_billing_account = object_of(
    _build_billing_account,
    {
        "key": _billing_key,
        "status": one_of(*WITH_LINES, *WITHOUT_LINES),
        "month": optional(year_month),
        "currency": optional(pattern(re.compile(r"[A-Z]{3}"))),
        "first_usage": _time_or_null,
        "last_usage": _time_or_null,
        "other_projects": optional(boolean),
        "total": optional(decimal),
        "total_usd": optional(decimal),
        "lines": list_of(_read_line, MAX_LINES),
        "counted": list_of(
            object_of(
                Counted,
                {
                    "project": optional(_project_key),
                    "service": _long,
                    "count": integer(1, MAX_COUNT),
                },
            ),
            MAX_COUNTED,
        ),
        "notes": unique(list_of(one_of(*NOTES), len(NOTES))),
    },
)

_read_price_item = object_of(
    PriceItem,
    {"id": _price_item_id, "service_id": _price_item_id, "service": _long, "name": _long},
)


def _check_costs(inventory: GcpInventory, projects: set[str], known: set[tuple[str, str]]) -> None:
    items = {item.id for item in inventory.price_items}
    for index, account in enumerate(inventory.billing_accounts):
        where = f".billing_accounts[{index}]"
        if account.month is not None:
            # Python has no year 0.
            if account.month < "0001" or not is_last_full_month(
                account.month, inventory.collected_at
            ):
                raise BadValueError("inconsistent", f"{where}.month")
            start, end = _bounds(account.month)
            first, last = account.first_usage, account.last_usage
            if (
                first is not None
                and last is not None
                and not start <= first <= last < end + timedelta(days=1)
            ):
                raise BadValueError("inconsistent", f"{where}.first_usage")
        for position, line in enumerate(account.lines):
            place = f"{where}.lines[{position}]"
            if line.project is not None and line.project not in projects:
                raise BadValueError("unknown_project", f"{place}.project")
            if line.price_item is not None and line.price_item not in items:
                raise BadValueError("unknown_price_item", f"{place}.price_item")
            if line.list is not None and line.id is not None and (line.list, line.id) not in known:
                raise BadValueError("unknown_resource", f"{place}.id")
        for position, entry in enumerate(account.counted):
            if entry.project is not None and entry.project not in projects:
                raise BadValueError("unknown_project", f"{where}.counted[{position}].project")


def _build_inventory(**fields: Any) -> GcpInventory:
    del fields["format"], fields["version"]  # checked before the fields were read
    inventory = GcpInventory(**fields)
    projects = {project.key for project in inventory.projects}
    if not projects:
        raise BadValueError("invalid_value", ".projects")
    require_unique("projects", ((project.key,) for project in inventory.projects))
    require_unique("billing_accounts", ((a.key,) for a in inventory.billing_accounts))
    require_unique("price_items", ((item.id,) for item in inventory.price_items))
    accounts = {account.key for account in inventory.billing_accounts}
    for index, project in enumerate(inventory.projects):
        if project.billing_account is not None and project.billing_account not in accounts:
            place = f".projects[{index}].billing_account"
            raise BadValueError("unknown_billing_account", place)
    known = set()
    for where in _LISTS:
        for index, item in enumerate(fields[where]):
            if _project_of(item.id) not in projects:
                raise BadValueError("unknown_project", f".{where}[{index}].id")
            known.add((where, item.id))
        require_unique(where, ((item.id,) for item in fields[where]))
    for index, disk in enumerate(inventory.disks):
        for position, server in enumerate(disk.attached_to):
            if _project_of(server) not in projects:
                raise BadValueError("unknown_project", f".disks[{index}].attached_to[{position}]")
    for index, instance in enumerate(inventory.alloydb_instances):
        if ("alloydb_clusters", instance.cluster_id) not in known:
            raise BadValueError("unknown_resource", f".alloydb_instances[{index}].id")
    _check_costs(inventory, projects, known)
    return inventory


_READERS = {
    1: object_of(
        _build_inventory,
        {
            "format": anything,
            "version": anything,
            "collector_version": collector_version,
            "label": _short,
            "collected_at": utc_time,
            "projects": list_of(_read_project, MAX_PROJECTS),
            "billing_accounts": list_of(_read_billing_account, MAX_BILLING_ACCOUNTS),
            "price_items": list_of(_read_price_item, MAX_PRICE_ITEMS),
            **_LISTS,
        },
    )
}


def parse_gcp_inventory(data: bytes) -> GcpInventory | GcpInventoryError:
    """Read one inventory file. Never raises on bad input."""
    try:
        limits = Limits(MAX_BYTES, MAX_DEPTH, MAX_CONTAINERS, MAX_COMMAS)
        return read_document(data, FORMAT, _READERS, limits)
    except BadValueError as bad:
        return GcpInventoryError(bad.code, _MESSAGES[bad.code], bad.where.removeprefix("."))


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GcpSummary:
    projects: int
    # List to number of entries, such as "servers".
    resources: Mapping[str, int]
    # The same for every billing account with a cost. None when there is no such account.
    month: str | None
    # Currency to total. Different currencies are never added together.
    cost_by_currency: Mapping[str, Decimal]
    # Currency to kind to total, highest first. After all credits, like the two others.
    cost_by_kind: Mapping[str, Mapping[str, Decimal]]
    # Currency to service to total, highest first. "" for lines without a price item.
    cost_by_service: Mapping[str, Mapping[str, Decimal]]
    # Currency to the credits that end, normally negative. They are part of the totals above.
    one_time_credits: Mapping[str, Decimal]
    # Project key to the parts that could not be read, or only in part.
    unread: Mapping[str, tuple[str, ...]]
    # Billing account key to its status, for those without lines.
    without_cost: Mapping[str, str]
    # Billing account key to its warnings.
    warnings: Mapping[str, tuple[str, ...]]


def summarise(inventory: GcpInventory) -> GcpSummary:
    service_of = {item.id: item.service for item in inventory.price_items}
    lines: dict[str, list[CostLine]] = defaultdict(list)
    for account in inventory.billing_accounts:
        if account.currency is not None:
            lines[account.currency] += account.lines
    early = inventory.collected_at.day <= LAST_DAY_OF_CHANGES
    warnings = {
        a.key: a.warnings + ((WARNING_MONTH_NOT_FINAL,) if early and a.month else ())
        for a in inventory.billing_accounts
    }
    return GcpSummary(
        projects=len(inventory.projects),
        resources={name: len(getattr(inventory, name)) for name in _LISTS},
        month=next((a.month for a in inventory.billing_accounts if a.month), None),
        cost_by_currency={
            currency: sum((line.net for line in found), Decimal(0))
            for currency, found in lines.items()
        },
        cost_by_kind={
            currency: totals((line.kind, line.net) for line in found)
            for currency, found in lines.items()
        },
        cost_by_service={
            currency: totals(
                (service_of.get(line.price_item or "", ""), line.net) for line in found
            )
            for currency, found in lines.items()
        },
        one_time_credits={
            currency: sum((line.one_time for line in found), Decimal(0))
            for currency, found in lines.items()
        },
        unread={p.key: p.unread for p in inventory.projects if p.unread},
        without_cost={a.key: a.status for a in inventory.billing_accounts if not a.lines},
        warnings={key: found for key, found in warnings.items() if found},
    )
