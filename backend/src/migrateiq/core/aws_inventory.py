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

import json
import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, NoReturn

FORMAT = "migrateiq-aws-inventory"

MAX_BYTES = 10 * 1024 * 1024
# Checked before json.loads builds anything. The deepest valid value is
# buckets > bucket > storage > entry. A file near MAX_BYTES with real AWS names stays below both
# counts. One that follows the format can still exceed them with unrealistically short texts, such
# as storage classes of one character, and is refused.
MAX_DEPTH = 5
MAX_CONTAINERS = 300_000
MAX_COMMAS = 600_000
MAX_NUMBER_LENGTH = 32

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
# CloudWatch averages can differ from the maximum in the last digits.
PERCENT_ROUNDING = 0.01

WARNING_PAYMENTS_EXCEED_LINES = "servers_by_payment_exceeds_lines"

PARTS = frozenset({"servers", "disks", "cpu", "memory", "databases", "buckets", "commitments"})
# From version 3 on.
MORE_PARTS = frozenset(
    {"load_balancers", "nat_gateways", "addresses", "snapshots", "file_systems", "traffic"}
)

_MESSAGES = {
    "invalid_input": "The upload was not provided as bytes.",
    "empty_file": "The file is empty.",
    "file_too_large": "The file is larger than the maximum allowed size.",
    "invalid_encoding": "The file is not valid UTF-8 text.",
    "too_complex": "The file has too many values or is nested too deeply.",
    "malformed_json": "The file could not be read as JSON.",
    "not_an_inventory": "The file is not a MigrateIQ AWS inventory.",
    "unsupported_version": "This version of the inventory file is not supported.",
    "duplicate_field": "A field appears more than once.",
    "unknown_field": "The file has a field that is not part of the format.",
    "missing_field": "A required field is missing.",
    "wrong_type": "A value has the wrong type.",
    "invalid_number": "A value is not a valid number.",
    "out_of_range": "A number is outside the allowed range.",
    "invalid_value": "A value is not one of the allowed values.",
    "text_too_long": "A text is longer than the maximum allowed.",
    "control_characters": "A text contains control or invisible characters.",
    "too_many_items": "A list has more entries than the maximum allowed.",
    "duplicate_item": "An entry appears more than once in a list.",
    "unknown_region": "An entry is in a Region that the file does not list.",
    "inconsistent": "Values in the file contradict each other.",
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
class Usage:
    hours: int
    average: float
    p95: float
    maximum: float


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
# Checks. Each takes a decoded JSON value and returns the clean value or raises _BadValueError.
# ---------------------------------------------------------------------------

type _Check = Callable[[Any], Any]


class _BadValueError(Exception):
    """Internal: carries a code and the place, never the value."""

    def __init__(self, code: str, where: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.where = where


# Unlike core/inventory.py, private-use (Co) and unassigned (Cn) characters are accepted: an icon,
# or an emoji newer than Python's Unicode tables, must not cost the customer the whole file.
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
# Letters or digits on either side mean a resource ID or a hash, not an account ID.
_ACCOUNT_ID = re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])")
_ACCOUNT = "ACCOUNT"

_DECIMAL = re.compile(r"-?[0-9]{1,12}(?:\.[0-9]{1,10})?")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_COLLECTOR_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
_REGION = re.compile(r"[a-z]{2,8}(?:-[a-z]{2,16}){1,3}-[0-9]{1,2}")
_SERVER_ID = re.compile(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_DISK_ID = re.compile(r"vol-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_NAT_ID = re.compile(r"nat-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_ADDRESS_ID = re.compile(r"eipalloc-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_SNAPSHOT_ID = re.compile(r"snap-(?:[0-9a-f]{8}|[0-9a-f]{17})")
_FILE_SYSTEM_ID = re.compile(r"fs-(?:[0-9a-f]{8}|[0-9a-f]{17})")


def _string(value: Any) -> str:
    if type(value) is not str:
        raise _BadValueError("wrong_type")
    return value


def _clean(value: Any, limit: int) -> str:
    """NFC-normalised and trimmed, without account IDs."""
    text = _string(value)
    if len(text) > limit:
        raise _BadValueError("text_too_long")
    if not (text.isascii() and text.isprintable()):
        if any(unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in text):
            raise _BadValueError("control_characters")
        text = unicodedata.normalize("NFC", text)
    return _ACCOUNT_ID.sub(_ACCOUNT, text.strip())


def _text(limit: int) -> _Check:
    def check(value: Any) -> str:
        text = _clean(value, limit)
        if not text:
            raise _BadValueError("invalid_value")
        return text

    return check


def _name_tag(value: Any) -> str | None:
    """AWS allows an empty `Name` tag. It means the same as no tag."""
    return _clean(value, LONG_TEXT) or None


def _pattern(pattern: re.Pattern[str]) -> _Check:
    def check(value: Any) -> str:
        if not pattern.fullmatch(_string(value)):
            raise _BadValueError("invalid_value")
        return value

    return check


def _one_of(*allowed: str) -> _Check:
    def check(value: Any) -> str:
        if _string(value) not in allowed:
            raise _BadValueError("invalid_value")
        return value

    return check


def _integer(low: int, high: int) -> _Check:
    def check(value: Any) -> int:
        if type(value) is not int:  # bool is a subclass of int
            raise _BadValueError("wrong_type")
        if not low <= value <= high:
            raise _BadValueError("out_of_range")
        return value

    return check


def _number(high: int) -> _Check:
    def check(value: Any) -> float:
        if type(value) not in (int, float):
            raise _BadValueError("wrong_type")
        if not 0 <= value <= high:
            raise _BadValueError("out_of_range")
        return float(value)

    return check


def _boolean(value: Any) -> bool:
    if type(value) is not bool:
        raise _BadValueError("wrong_type")
    return value


def _decimal(value: Any) -> Decimal:
    if not _DECIMAL.fullmatch(_string(value)):
        raise _BadValueError("invalid_number")
    return Decimal(value)


def _positive_decimal(value: Any) -> Decimal:
    number = _decimal(value)
    if number < 0:
        raise _BadValueError("out_of_range")
    return number


def _time(value: Any) -> datetime:
    if not _TIME.fullmatch(_string(value)):
        raise _BadValueError("invalid_value")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise _BadValueError("invalid_value") from None


def _optional(check: _Check) -> _Check:
    return lambda value: None if value is None else check(value)


def _list(check: _Check, limit: int) -> _Check:
    def read(value: Any) -> tuple[Any, ...]:
        if type(value) is not list:
            raise _BadValueError("wrong_type")
        if len(value) > limit:
            raise _BadValueError("too_many_items")
        items = []
        for index, item in enumerate(value):
            try:
                items.append(check(item))
            except _BadValueError as bad:
                raise _BadValueError(bad.code, f"[{index}]{bad.where}") from None
        return tuple(items)

    return read


def _unique(check: _Check) -> _Check:
    def read(value: Any) -> tuple[Any, ...]:
        items = check(value)
        if len(set(items)) != len(items):
            raise _BadValueError("duplicate_item")
        return items

    return read


def _object(build: Callable[..., Any], fields: Mapping[str, _Check]) -> _Check:
    def read(value: Any) -> Any:
        if type(value) is not dict:
            raise _BadValueError("wrong_type")
        if value.keys() != fields.keys():
            unknown = value.keys() - fields.keys()
            raise _BadValueError("unknown_field" if unknown else "missing_field")
        clean = {}
        for name, check in fields.items():
            try:
                # `class` is a Python keyword.
                clean["class_name" if name == "class" else name] = check(value[name])
            except _BadValueError as bad:
                raise _BadValueError(bad.code, f".{name}{bad.where}") from None
        return build(**clean)

    return read


# ---------------------------------------------------------------------------
# The format
# ---------------------------------------------------------------------------

_short = _text(SHORT_TEXT)
_long = _text(LONG_TEXT)
_region = _pattern(_REGION)
_percent = _number(100)
_rate = _optional(_integer(0, MAX_RATE))


def _build_usage(**fields: Any) -> Usage:
    usage = Usage(**fields)
    if max(usage.average, usage.p95) > usage.maximum + PERCENT_ROUNDING:
        raise _BadValueError("inconsistent")
    return usage


def _build_database(**fields: Any) -> Database:
    database = Database(**fields)
    if database.kind == "cluster":
        wrong = database.cluster_id is not None or database.cpu is not None
    else:
        wrong = database.class_name is None
    if wrong:
        raise _BadValueError("inconsistent")
    return database


def _build_commitment(**fields: Any) -> Commitment:
    commitment = Commitment(**fields)
    if (commitment.kind == "savings_plan") != (commitment.hourly_commitment is not None):
        raise _BadValueError("inconsistent")
    return commitment


def _build_cost(**fields: Any) -> Cost:
    cost = Cost(**fields)
    if cost.status == "available":
        wrong = cost.month is None or cost.currency is None
    else:
        wrong = any(value for name, value in fields.items() if name != "status")
    if wrong:
        raise _BadValueError("inconsistent")
    return cost


_usage = _optional(
    _object(
        _build_usage,
        {"hours": _integer(1, 336), "average": _percent, "p95": _percent, "maximum": _percent},
    )
)


def _read_region(parts: frozenset[str]) -> _Check:
    return _object(
        RegionStatus,
        {"region": _region, "unread": _unique(_list(_one_of(*parts), len(parts)))},
    )


_read_server = _object(
    AwsServer,
    {
        "id": _pattern(_SERVER_ID),
        "name": _optional(_name_tag),
        "region": _region,
        "state": _one_of("pending", "running", "stopping", "stopped", "shutting-down"),
        "type": _short,
        "platform": _long,
        "operation": _long,
        "tenancy": _one_of("default", "dedicated", "host"),
        "lifecycle": _one_of("on-demand", "spot", "other"),
        "launched_at": _time,
        "cpu": _usage,
        "memory": _usage,
    },
)

_DISK: Mapping[str, _Check] = {
    "id": _pattern(_DISK_ID),
    "region": _region,
    "type": _one_of("gp2", "gp3", "io1", "io2", "st1", "sc1", "standard"),
    "size_gib": _integer(1, MAX_GIB),
    "iops": _rate,
    "throughput_mibps": _rate,
    "state": _one_of("creating", "available", "in-use", "deleting", "deleted", "error"),
    "attached_to": _unique(_list(_pattern(_SERVER_ID), MAX_ATTACHMENTS)),
}

_DATABASE: Mapping[str, _Check] = {
    "id": _long,
    "kind": _one_of("instance", "cluster"),
    "cluster_id": _optional(_long),
    "region": _region,
    "engine": _short,
    "engine_version": _short,
    "status": _short,
    "class": _optional(_short),
    "multi_az": _boolean,
    "licence": _optional(_short),
    "storage_type": _optional(_short),
    "storage_gib": _optional(_number(MAX_GIB)),
    "iops": _rate,
    "throughput_mibps": _rate,
    "cpu": _usage,
}

_read_bucket = _object(
    Bucket,
    {
        "name": _long,
        "region": _optional(_region),
        "storage": _list(
            _object(BucketStorage, {"class": _short, "size_bytes": _integer(0, MAX_COUNT)}),
            MAX_STORAGE_CLASSES,
        ),
        "objects": _optional(_integer(0, MAX_COUNT)),
    },
)

_read_commitment = _object(
    _build_commitment,
    {
        "kind": _one_of("savings_plan", "reserved_server", "reserved_database"),
        "region": _optional(_region),
        "description": _long,
        "product": _optional(_long),
        "count": _optional(_integer(1, MAX_RATE)),
        "hourly_commitment": _optional(_positive_decimal),
        "payment": _short,
        "ends_at": _optional(_time),
    },
)

_bytes = _integer(0, MAX_COUNT)
_traffic = _optional(_object(Traffic, {"hours": _integer(0, 336), "bytes": _bytes}))


def _build_address(**fields: Any) -> Address:
    address = Address(**fields)
    if address.server is not None and not address.attached:
        raise _BadValueError("inconsistent")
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
        raise _BadValueError("inconsistent")
    return found


_NETWORK: Mapping[str, _Check] = {
    "load_balancers": _list(
        _object(
            LoadBalancer,
            {
                "name": _short,
                "type": _one_of("application", "network", "gateway", "classic"),
                "region": _region,
                "internet_facing": _boolean,
                "state": _short,
                "created_at": _time,
                "traffic": _traffic,
            },
        ),
        MAX_NETWORK,
    ),
    "nat_gateways": _list(
        _object(
            NatGateway,
            {
                "id": _pattern(_NAT_ID),
                "region": _region,
                "public": _boolean,
                "regional": _boolean,
                "state": _one_of("pending", "available", "deleting"),
                "created_at": _time,
                "traffic": _traffic,
            },
        ),
        MAX_NETWORK,
    ),
    "addresses": _list(
        _object(
            _build_address,
            {
                "id": _pattern(_ADDRESS_ID),
                "region": _region,
                "attached": _boolean,
                "server": _optional(_pattern(_SERVER_ID)),
            },
        ),
        MAX_NETWORK,
    ),
    "snapshots": _list(
        _object(
            _build_snapshots,
            {
                "region": _region,
                "count": _integer(0, MAX_RATE),
                "unused_count": _integer(0, MAX_RATE),
                "unused_disk_gib": _integer(0, MAX_COUNT),
                "unused": _list(
                    _object(
                        UnusedSnapshot,
                        {
                            "id": _pattern(_SNAPSHOT_ID),
                            "disk_gib": _integer(1, MAX_GIB),
                            "full_bytes": _optional(_bytes),
                            "archived": _boolean,
                            "started_at": _time,
                        },
                    ),
                    MAX_UNUSED_SNAPSHOTS,
                ),
            },
        ),
        MAX_REGIONS,
    ),
    "file_systems": _list(
        _object(
            FileSystem,
            {
                "id": _pattern(_FILE_SYSTEM_ID),
                "name": _optional(_name_tag),
                "region": _region,
                "one_zone": _boolean,
                "standard_bytes": _bytes,
                "infrequent_bytes": _bytes,
                "archive_bytes": _bytes,
                "throughput_mode": _one_of("bursting", "provisioned", "elastic"),
                "provisioned_mibps": _optional(_number(MAX_RATE)),
                "created_at": _time,
            },
        ),
        MAX_NETWORK,
    ),
}

_read_cost = _object(
    _build_cost,
    {
        "status": _one_of("available", "not_enabled", "denied", "no_data", "error"),
        "month": _optional(_pattern(_MONTH)),
        "currency": _optional(_one_of("USD")),
        "lines": _list(
            _object(
                CostLine,
                {
                    "region": _short,
                    "service": _long,
                    "usage_type": _long,
                    "amortized": _decimal,
                    "net_amortized": _optional(_decimal),
                    "usage": _decimal,
                },
            ),
            MAX_LINES,
        ),
        "adjustments": _list(
            _object(Adjustment, {"type": _short, "amount": _decimal}), MAX_ADJUSTMENTS
        ),
        "servers_by_payment": _list(
            _object(
                ServerPayment,
                {
                    "region": _short,
                    "usage_type": _long,
                    "operation": _long,
                    "purchase": _long,
                    "amortized": _decimal,
                    "usage": _decimal,
                },
            ),
            MAX_SERVERS_BY_PAYMENT,
        ),
    },
)


def _require_unique(where: str, keys: Iterable[tuple[str | None, ...]]) -> None:
    """Two database names can become equal once their account IDs are replaced. RDS stores them in
    lower case, so upper case ACCOUNT marks such a name."""
    seen = set()
    for index, key in enumerate(keys):
        if key in seen and _ACCOUNT not in (key[-1] or ""):
            raise _BadValueError("duplicate_item", f".{where}[{index}]")
        seen.add(key)


def _build_inventory(**fields: Any) -> AwsInventory:
    del fields["format"]  # checked before the fields were read, as was the version
    inventory = AwsInventory(**fields)
    known = {status.region for status in inventory.regions}
    if not known:
        raise _BadValueError("invalid_value", ".regions")
    for where in ("servers", "disks", "databases", "commitments", *_NETWORK):
        for index, item in enumerate(fields.get(where, ())):
            # Only a commitment can have no Region here.
            if item.region is not None and item.region not in known:
                raise _BadValueError("unknown_region", f".{where}[{index}].region")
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
            raise _BadValueError("inconsistent", f".commitments[{index}].ends_at")
    if inventory.cost.month is not None:
        # The last full month. Counted in months, because year 1 has no month before it.
        year, month = map(int, inventory.cost.month.split("-"))
        collected = inventory.collected_at
        if year * 12 + month != collected.year * 12 + collected.month - 1:
            raise _BadValueError("inconsistent", ".cost.month")
    return inventory


def _any(value: Any) -> Any:
    return value


def _reader(added: Mapping[str, _Check], network: Mapping[str, _Check]) -> _Check:
    """`added` are the fields of a disk and a database that version 1 does not have, `network` the
    lists that came with version 3."""
    parts = PARTS | MORE_PARTS if network else PARTS
    return _object(
        _build_inventory,
        {
            "format": _any,
            "version": _any,
            "collector_version": _pattern(_COLLECTOR_VERSION),
            "label": _short,
            "collected_at": _time,
            "regions": _list(_read_region(parts), MAX_REGIONS),
            "servers": _list(_read_server, MAX_SERVERS),
            "disks": _list(_object(Disk, {**_DISK, **added}), MAX_DISKS),
            "databases": _list(_object(_build_database, {**_DATABASE, **added}), MAX_DATABASES),
            "buckets": _list(_read_bucket, MAX_BUCKETS),
            "commitments": _list(_read_commitment, MAX_COMMITMENTS),
            "cost": _read_cost,
            **network,
        },
    )


_DATES = {"created_at": _optional(_time)}
_READERS = {1: _reader({}, {}), 2: _reader(_DATES, {}), 3: _reader(_DATES, _NETWORK)}


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

# Possessive, and the closing quote is optional, so hostile text cannot cause backtracking.
_JSON_STRING = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?+', re.DOTALL)
_BRACKET = re.compile(r"[\[\]{}]")


def _check_complexity(text: str) -> None:
    """Bound depth and memory before json.loads builds any object."""
    skeleton = _JSON_STRING.sub("", text)
    brackets = sum(map(skeleton.count, "[]{}"))
    if brackets > 2 * MAX_CONTAINERS or skeleton.count(",") > MAX_COMMAS:
        raise _BadValueError("too_complex")
    depth = 0
    for bracket in _BRACKET.findall(skeleton):
        depth += 1 if bracket in "[{" else -1
        if depth > MAX_DEPTH:
            raise _BadValueError("too_complex")


def _bounded(convert: Callable[[str], float]) -> Callable[[str], float]:
    def read(digits: str) -> float:
        if len(digits) > MAX_NUMBER_LENGTH:
            raise _BadValueError("invalid_number")
        number = convert(digits)
        if not math.isfinite(number):
            raise _BadValueError("invalid_number")
        return number

    return read


def _refuse_constant(_: str) -> NoReturn:
    raise _BadValueError("invalid_number")


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _BadValueError("duplicate_field")
    return fields


def _read(data: bytes) -> AwsInventory:
    if not isinstance(data, bytes):
        raise _BadValueError("invalid_input")
    if not data:
        raise _BadValueError("empty_file")
    if len(data) > MAX_BYTES:
        raise _BadValueError("file_too_large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _BadValueError("invalid_encoding") from None
    _check_complexity(text)
    try:
        root = json.loads(
            text,
            parse_int=_bounded(int),
            parse_float=_bounded(float),
            parse_constant=_refuse_constant,
            object_pairs_hook=_refuse_duplicates,
        )
    except ValueError:
        raise _BadValueError("malformed_json") from None
    # Before the exact field check, so that a file of a later version gets the right message.
    if type(root) is not dict or root.get("format") != FORMAT:
        raise _BadValueError("not_an_inventory")
    if type(root.get("version")) is not int or root["version"] not in _READERS:
        raise _BadValueError("unsupported_version")
    return _READERS[root["version"]](root)


def parse_aws_inventory(data: bytes) -> AwsInventory | AwsInventoryError:
    """Read one inventory file. Never raises on bad input."""
    try:
        return _read(data)
    except _BadValueError as bad:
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


def _totals(amounts: Iterable[tuple[str, Decimal]]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for name, amount in amounts:
        totals[name] += amount
    return dict(sorted(totals.items(), key=lambda item: (-item[1], item[0])))


def summarise(inventory: AwsInventory) -> AwsSummary:
    cost = inventory.cost
    net = [line.net_amortized for line in cost.lines if line.net_amortized is not None]
    adjustments = _totals((a.type, a.amount) for a in cost.adjustments)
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
        cost_by_service=_totals((c.service, c.amortized) for c in cost.lines),
        cost_by_region=_totals((c.region, c.amortized) for c in cost.lines),
        unread={r.region: r.unread for r in inventory.regions if r.unread},
        warnings=cost.warnings,
    )
