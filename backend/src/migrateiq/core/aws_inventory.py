"""Strict reader for the AWS inventory file. docs/aws-inventory-format.md is the contract.

The uploaded file is untrusted (CLAUDE.md rules 5 and 6). `parse_aws_inventory` never raises on
bad input: it returns an `AwsInventory`, or an `AwsInventoryError` that names the place in the
format and never the content. One bad value refuses the whole file, because a list with a part
missing would give a wrong total.

A byte order mark is refused: the collector never writes one.

Text may start with = + - or @, unlike in core/inventory.py: such `Name` tags are common in AWS
and a refusal would cost the customer the whole file. Any CSV or XLSX export must escape them.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Any

from migrateiq.core.inventory_checks import (
    MESSAGES,
    BadValueError,
    Check,
    Limits,
    Usage,
    anything,
    boolean,
    clean,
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

FORMAT = "migrateiq-aws-inventory"

MAX_BYTES = 10 * 1024 * 1024
# Checked before json.loads builds anything. The deepest valid value is
# buckets > bucket > storage > entry. A file near MAX_BYTES with real AWS names stays below both
# counts. One that follows the format can still exceed them with unrealistically short texts, such
# as storage classes of one character, and is refused.
MAX_DEPTH = 5
MAX_CONTAINERS = 300_000
MAX_COMMAS = 600_000

MAX_REGIONS = 60
MAX_SERVERS = 5_000
MAX_DISKS = 20_000
MAX_DATABASES = 2_000
MAX_BUCKETS = 10_000
MAX_COMMITMENTS = 2_000
MAX_NETWORK = 5_000  # load balancers, NAT gateways, addresses and file systems, each
MAX_UNUSED_SNAPSHOTS = 200  # named in a Region
MAX_LINES = 20_000
MAX_ADJUSTMENTS = 50
MAX_SERVERS_BY_PAYMENT = 5_000
# Limits the contract leaves open.
MAX_ATTACHMENTS = 16  # EBS Multi-Attach allows 16 servers
MAX_STORAGE_CLASSES = 50
SHORT_TEXT = 64
LONG_TEXT = 256
MAX_GIB = 1_000_000
MAX_RATE = 10_000_000  # IOPS, MiB/s and commitment counts
MAX_COUNT = 10**18  # bytes and objects in a bucket

# Allowed difference between `servers_by_payment` and the lines, per Region and usage type.
ROUNDING = Decimal("0.01")

WARNING_PAYMENTS_EXCEED_LINES = "servers_by_payment_exceeds_lines"

PARTS = frozenset({"servers", "disks", "cpu", "memory", "databases", "buckets", "commitments"})
# From version 3 on.
MORE_PARTS = frozenset(
    {"load_balancers", "nat_gateways", "addresses", "snapshots", "file_systems", "traffic"}
)

_MESSAGES = {
    **MESSAGES,
    "not_an_inventory": "The file is not a MigrateIQ AWS inventory.",
    "unknown_region": "An entry is in a Region that the file does not list.",
}


@dataclass(frozen=True, slots=True)
class AwsInventoryError:
    code: str
    message: str
    # Place in the format, such as "servers[12].state". Never content from the file.
    where: str = ""


@dataclass(frozen=True, slots=True)
class RegionStatus:
    region: str
    unread: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AwsServer:
    id: str
    name: str | None
    region: str
    state: str
    type: str
    platform: str
    operation: str
    tenancy: str
    lifecycle: str
    launched_at: datetime
    cpu: Usage | None
    memory: Usage | None


@dataclass(frozen=True, slots=True)
class Disk:
    id: str
    region: str
    type: str
    size_gib: int
    iops: int | None
    throughput_mibps: int | None
    state: str
    attached_to: tuple[str, ...]
    created_at: datetime | None = None  # None also for every file of version 1


@dataclass(frozen=True, slots=True)
class Database:
    id: str
    kind: str
    cluster_id: str | None
    region: str
    engine: str
    engine_version: str
    status: str
    class_name: str | None
    multi_az: bool
    licence: str | None
    storage_type: str | None
    storage_gib: float | None
    iops: int | None
    throughput_mibps: int | None
    cpu: Usage | None
    created_at: datetime | None = None  # None also for every file of version 1


@dataclass(frozen=True, slots=True)
class BucketStorage:
    class_name: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class Bucket:
    name: str
    region: str | None
    storage: tuple[BucketStorage, ...]
    objects: int | None


@dataclass(frozen=True, slots=True)
class Commitment:
    kind: str
    region: str | None
    description: str
    product: str | None
    count: int | None
    hourly_commitment: Decimal | None
    payment: str
    ends_at: datetime | None


@dataclass(frozen=True, slots=True)
class Traffic:
    """The last 14 days. A load balancer without traffic has no hours with data at all."""

    hours: int
    bytes: int


@dataclass(frozen=True, slots=True)
class LoadBalancer:
    name: str
    type: str
    region: str
    internet_facing: bool
    state: str
    created_at: datetime
    traffic: Traffic | None


@dataclass(frozen=True, slots=True)
class NatGateway:
    id: str
    region: str
    public: bool
    regional: bool
    state: str
    created_at: datetime
    traffic: Traffic | None


@dataclass(frozen=True, slots=True)
class Address:
    id: str
    region: str
    attached: bool
    server: str | None


@dataclass(frozen=True, slots=True)
class UnusedSnapshot:
    id: str
    disk_gib: int
    full_bytes: int | None  # more than it costs: it can share data with other snapshots
    archived: bool
    started_at: datetime


@dataclass(frozen=True, slots=True)
class Snapshots:
    """Those of one Region. Unused: older than 90 days, and the disk is gone."""

    region: str
    count: int
    unused_count: int
    unused_disk_gib: int
    unused: tuple[UnusedSnapshot, ...]  # the oldest ones


@dataclass(frozen=True, slots=True)
class FileSystem:
    id: str
    name: str | None
    region: str
    one_zone: bool
    standard_bytes: int
    infrequent_bytes: int
    archive_bytes: int
    throughput_mode: str
    provisioned_mibps: float | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CostLine:
    region: str
    service: str
    usage_type: str
    amortized: Decimal
    net_amortized: Decimal | None
    usage: Decimal


@dataclass(frozen=True, slots=True)
class Adjustment:
    type: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class ServerPayment:
    region: str
    usage_type: str
    operation: str
    purchase: str
    amortized: Decimal
    usage: Decimal


@dataclass(frozen=True, slots=True)
class Cost:
    status: str
    month: str | None
    currency: str | None
    lines: tuple[CostLine, ...]
    adjustments: tuple[Adjustment, ...]
    servers_by_payment: tuple[ServerPayment, ...]

    @property
    def warnings(self) -> tuple[str, ...]:
        """Not a refusal: AWS can restate a month between the collector's two cost requests."""
        left: dict[tuple[str, str], list[Decimal]] = defaultdict(lambda: [ROUNDING, ROUNDING])
        for line in self.lines:
            both = left[line.region, line.usage_type]
            both[0] += line.amortized
            both[1] += line.usage
        for part in self.servers_by_payment:
            both = left[part.region, part.usage_type]
            both[0] -= part.amortized
            both[1] -= part.usage
        # Only places with a payment: a line on its own may be negative.
        places = {(part.region, part.usage_type) for part in self.servers_by_payment}
        exceeds = any(min(left[place]) < 0 for place in places)
        return (WARNING_PAYMENTS_EXCEED_LINES,) if exceeds else ()


@dataclass(frozen=True, slots=True)
class AwsInventory:
    collector_version: str
    label: str
    collected_at: datetime
    regions: tuple[RegionStatus, ...]
    servers: tuple[AwsServer, ...]
    disks: tuple[Disk, ...]
    databases: tuple[Database, ...]
    buckets: tuple[Bucket, ...]
    commitments: tuple[Commitment, ...]
    cost: Cost
    # Empty for a file before version 3, which does not say whether there are any.
    load_balancers: tuple[LoadBalancer, ...] = ()
    nat_gateways: tuple[NatGateway, ...] = ()
    addresses: tuple[Address, ...] = ()
    snapshots: tuple[Snapshots, ...] = ()
    file_systems: tuple[FileSystem, ...] = ()
    version: int = 2

    @property
    def has_network(self) -> bool:
        """Whether the file lists the services from load balancers to file systems."""
        return self.version >= 3


# ---------------------------------------------------------------------------
# The format
# ---------------------------------------------------------------------------

# Letters or digits on either side mean a resource ID or a hash, not an account ID.
_ACCOUNT_ID = re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])")
_ACCOUNT = "ACCOUNT"

_REGION = re.compile(r"[a-z]{2,8}(?:-[a-z]{2,16}){1,3}-[0-9]{1,2}")
_SERVER_ID = re.compile(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_DISK_ID = re.compile(r"vol-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_NAT_ID = re.compile(r"nat-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_ADDRESS_ID = re.compile(r"eipalloc-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_SNAPSHOT_ID = re.compile(r"snap-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_FILE_SYSTEM_ID = re.compile(r"fs-(?:[0-9a-f]{8}|[0-9a-f]{17})")

_redact = partial(_ACCOUNT_ID.sub, _ACCOUNT)


def _name_tag(value: Any) -> str | None:
    """AWS allows an empty `Name` tag. It means the same as no tag."""
    return clean(value, LONG_TEXT, _redact) or None


def _positive_decimal(value: Any) -> Decimal:
    found = decimal(value)
    if found < 0:
        raise BadValueError("out_of_range")
    return found


_short = text(SHORT_TEXT, _redact)
_long = text(LONG_TEXT, _redact)
_region = pattern(_REGION)
_rate = optional(integer(0, MAX_RATE))


def _build_database(**fields: Any) -> Database:
    database = Database(**fields)
    if database.kind == "cluster":
        wrong = database.cluster_id is not None or database.cpu is not None
    else:
        wrong = database.class_name is None
    if wrong:
        raise BadValueError("inconsistent")
    return database


def _build_commitment(**fields: Any) -> Commitment:
    commitment = Commitment(**fields)
    if (commitment.kind == "savings_plan") != (commitment.hourly_commitment is not None):
        raise BadValueError("inconsistent")
    return commitment


def _build_cost(**fields: Any) -> Cost:
    cost = Cost(**fields)
    if cost.status == "available":
        wrong = cost.month is None or cost.currency is None
    else:
        wrong = any(value for name, value in fields.items() if name != "status")
    if wrong:
        raise BadValueError("inconsistent")
    return cost


def _read_region(parts: frozenset[str]) -> Check:
    return object_of(
        RegionStatus,
        {"region": _region, "unread": unique(list_of(one_of(*parts), len(parts)))},
    )


_read_server = object_of(
    AwsServer,
    {
        "id": pattern(_SERVER_ID),
        "name": optional(_name_tag),
        "region": _region,
        "state": one_of("pending", "running", "stopping", "stopped", "shutting-down"),
        "type": _short,
        "platform": _long,
        "operation": _long,
        "tenancy": one_of("default", "dedicated", "host"),
        "lifecycle": one_of("on-demand", "spot", "other"),
        "launched_at": utc_time,
        "cpu": usage,
        "memory": usage,
    },
)

_DISK: Mapping[str, Check] = {
    "id": pattern(_DISK_ID),
    "region": _region,
    "type": one_of("gp2", "gp3", "io1", "io2", "st1", "sc1", "standard"),
    "size_gib": integer(1, MAX_GIB),
    "iops": _rate,
    "throughput_mibps": _rate,
    "state": one_of("creating", "available", "in-use", "deleting", "deleted", "error"),
    "attached_to": unique(list_of(pattern(_SERVER_ID), MAX_ATTACHMENTS)),
}

_DATABASE: Mapping[str, Check] = {
    "id": _long,
    "kind": one_of("instance", "cluster"),
    "cluster_id": optional(_long),
    "region": _region,
    "engine": _short,
    "engine_version": _short,
    "status": _short,
    "class": optional(_short),
    "multi_az": boolean,
    "licence": optional(_short),
    "storage_type": optional(_short),
    "storage_gib": optional(number(MAX_GIB)),
    "iops": _rate,
    "throughput_mibps": _rate,
    "cpu": usage,
}

_read_bucket = object_of(
    Bucket,
    {
        "name": _long,
        "region": optional(_region),
        "storage": list_of(
            object_of(BucketStorage, {"class": _short, "size_bytes": integer(0, MAX_COUNT)}),
            MAX_STORAGE_CLASSES,
        ),
        "objects": optional(integer(0, MAX_COUNT)),
    },
)

_read_commitment = object_of(
    _build_commitment,
    {
        "kind": one_of("savings_plan", "reserved_server", "reserved_database"),
        "region": optional(_region),
        "description": _long,
        "product": optional(_long),
        "count": optional(integer(1, MAX_RATE)),
        "hourly_commitment": optional(_positive_decimal),
        "payment": _short,
        "ends_at": optional(utc_time),
    },
)

_bytes = integer(0, MAX_COUNT)
_traffic = optional(object_of(Traffic, {"hours": integer(0, 336), "bytes": _bytes}))


def _build_address(**fields: Any) -> Address:
    address = Address(**fields)
    if address.server is not None and not address.attached:
        raise BadValueError("inconsistent")
    return address


def _build_snapshots(**fields: Any) -> Snapshots:
    found = Snapshots(**fields)
    named = len(found.unused)
    if (
        named != min(found.unused_count, MAX_UNUSED_SNAPSHOTS)
        or found.unused_count > found.count
        or sum(one.disk_gib for one in found.unused) > found.unused_disk_gib
        or len({one.id for one in found.unused}) != named
    ):
        raise BadValueError("inconsistent")
    return found


_NETWORK: Mapping[str, Check] = {
    "load_balancers": list_of(
        object_of(
            LoadBalancer,
            {
                "name": _short,
                "type": one_of("application", "network", "gateway", "classic"),
                "region": _region,
                "internet_facing": boolean,
                "state": _short,
                "created_at": utc_time,
                "traffic": _traffic,
            },
        ),
        MAX_NETWORK,
    ),
    "nat_gateways": list_of(
        object_of(
            NatGateway,
            {
                "id": pattern(_NAT_ID),
                "region": _region,
                "public": boolean,
                "regional": boolean,
                "state": one_of("pending", "available", "deleting"),
                "created_at": utc_time,
                "traffic": _traffic,
            },
        ),
        MAX_NETWORK,
    ),
    "addresses": list_of(
        object_of(
            _build_address,
            {
                "id": pattern(_ADDRESS_ID),
                "region": _region,
                "attached": boolean,
                "server": optional(pattern(_SERVER_ID)),
            },
        ),
        MAX_NETWORK,
    ),
    "snapshots": list_of(
        object_of(
            _build_snapshots,
            {
                "region": _region,
                "count": integer(0, MAX_RATE),
                "unused_count": integer(0, MAX_RATE),
                "unused_disk_gib": integer(0, MAX_COUNT),
                "unused": list_of(
                    object_of(
                        UnusedSnapshot,
                        {
                            "id": pattern(_SNAPSHOT_ID),
                            "disk_gib": integer(1, MAX_GIB),
                            "full_bytes": optional(_bytes),
                            "archived": boolean,
                            "started_at": utc_time,
                        },
                    ),
                    MAX_UNUSED_SNAPSHOTS,
                ),
            },
        ),
        MAX_REGIONS,
    ),
    "file_systems": list_of(
        object_of(
            FileSystem,
            {
                "id": pattern(_FILE_SYSTEM_ID),
                "name": optional(_name_tag),
                "region": _region,
                "one_zone": boolean,
                "standard_bytes": _bytes,
                "infrequent_bytes": _bytes,
                "archive_bytes": _bytes,
                "throughput_mode": one_of("bursting", "provisioned", "elastic"),
                "provisioned_mibps": optional(number(MAX_RATE)),
                "created_at": utc_time,
            },
        ),
        MAX_NETWORK,
    ),
}

_read_cost = object_of(
    _build_cost,
    {
        "status": one_of("available", "not_enabled", "denied", "no_data", "error"),
        "month": optional(year_month),
        "currency": optional(one_of("USD")),
        "lines": list_of(
            object_of(
                CostLine,
                {
                    "region": _short,
                    "service": _long,
                    "usage_type": _long,
                    "amortized": decimal,
                    "net_amortized": optional(decimal),
                    "usage": decimal,
                },
            ),
            MAX_LINES,
        ),
        "adjustments": list_of(
            object_of(Adjustment, {"type": _short, "amount": decimal}), MAX_ADJUSTMENTS
        ),
        "servers_by_payment": list_of(
            object_of(
                ServerPayment,
                {
                    "region": _short,
                    "usage_type": _long,
                    "operation": _long,
                    "purchase": _long,
                    "amortized": decimal,
                    "usage": decimal,
                },
            ),
            MAX_SERVERS_BY_PAYMENT,
        ),
    },
)


def _was_redacted(key: tuple[str | None, ...]) -> bool:
    """Two database names can become equal once their account IDs are replaced. RDS stores them in
    lower case, so upper case ACCOUNT marks such a name."""
    return _ACCOUNT in (key[-1] or "")


_require_unique = partial(require_unique, may_repeat=_was_redacted)


def _build_inventory(**fields: Any) -> AwsInventory:
    del fields["format"]  # checked before the fields were read, as was the version
    inventory = AwsInventory(**fields)
    known = {status.region for status in inventory.regions}
    if not known:
        raise BadValueError("invalid_value", ".regions")
    for where in ("servers", "disks", "databases", "commitments", *_NETWORK):
        for index, item in enumerate(fields.get(where, ())):
            # Only a commitment can have no Region here.
            if item.region is not None and item.region not in known:
                raise BadValueError("unknown_region", f".{where}[{index}].region")
    _require_unique("regions", ((r.region,) for r in inventory.regions))
    _require_unique("servers", ((s.region, s.id) for s in inventory.servers))
    _require_unique("disks", ((d.region, d.id) for d in inventory.disks))
    # RDS lets an instance and a cluster share an identifier.
    _require_unique("databases", ((d.region, d.kind, d.id) for d in inventory.databases))
    # A classic load balancer can have the name of another.
    _require_unique(
        "load_balancers", ((b.region, b.type, b.name) for b in inventory.load_balancers)
    )
    _require_unique("nat_gateways", ((n.region, n.id) for n in inventory.nat_gateways))
    _require_unique("addresses", ((a.region, a.id) for a in inventory.addresses))
    _require_unique("snapshots", ((s.region,) for s in inventory.snapshots))
    _require_unique("file_systems", ((f.region, f.id) for f in inventory.file_systems))
    # Bucket names may repeat: the contract says so, because of the replaced account IDs.
    for index, commitment in enumerate(inventory.commitments):
        if commitment.ends_at is not None and commitment.ends_at <= inventory.collected_at:
            raise BadValueError("inconsistent", f".commitments[{index}].ends_at")
    month = inventory.cost.month
    if month is not None and not is_last_full_month(month, inventory.collected_at):
        raise BadValueError("inconsistent", ".cost.month")
    return inventory


def _reader(added: Mapping[str, Check], network: Mapping[str, Check]) -> Check:
    """`added` are the fields of a disk and a database that version 1 does not have, `network` the
    lists that came with version 3."""
    parts = PARTS | MORE_PARTS if network else PARTS
    return object_of(
        _build_inventory,
        {
            "format": anything,
            "version": anything,
            "collector_version": collector_version,
            "label": _short,
            "collected_at": utc_time,
            "regions": list_of(_read_region(parts), MAX_REGIONS),
            "servers": list_of(_read_server, MAX_SERVERS),
            "disks": list_of(object_of(Disk, {**_DISK, **added}), MAX_DISKS),
            "databases": list_of(object_of(_build_database, {**_DATABASE, **added}), MAX_DATABASES),
            "buckets": list_of(_read_bucket, MAX_BUCKETS),
            "commitments": list_of(_read_commitment, MAX_COMMITMENTS),
            "cost": _read_cost,
            **network,
        },
    )


_DATES = {"created_at": optional(utc_time)}
_READERS = {1: _reader({}, {}), 2: _reader(_DATES, {}), 3: _reader(_DATES, _NETWORK)}


def parse_aws_inventory(data: bytes) -> AwsInventory | AwsInventoryError:
    """Read one inventory file. Never raises on bad input."""
    try:
        limits = Limits(MAX_BYTES, MAX_DEPTH, MAX_CONTAINERS, MAX_COMMAS)
        return read_document(data, FORMAT, _READERS, limits)
    except BadValueError as bad:
        return AwsInventoryError(bad.code, _MESSAGES[bad.code], bad.where.removeprefix("."))


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def resource_regions(inventory: AwsInventory) -> set[str]:
    """The Regions with resources."""
    found = {
        one.region
        for resources in (
            inventory.servers,
            inventory.disks,
            inventory.databases,
            inventory.buckets,
            inventory.load_balancers,
            inventory.nat_gateways,
            inventory.addresses,
            inventory.file_systems,
        )
        for one in resources
        if one.region is not None
    }
    return found | {one.region for one in inventory.snapshots if one.count}


@dataclass(frozen=True, slots=True)
class AwsSummary:
    servers: int
    disks: int
    databases: int
    buckets: int
    commitments: int
    # None for a file before version 3.
    network: Mapping[str, int] | None
    month: str | None
    currency: str | None
    # Before credits, refunds and taxes. None when the file has no cost lines.
    monthly_cost: Decimal | None
    # None unless every line has a net amount: a sum of some of them would be too low.
    net_monthly_cost: Decimal | None
    # As AWS signs it, normally negative. None when the file lists no credit.
    credits: Decimal | None
    # Every adjustment by type, credits included. Discounts here are already inside
    # `net_monthly_cost`: never subtract them from it.
    adjustments: Mapping[str, Decimal]
    # Amortized, highest first. Empty when the file has no cost lines.
    cost_by_service: Mapping[str, Decimal]
    cost_by_region: Mapping[str, Decimal]
    # Region to the parts that could not be read there. Regions read in full are left out.
    unread: Mapping[str, tuple[str, ...]]
    warnings: tuple[str, ...]

    @property
    def incomplete(self) -> bool:
        return bool(self.unread)

    @property
    def without_real_cost(self) -> bool:
        return self.monthly_cost is None


def summarise(inventory: AwsInventory) -> AwsSummary:
    cost = inventory.cost
    net = [line.net_amortized for line in cost.lines if line.net_amortized is not None]
    adjustments = totals((a.type, a.amount) for a in cost.adjustments)
    return AwsSummary(
        servers=len(inventory.servers),
        disks=len(inventory.disks),
        databases=len(inventory.databases),
        buckets=len(inventory.buckets),
        commitments=len(inventory.commitments),
        network={
            "load_balancers": len(inventory.load_balancers),
            "nat_gateways": len(inventory.nat_gateways),
            "addresses": len(inventory.addresses),
            "snapshots": sum(one.count for one in inventory.snapshots),
            "file_systems": len(inventory.file_systems),
        }
        if inventory.has_network
        else None,
        month=cost.month,
        currency=cost.currency,
        monthly_cost=sum((c.amortized for c in cost.lines), Decimal(0)) if cost.lines else None,
        net_monthly_cost=sum(net, Decimal(0)) if net and len(net) == len(cost.lines) else None,
        credits=adjustments.get("Credit"),
        adjustments=adjustments,
        cost_by_service=totals((c.service, c.amortized) for c in cost.lines),
        cost_by_region=totals((c.region, c.amortized) for c in cost.lines),
        unread={r.region: r.unread for r in inventory.regions if r.unread},
        warnings=cost.warnings,
    )
