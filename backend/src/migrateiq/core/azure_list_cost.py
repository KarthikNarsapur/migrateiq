"""What an Azure resource costs a month at Microsoft's public list prices, for an estimate.

Only for an inventory without any cost. The rules and their limits: docs/azure-move.md. Pure.

None means that no list price fits. A resource is never priced in part: a missing piece would make
Azure look cheaper than it is, and a guess could make it look dearer. What the file cannot know,
such as operations of disks and backups, is in no amount, so an estimate is rather too low.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable
from decimal import Decimal
from typing import Final

from migrateiq.core.azure_inventory import AzureServer, Database, Disk, ScaleSet, StorageAccount
from migrateiq.core.azure_prices import AzurePrices
from migrateiq.core.sizing import HOURS_PER_MONTH

DAYS_PER_MONTH: Final = HOURS_PER_MONTH / Decimal(24)
BYTES_PER_GIB: Final = 1024**3
MI_FREE_GIB: Final = 32  # the price of a Managed Instance includes its first storage

# A disk is billed as the next size that is offered: the GiB, and the number in its name.
_SIZES: Final = (
    *((4, 1), (8, 2), (16, 3), (32, 4), (64, 6), (128, 10), (256, 15), (512, 20)),
    *((1024, 30), (2048, 40), (4096, 50), (8192, 60), (16384, 70), (32767, 80)),
)
_SMALLEST_HDD_GIB: Final = 32
_DISK_LETTER: Final = {"Premium": "p", "StandardSSD": "e", "Standard": "s"}
_TIER = re.compile(r"[PES][0-9]{1,2}", re.IGNORECASE)

_SERIES = re.compile(r"standard_([de])([0-9]{1,3})([a-z]*)_(v[0-9])")

_COPIES: Final = {
    "lrs": "lrs",
    "zrs": "zrs",
    "grs": "grs",
    "ragrs": "ra-grs",
    "gzrs": "gzrs",
    "ragzrs": "ra-gzrs",
}


def machine_cost(machine: AzureServer | ScaleSet, prices: AzurePrices) -> Decimal | None:
    """Without the licences of SQL Server, Red Hat and SUSE, as on the AWS side."""
    # The price of a Spot server changes, and the list price is far above it.
    if machine.spot or isinstance(machine, AzureServer) and machine.state == "deallocated":
        return None
    own_licence = (machine.licence or "").casefold().startswith("windows")
    group = "vm_windows" if machine.os == "windows" and not own_licence else "vm_linux"
    hourly = prices.price(group, machine.size.lower())
    count = machine.count if isinstance(machine, ScaleSet) else 1
    return None if hourly is None else hourly * HOURS_PER_MONTH * count


def disk_cost(disk: Disk, prices: AzurePrices) -> Decimal | None:
    """The disks with a price for each size. Premium v2 and Ultra have another model."""
    kind, _, copies = disk.type.partition("_")
    letter = _DISK_LETTER.get(kind)
    if letter is None or disk.size_gib > _SIZES[-1][0]:
        return None
    size = max(disk.size_gib, _SMALLEST_HDD_GIB if letter == "s" else 0)
    name = f"{letter}{_SIZES[bisect_left(_SIZES, (size, 0))][1]}"
    # A premium disk can be paid for the speed of a larger one.
    if disk.tier and _TIER.fullmatch(disk.tier) and disk.tier[0].lower() == letter:
        name = disk.tier.lower()
    return prices.price("disk", f"{name} {copies.lower()}")


def storage_cost(account: StorageAccount, prices: AzurePrices) -> Decimal | None:
    copies = _COPIES.get(account.sku.lower().rpartition("_")[2])
    if not account.blobs or copies is None or account.sku.lower().startswith("premium"):
        return None
    group = "lake" if account.data_lake else "blob"
    return _all(
        prices.stored(
            group, f"{blob.tier.lower()} {copies}", Decimal(blob.size_bytes) / BYTES_PER_GIB
        )
        for blob in account.blobs
        if blob.size_bytes
    )


def databases_cost(databases: Iterable[Database], prices: AzurePrices) -> Decimal | None:
    """The databases that become one RDS instance. One in a pool costs what its pool costs."""
    group = list(databases)
    if not {one.pool_id for one in group} <= {None, *(one.id for one in group)}:
        return None  # a pool that is not in the file
    return _all(_database(one, prices) for one in group if one.pool_id is None)


def _all(amounts: Iterable[Decimal | None]) -> Decimal | None:
    total = None
    for amount in amounts:
        if amount is None:
            return None
        total = amount if total is None else total + amount
    return total


def _database(database: Database, prices: AzurePrices) -> Decimal | None:
    if database.nodes > 1 or database.state == "stopped" or database.storage_gib is None:
        return None
    if database.kind in ("postgresql", "mysql"):
        return _flexible(database, prices)
    if database.capacity_unit == "dtus":
        # The price of a DTU database includes its usual storage.
        key = f"{database.tier.lower()} {Decimal(str(database.capacity)).normalize():f}"
        daily = prices.price("sql_dtu", key) if database.kind == "sql_database" else None
        return None if daily is None else daily * DAYS_PER_MONTH
    return _vcores(database, prices)


def _flexible(database: Database, prices: AzurePrices) -> Decimal | None:
    sku = database.sku.lower()
    # Burstable sizes and one series have a price of their own.
    hourly = prices.price(database.kind, sku.removeprefix("standard_"))
    if hourly is None and (found := _SERIES.fullmatch(sku)):
        letter, vcores, features, version = found.groups()
        one = prices.price(database.kind, f"{letter}{features}{version}")
        hourly = None if one is None else one * int(vcores)
    monthly = _with_storage(hourly, database.kind, Decimal(str(database.storage_gib)), prices)
    # Microsoft bills a standby like the server itself.
    copies = 2 if database.high_availability else 1
    return None if monthly is None else monthly * copies


def _vcores(database: Database, prices: AzurePrices) -> Decimal | None:
    """General Purpose and Business Critical on standard hardware. Not serverless or Hyperscale."""
    tier = {"gp_gen5": "gp", "bc_gen5": "bc"}.get(database.sku.lower())
    zones = database.high_availability and tier == "gp"  # has a price of its own
    if tier is None or zones or database.serverless or database.replicas or not database.capacity:
        return None
    instance = database.kind == "sql_managed_instance"
    key = f"{'instance' if instance else 'database'} {tier}"
    hourly = prices.price("sql", key)
    if database.licence == "LicenseIncluded":
        hourly = _all((hourly, prices.price("sql_licence", key)))
    elif database.licence != "BasePrice":
        return None
    storage = Decimal(str(database.storage_gib)) - (MI_FREE_GIB if instance else 0)
    hourly = None if hourly is None else hourly * Decimal(str(database.capacity))
    return _with_storage(hourly, key, max(storage, Decimal(0)), prices)


def _with_storage(
    hourly: Decimal | None, key: str, gigabytes: Decimal, prices: AzurePrices
) -> Decimal | None:
    storage = prices.price("storage", key)
    if hourly is None or storage is None:
        return None
    return hourly * HOURS_PER_MONTH + gigabytes * storage
