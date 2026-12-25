"""Strict reader for the Azure inventory file. docs/azure-inventory-format.md is the contract.

The uploaded file is untrusted (CLAUDE.md rules 5 and 6). `parse_azure_inventory` never raises on
bad input: it returns an `AzureInventory`, or an `AzureInventoryError` that names the place in the
format and never the content. One bad value refuses the whole file, because a list with a part
missing would give a wrong total.

Text may start with = + - or @. Any CSV or XLSX export must escape it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import partial
from itertools import combinations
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

FORMAT = "migrateiq-azure-inventory"

MAX_BYTES = 20 * 1024 * 1024
# Checked before json.loads builds anything. The deepest valid value is
# file > subscriptions > subscription > cost > lines > entry. The lists of the contract allow more
# entries than these counts, but a file with real Azure names reaches MAX_BYTES first.
MAX_DEPTH = 6
MAX_CONTAINERS = 600_000
MAX_COMMAS = 1_200_000

MAX_SUBSCRIPTIONS = 100
MAX_SERVERS = 5_000
MAX_SCALE_SETS = 2_000
MAX_DISKS = 20_000
MAX_DATABASES = 5_000
MAX_STORAGE_ACCOUNTS = 5_000
MAX_ATTACHMENTS = 16
MAX_BLOB_TIERS = 20
MAX_LINES = 5_000
MAX_CHARGES = 200
MAX_RESOURCES = 50_000
SHORT_TEXT = 64
LONG_TEXT = 256
ID_TEXT = 400  # group, server and database names can be long
MAX_VCPUS = 10_000
MAX_MEMORY_GIB = 100_000
MAX_GPUS = 100
MAX_SCALE_SET_SERVERS = 10_000
MAX_REPLICAS = 100
MAX_NODES = 100
MAX_GIB = 1_000_000
MAX_RATE = 10_000_000  # IOPS and MiB/s
MAX_BLOB_BYTES = 10**18
MAX_CAPACITY = 1_000_000  # vCores or DTUs

WARNING_COST_LISTS_DIFFER = "cost_lists_differ"
WARNING_COMMITMENTS_WITHOUT_COST = "commitments_without_cost"
WARNING_MONTH_NOT_FINAL = "month_not_final"
# Microsoft: charges of a month can change until the fifth day of the next one.
LAST_DAY_OF_CHANGES = 5

PARTS = frozenset(
    {"servers", "scale_sets", "disks", "databases", "storage_accounts", "sizes", "usage", "cost"}
)

_MESSAGES = {
    **MESSAGES,
    "not_an_inventory": "The file is not a MigrateIQ Azure inventory.",
    "unknown_subscription": "An entry is in a subscription that the file does not list.",
    "unknown_resource": "A cost belongs to a resource that the file does not list.",
}


@dataclass(frozen=True, slots=True)
class AzureInventoryError:
    code: str
    message: str
    # Place in the format, such as "servers[12].state". Never content from the file.
    where: str = ""


@dataclass(frozen=True, slots=True)
class CostLine:
    service: str
    region_name: str
    amount: Decimal
    usd: Decimal | None


@dataclass(frozen=True, slots=True)
class CostCharge:
    charge: str
    pricing: str
    amount: Decimal
    usd: Decimal | None


@dataclass(frozen=True, slots=True)
class ResourceCost:
    list: str | None  # which list holds the resource: a server and a disk can have the same ID
    id: str | None
    category: str
    amount: Decimal
    usd: Decimal | None


@dataclass(frozen=True, slots=True)
class Cost:
    """`lines`, `charges` and `resources` are the same total three times. Never add them up."""

    status: str
    month: str | None
    currency: str | None
    lines: tuple[CostLine, ...]
    charges: tuple[CostCharge, ...]
    resources: tuple[ResourceCost, ...]

    @property
    def warnings(self) -> tuple[str, ...]:
        """Reasons to doubt the total, none of which is a refusal."""
        found = []
        # Azure can add to a month between the collector's three cost requests.
        sums = [
            sum((entry.amount for entry in entries), Decimal(0))
            for entries in (self.lines, self.charges, self.resources)
        ]
        # 1 percent of the smaller total, but at least 1 unit of the currency.
        differ = any(
            abs(one - other) > max(Decimal(1), min(abs(one), abs(other)) / 100)
            for one, other in combinations(sums, 2)
        )
        if differ:
            found.append(WARNING_COST_LISTS_DIFFER)
        # Pay-as-you-go accounts get neither the purchase of a commitment nor its share of a cost.
        # A single charge near zero is normal: the unused part of a fully used reservation.
        commitments: dict[str, Decimal] = defaultdict(Decimal)
        for charge in self.charges:
            if charge.pricing in ("Reservation", "SavingsPlan"):
                commitments[charge.pricing] += charge.amount
        if any(abs(amount) < 1 for amount in commitments.values()):
            found.append(WARNING_COMMITMENTS_WITHOUT_COST)
        return tuple(found)


@dataclass(frozen=True, slots=True)
class Subscription:
    key: str
    name: str
    unread: tuple[str, ...]
    cost: Cost


@dataclass(frozen=True, slots=True)
class AzureServer:
    id: str
    name: str
    region: str
    state: str
    size: str
    vcpus: int | None
    memory_gib: float | None
    architecture: str | None
    gpus: int
    os: str
    image: str | None
    licence: str | None
    sql_edition: str | None
    sql_licence: str | None
    spot: bool
    scale_set: bool
    created_at: datetime | None
    cpu: Usage | None
    memory: Usage | None


@dataclass(frozen=True, slots=True)
class ScaleSet:
    id: str
    name: str
    region: str
    size: str
    vcpus: int | None
    memory_gib: float | None
    architecture: str | None
    gpus: int
    os: str
    licence: str | None
    spot: bool
    count: int


@dataclass(frozen=True, slots=True)
class Disk:
    id: str
    name: str
    region: str
    type: str
    size_gib: int
    tier: str | None
    iops: int | None
    throughput_mibps: int | None
    state: str
    attached_to: tuple[str, ...]  # can name a server that is not in the file
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class Database:
    id: str
    name: str
    region: str
    kind: str
    pool_id: str | None  # can name a pool that is not in the file
    state: str | None
    engine_version: str | None
    sku: str
    tier: str
    capacity: float | None
    capacity_unit: str | None
    serverless: bool
    memory_gib: float | None
    storage_gib: float | None
    iops: int | None
    high_availability: bool
    replicas: int
    nodes: int  # each with the capacity, memory and storage above
    licence: str | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class BlobTier:
    tier: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class StorageAccount:
    id: str
    name: str
    region: str
    kind: str
    sku: str
    default_tier: str | None
    data_lake: bool
    blobs: tuple[BlobTier, ...] | None  # None: could not be read


@dataclass(frozen=True, slots=True)
class AzureInventory:
    collector_version: str
    label: str
    collected_at: datetime
    subscriptions: tuple[Subscription, ...]
    servers: tuple[AzureServer, ...]
    scale_sets: tuple[ScaleSet, ...]
    disks: tuple[Disk, ...]
    databases: tuple[Database, ...]
    storage_accounts: tuple[StorageAccount, ...]


# ---------------------------------------------------------------------------
# The format
# ---------------------------------------------------------------------------

_GUID = re.compile(r"[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}")
_REPLACED = "ID"
_redact = partial(_GUID.sub, _REPLACED)

_SUBSCRIPTION_KEY = re.compile(r"s(?:[1-9][0-9]?|100)")

_short = text(SHORT_TEXT, _redact)
_long = text(LONG_TEXT, _redact)
_id_text = text(ID_TEXT, _redact)
_region = pattern(re.compile(r"[a-z0-9]{1,32}"))
_rate = optional(integer(0, MAX_RATE))


def _require_lower_case(value: str) -> None:
    """A replaced GUID is the only thing in upper case."""
    rest = value.replace(_REPLACED, "")
    if rest != rest.lower():
        raise BadValueError("invalid_value")


def _short_lower_case(value: Any) -> str:
    found = _short(value)
    _require_lower_case(found)
    return found


def _image(value: Any) -> str:
    found = _long(value)
    parts = found.split("/")
    if len(parts) != 3 or not all(part.strip() for part in parts):
        raise BadValueError("invalid_value")
    return found


def _id(*lengths: int) -> Check:
    """`lengths`: how many parts the ID can have, the subscription key included."""

    def check(value: Any) -> str:
        found = _id_text(value)
        parts = found.split("/")
        if (
            len(parts) not in lengths
            or not all(part.strip() for part in parts)
            or not _SUBSCRIPTION_KEY.fullmatch(parts[0])
        ):
            raise BadValueError("invalid_value")
        _require_lower_case(found)
        return found

    return check


def _subscription_of(resource_id: str) -> str:
    return resource_id.split("/", 1)[0]


def _build_cost(**fields: Any) -> Cost:
    cost = Cost(**fields)
    if cost.status == "available":
        wrong = cost.month is None or cost.currency is None or not cost.lines
    else:
        wrong = any(value for name, value in fields.items() if name != "status")
    without_usd = {e.usd is None for e in (*cost.lines, *cost.charges, *cost.resources)}
    if wrong or len(without_usd) > 1:
        raise BadValueError("inconsistent")
    require_unique("lines", ((e.service, e.region_name) for e in cost.lines))
    require_unique("charges", ((e.charge, e.pricing) for e in cost.charges))
    require_unique("resources", ((e.list, e.id, e.category) for e in cost.resources))
    return cost


def _build_resource_cost(**fields: Any) -> ResourceCost:
    cost = ResourceCost(**fields)
    if (cost.list is None) != (cost.id is None):
        raise BadValueError("inconsistent")
    return cost


def _build_subscription(**fields: Any) -> Subscription:
    subscription = Subscription(**fields)
    if ("cost" in subscription.unread) != (subscription.cost.status in ("denied", "error")):
        raise BadValueError("inconsistent")
    return subscription


def _build_server(**fields: Any) -> AzureServer:
    server = AzureServer(**fields)
    if (server.vcpus is None) != (server.memory_gib is None) or (
        server.sql_edition is None and server.sql_licence is not None
    ):
        raise BadValueError("inconsistent")
    return server


def _build_scale_set(**fields: Any) -> ScaleSet:
    scale_set = ScaleSet(**fields)
    if (scale_set.vcpus is None) != (scale_set.memory_gib is None):
        raise BadValueError("inconsistent")
    return scale_set


def _build_database(**fields: Any) -> Database:
    database = Database(**fields)
    on_a_server = database.kind in ("sql_database", "sql_pool")
    wrong = (
        len(database.id.split("/")) != (4 if on_a_server else 3)
        or (database.capacity is None) != (database.capacity_unit is None)
        or (database.memory_gib is not None and database.kind not in ("postgresql", "mysql"))
        or (database.nodes > 1 and database.kind != "postgresql")
    )
    if database.pool_id is not None:
        wrong = (
            wrong
            or database.kind != "sql_database"
            or database.capacity is not None
            or _subscription_of(database.pool_id) != _subscription_of(database.id)
        )
    if wrong:
        raise BadValueError("inconsistent")
    return database


def _build_storage_account(**fields: Any) -> StorageAccount:
    account = StorageAccount(**fields)
    require_unique("blobs", ((blob.tier,) for blob in account.blobs or ()))
    return account


_MONEY: Mapping[str, Check] = {"amount": decimal, "usd": optional(decimal)}

_read_cost = object_of(
    _build_cost,
    {
        "status": one_of("available", "no_data", "denied", "error"),
        "month": optional(year_month),
        "currency": optional(pattern(re.compile(r"[A-Z]{3}"))),
        "lines": list_of(
            object_of(CostLine, {"service": _long, "region_name": _long, **_MONEY}), MAX_LINES
        ),
        "charges": list_of(
            object_of(CostCharge, {"charge": _short, "pricing": _short, **_MONEY}), MAX_CHARGES
        ),
        "resources": list_of(
            object_of(
                _build_resource_cost,
                {
                    "list": optional(
                        one_of("servers", "scale_sets", "disks", "databases", "storage_accounts")
                    ),
                    "id": optional(_id(3, 4)),
                    "category": _long,
                    **_MONEY,
                },
            ),
            MAX_RESOURCES,
        ),
    },
)

_read_subscription = object_of(
    _build_subscription,
    {
        "key": pattern(_SUBSCRIPTION_KEY),
        "name": _short,
        "unread": unique(list_of(one_of(*PARTS), len(PARTS))),
        "cost": _read_cost,
    },
)

_RESOURCE: Mapping[str, Check] = {"id": _id(3), "name": _long, "region": _region}

_MACHINE: Mapping[str, Check] = {
    **_RESOURCE,
    "size": _short,
    "vcpus": optional(integer(1, MAX_VCPUS)),
    "memory_gib": optional(number(MAX_MEMORY_GIB, above_zero=True)),
    "architecture": optional(one_of("x64", "arm64")),
    "gpus": integer(0, MAX_GPUS),
    "os": one_of("windows", "linux", "unknown"),
    "licence": optional(_short),
    "spot": boolean,
}

_read_server = object_of(
    _build_server,
    {
        **_MACHINE,
        "state": one_of("running", "stopped", "deallocated", "other"),
        "image": optional(_image),
        "sql_edition": optional(_short),
        "sql_licence": optional(one_of("PAYG", "AHUB", "DR")),
        "scale_set": boolean,
        "created_at": optional(utc_time),
        "cpu": usage,
        "memory": usage,
    },
)

_read_scale_set = object_of(
    _build_scale_set, {**_MACHINE, "count": integer(0, MAX_SCALE_SET_SERVERS)}
)

_read_disk = object_of(
    Disk,
    {
        **_RESOURCE,
        "type": one_of(
            "Standard_LRS",
            "StandardSSD_LRS",
            "StandardSSD_ZRS",
            "Premium_LRS",
            "Premium_ZRS",
            "PremiumV2_LRS",
            "UltraSSD_LRS",
        ),
        "size_gib": integer(1, MAX_GIB),
        "tier": optional(_short),
        "iops": _rate,
        "throughput_mibps": _rate,
        "state": _short_lower_case,
        "attached_to": unique(list_of(_id(3), MAX_ATTACHMENTS)),
        "created_at": optional(utc_time),
    },
)

_read_database = object_of(
    _build_database,
    {
        **_RESOURCE,
        "id": _id(3, 4),  # which of the two depends on the kind
        "kind": one_of("sql_database", "sql_pool", "sql_managed_instance", "postgresql", "mysql"),
        "pool_id": optional(_id(4)),
        "state": optional(_short_lower_case),
        "engine_version": optional(_short),
        "sku": _short,
        "tier": _short,
        "capacity": optional(number(MAX_CAPACITY, above_zero=True)),
        "capacity_unit": optional(one_of("vcores", "dtus")),
        "serverless": boolean,
        "memory_gib": optional(number(MAX_MEMORY_GIB, above_zero=True)),
        "storage_gib": optional(number(MAX_GIB)),
        "iops": _rate,
        "high_availability": boolean,
        "replicas": integer(0, MAX_REPLICAS),
        "nodes": integer(1, MAX_NODES),
        "licence": optional(one_of("LicenseIncluded", "BasePrice")),
        "created_at": optional(utc_time),
    },
)

_read_blob_tier = object_of(BlobTier, {"tier": _short, "size_bytes": integer(0, MAX_BLOB_BYTES)})

_read_storage_account = object_of(
    _build_storage_account,
    {
        **_RESOURCE,
        "kind": _short,
        "sku": _short,
        "default_tier": optional(_short),
        "data_lake": boolean,
        "blobs": optional(list_of(_read_blob_tier, MAX_BLOB_TIERS)),
    },
)

_LISTS: Mapping[str, Check] = {
    "servers": list_of(_read_server, MAX_SERVERS),
    "scale_sets": list_of(_read_scale_set, MAX_SCALE_SETS),
    "disks": list_of(_read_disk, MAX_DISKS),
    "databases": list_of(_read_database, MAX_DATABASES),
    "storage_accounts": list_of(_read_storage_account, MAX_STORAGE_ACCOUNTS),
}


def _build_inventory(**fields: Any) -> AzureInventory:
    del fields["format"], fields["version"]  # checked before the fields were read
    inventory = AzureInventory(**fields)
    keys = {subscription.key for subscription in inventory.subscriptions}
    if not keys:
        raise BadValueError("invalid_value", ".subscriptions")
    require_unique("subscriptions", ((s.key,) for s in inventory.subscriptions))
    known = set()
    for where in _LISTS:
        for index, item in enumerate(fields[where]):
            if _subscription_of(item.id) not in keys:
                raise BadValueError("unknown_subscription", f".{where}[{index}].id")
            known.add((where, item.id))
        require_unique(where, ((item.id,) for item in fields[where]))
    for index, disk in enumerate(inventory.disks):
        for position, server in enumerate(disk.attached_to):
            if _subscription_of(server) not in keys:
                where = f".disks[{index}].attached_to[{position}]"
                raise BadValueError("unknown_subscription", where)
    for index, subscription in enumerate(inventory.subscriptions):
        where = f".subscriptions[{index}].cost"
        month = subscription.cost.month
        if month is not None and not is_last_full_month(month, inventory.collected_at):
            raise BadValueError("inconsistent", f"{where}.month")
        for position, entry in enumerate(subscription.cost.resources):
            if entry.id is not None and (
                (entry.list, entry.id) not in known
                or _subscription_of(entry.id) != subscription.key
            ):
                raise BadValueError("unknown_resource", f"{where}.resources[{position}].id")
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
            "subscriptions": list_of(_read_subscription, MAX_SUBSCRIPTIONS),
            **_LISTS,
        },
    )
}


def parse_azure_inventory(data: bytes) -> AzureInventory | AzureInventoryError:
    """Read one inventory file. Never raises on bad input."""
    try:
        limits = Limits(MAX_BYTES, MAX_DEPTH, MAX_CONTAINERS, MAX_COMMAS)
        return read_document(data, FORMAT, _READERS, limits)
    except BadValueError as bad:
        return AzureInventoryError(bad.code, _MESSAGES[bad.code], bad.where.removeprefix("."))


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AzureSummary:
    subscriptions: int
    servers: int  # without those of `scale_sets`
    scale_sets: int
    disks: int
    databases: int
    storage_accounts: int
    # The same for every subscription with a cost. None when there is no such subscription.
    month: str | None
    # Currency to total. Different currencies are never added together.
    cost_by_currency: Mapping[str, Decimal]
    # Currency to service to total, highest first.
    cost_by_service: Mapping[str, Mapping[str, Decimal]]
    # Subscription key to the parts that could not be read, or only in part.
    unread: Mapping[str, tuple[str, ...]]
    # Keys of the subscriptions that the totals above leave out, because the file has no cost lines.
    without_cost: tuple[str, ...]
    # Subscription key to its warnings.
    warnings: Mapping[str, tuple[str, ...]]


def summarise(inventory: AzureInventory) -> AzureSummary:
    lines: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    for subscription in inventory.subscriptions:
        cost = subscription.cost
        if cost.currency is not None and cost.lines:
            lines[cost.currency] += ((line.service, line.amount) for line in cost.lines)
    early = inventory.collected_at.day <= LAST_DAY_OF_CHANGES
    warnings = (
        (s.key, s.cost.warnings + ((WARNING_MONTH_NOT_FINAL,) if early and s.cost.month else ()))
        for s in inventory.subscriptions
    )
    by_service = {currency: totals(amounts) for currency, amounts in lines.items()}
    return AzureSummary(
        subscriptions=len(inventory.subscriptions),
        servers=len(inventory.servers),
        scale_sets=len(inventory.scale_sets),
        disks=len(inventory.disks),
        databases=len(inventory.databases),
        storage_accounts=len(inventory.storage_accounts),
        month=next((s.cost.month for s in inventory.subscriptions if s.cost.month), None),
        cost_by_currency={c: sum(found.values(), Decimal(0)) for c, found in by_service.items()},
        cost_by_service=by_service,
        unread={s.key: s.unread for s in inventory.subscriptions if s.unread},
        without_cost=tuple(s.key for s in inventory.subscriptions if not s.cost.lines),
        warnings={key: found for key, found in warnings if found},
    )
