#!/usr/bin/env python3
"""Build the service price files (AWS to AWS), one per AWS Region, from AWS's public price list.

It writes backend/src/migrateiq/core/service_prices/<region>.json: EC2, EBS, RDS and Aurora, S3,
load balancers, NAT gateways, public IPv4 addresses, EFS, data transfer, Savings Plans and Reserved
Instances. docs/aws-service-prices.md says what is in them. Like build_price_snapshot.py, whose
parts it reuses, it needs no AWS account.

    python3 scripts/build_service_prices.py

It downloads about 11 GB, three Regions at a time (about 1.5 GB of disk), and deletes each file
after use. `--region <code>` (repeatable) builds only some Regions. A Region that cannot be built
is named with the reason, its existing file is left alone, and the exit code is 1.

A price that is missing or has two different values is never guessed: it is left out and listed in
`coverage_gaps`. The files expire after 35 days, like the price snapshots. Never edit one by hand.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_price_snapshot as prices  # noqa: E402
from build_price_snapshot import BuildError, Row  # noqa: E402

from migrateiq.core.price_snapshot import (  # noqa: E402
    SCHEMA_VERSION,
    SnapshotRefusedError,
    seal,
)
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, Architecture  # noqa: E402
from migrateiq.core.regions import REGION_NAMES  # noqa: E402
from migrateiq.core.service_prices import (  # noqa: E402
    DATABASE_COLUMNS,
    DATABASE_OPERATIONS,
    EC2_COLUMNS,
    EC2_OPERATIONS,
    ITEMS,
    S3_USAGE,
    SIZE_KEY,
    USAGE_PREFIX,
    load_service_prices,
    parse_service_prices,
)

OUTPUT_DIR = prices.ROOT / "backend" / "src" / "migrateiq" / "core" / "service_prices"
WORKERS = 3

_PRICE_COLUMNS = {"SKU", "TermType", "Unit", "PricePerUnit", "Currency", "usageType", "operation"}
_PLACE_COLUMNS = {"Location Type", "Region Code", "StartingRange", "EndingRange"}
_SIZE_COLUMNS = {
    "vCPU",
    "Memory",
    "Physical Processor",
    "Processor Architecture",
    "Current Generation",
}
_RESERVED_ROW_COLUMNS = {"LeaseContractLength", "PurchaseOption", "OfferingClass"}
# Offer (the last part of its address), the offer code inside the file, the columns we rely on.
_OFFERS: dict[str, tuple[str, str, set[str]]] = {
    "AmazonEC2": (
        prices.EC2_BASE,
        "AmazonEC2",
        prices._COLUMNS | _PRICE_COLUMNS | _PLACE_COLUMNS | _RESERVED_ROW_COLUMNS | _SIZE_COLUMNS,
    ),
    "AmazonRDS": (
        "/offers/v1.0/aws/AmazonRDS",
        "AmazonRDS",
        _PRICE_COLUMNS
        | _PLACE_COLUMNS
        | _RESERVED_ROW_COLUMNS
        | _SIZE_COLUMNS
        | {"Product Family", "Instance Type"},
    ),
    "AmazonS3": ("/offers/v1.0/aws/AmazonS3", "AmazonS3", _PRICE_COLUMNS | _PLACE_COLUMNS),
    "AmazonS3GlacierDeepArchive": (
        "/offers/v1.0/aws/AmazonS3GlacierDeepArchive",
        "AmazonS3GlacierDeepArchive",
        _PRICE_COLUMNS | _PLACE_COLUMNS,
    ),
    "AWSDataTransfer": (
        "/offers/v1.0/aws/AWSDataTransfer",
        "AWSDataTransfer",
        _PRICE_COLUMNS
        | {"StartingRange", "EndingRange", "Transfer Type", "From Region Code"}
        | {"From Location Type", "To Location", "To Location Type", "To Region Code"},
    ),
    **{
        offer: (f"/offers/v1.0/aws/{offer}", offer, _PRICE_COLUMNS | _PLACE_COLUMNS)
        for offer in ("AWSELB", "AmazonVPC", "AmazonEFS")
    },
    "SavingsPlans": (
        "/savingsPlan/v1.0/aws/AWSComputeSavingsPlan",
        "AmazonComputeSavingsPlan",
        {"Unit", "DiscountedRate", "Currency", "DiscountedSKU", "DiscountedServiceCode"}
        | {"DiscountedOperation", "DiscountedInstanceType", "DiscountedRegionCode"}
        | {"DiscountedUsageType"}
        | {"PurchaseOption", "LeaseContractLength", "LeaseContractLengthUnit", "Product Family"},
    ),
}

_PAYMENT = {"No Upfront": "no", "Partial Upfront": "partial", "All Upfront": "all"}
_PLAN = {"ComputeSavingsPlans": "compute", "EC2InstanceSavingsPlans": "instance"}
_DEPLOYMENT = {
    "InstanceUsage": "single",
    "Multi-AZUsage": "multi",
    "MirrorUsage": "multi",
    "Multi-AZClusterUsage": "cluster",
    "InstanceUsageIOOptimized": "io_optimized",
}
_SIZE_PARTS = ("vCPU", "memory", "architecture", "generation")
_MEMORY = re.compile(r"([0-9]+(?:\.[0-9]+)?)(?: GiB)?", re.ASCII)
_WHOLE = re.compile(r"[1-9][0-9]*", re.ASCII)
_X86_ONLY = {"x86", "32-bit or 64-bit"}  # "64-bit" is said of both
_HOURS = {"Hrs", "Hours"}
_GB_MONTH = {"GB-Mo", "GB-month"}
_DISK_USAGE = {
    "EBS:VolumeUsage.gp2": ("gp2_gb_month", _GB_MONTH),
    "EBS:VolumeUsage.gp3": ("gp3_gb_month", _GB_MONTH),
    "EBS:VolumeP-IOPS.gp3": ("gp3_iops_month", {"IOPS-Mo"}),
    "EBS:VolumeP-Throughput.gp3": ("gp3_mibps_month", {"GiBps-mo"}),
    "EBS:VolumeUsage.piops": ("io1_gb_month", _GB_MONTH),
    "EBS:VolumeP-IOPS.piops": ("io1_iops_month", {"IOPS-Mo"}),
    "EBS:VolumeUsage.io2": ("io2_gb_month", _GB_MONTH),
    "EBS:VolumeP-IOPS.io2": ("io2_iops_month", {"IOPS-Mo"}),
    "EBS:VolumeP-IOPS.io2.tier2": ("io2_iops_month", {"IOPS-Mo"}),
    "EBS:VolumeP-IOPS.io2.tier3": ("io2_iops_month", {"IOPS-Mo"}),
    "EBS:VolumeUsage.st1": ("st1_gb_month", _GB_MONTH),
    "EBS:VolumeUsage.sc1": ("sc1_gb_month", _GB_MONTH),
    "EBS:VolumeUsage": ("standard_gb_month", _GB_MONTH),
    "EBS:VolumeIOUsage": ("standard_io", {"IOs"}),
    "EBS:SnapshotUsage": ("snapshot_gb_month", _GB_MONTH),
    "EBS:SnapshotArchiveStorage": ("snapshot_archive_gb_month", _GB_MONTH),
}
# The io2 tiers are separate products whose range (IOPS of one volume) is only in their text.
_IO2_RANGE = {
    "EBS:VolumeP-IOPS.io2": ("0", "32000"),
    "EBS:VolumeP-IOPS.io2.tier2": ("32000", "64000"),
    "EBS:VolumeP-IOPS.io2.tier3": ("64000", "Inf"),
}
_DATABASE_VOLUMES = {
    "GP2-Storage": ("gp2_gb_month", _GB_MONTH),
    "GP3-Storage": ("gp3_gb_month", _GB_MONTH),
    "GP3-PIOPS": ("gp3_iops_month", {"IOPS-Mo"}),
    "GP3-Throughput": ("gp3_mibps_month", {"MBPS-Mo"}),
    "PIOPS-Storage": ("io1_gb_month", _GB_MONTH),
    "PIOPS": ("io1_iops_month", {"IOPS-Mo"}),
    "PIOPS-Storage-IO2": ("io2_gb_month", _GB_MONTH),
    "IO2-PIOPS": ("io2_iops_month", {"IOPS-Mo"}),
    "StorageUsage": ("standard_gb_month", _GB_MONTH),
}
_DATABASE_USAGE = {
    **{
        f"RDS:{prefix}{usage}": (f"{deployment} {item}", units)
        for prefix, deployment in (
            ("", "single"),
            ("Multi-AZ-", "multi"),
            ("Mirror-", "mirror"),
            ("Multi-AZCluster-", "cluster"),
        )
        for usage, (item, units) in _DATABASE_VOLUMES.items()
    },
    "RDS:ChargedBackupUsage": ("backup_gb_month", _GB_MONTH),
    "Aurora:BackupUsage": ("aurora backup_gb_month", _GB_MONTH),
    "Aurora:StorageUsage": ("aurora storage_gb_month", _GB_MONTH),
    "Aurora:StorageIOUsage": ("aurora io", {"IOs"}),
    "Aurora:IO-OptimizedStorageUsage": ("aurora io_optimized_storage_gb_month", _GB_MONTH),
    "Aurora:ServerlessV2Usage": ("aurora serverless_v2_acu_hour", {"ACU-Hr"}),
    "Aurora:ServerlessV2IOOptimizedUsage": (
        "aurora io_optimized_serverless_v2_acu_hour",
        {"ACU-Hr"},
    ),
}
# The list has a row for each kind of traffic of a regional gateway, today all at one price.
_NAT_USAGE = {
    "NatGateway-Hours": ("hour", _HOURS),
    "NatGateway-Bytes": ("gb", {"GB"}),
    "RegionalNatGateway-Hours": ("regional_hour", _HOURS),
    "RegionalNatGateway-Bytes": ("regional_gb", {"GB"}),
}
# Offers whose usage type alone does not say what the product is: by group, then by usage type and
# operation. EFS lists the rounding up of small files, and reads and writes of the colder classes,
# as products of their own. They share an item, which has no price where their prices differ or
# where one of them is missing. Only the small files may be missing: many Regions do not list them.
_SERVICE_USAGE: dict[str, tuple[str, dict[tuple[str, str], tuple[str, set[str]]]]] = {
    "AWSELB": (
        "load_balancer",
        {
            ("LoadBalancerUsage", "LoadBalancing"): ("classic_hour", _HOURS),
            ("DataProcessing-Bytes", "LoadBalancing"): ("classic_gb", {"GB"}),
            **{
                (usage, f"LoadBalancing:{kind.capitalize()}"): (f"{kind}_{item}", units)
                for kind in ("application", "network", "gateway")
                for usage, item, units in (
                    ("LoadBalancerUsage", "hour", _HOURS),
                    ("LCUUsage", "lcu_hour", {"LCU-Hrs"}),
                )
            },
        },
    ),
    "AmazonVPC": (
        "public_address",
        {
            ("PublicIPv4:InUseAddress", ""): ("in_use_hour", _HOURS),
            ("PublicIPv4:IdleAddress", ""): ("idle_hour", _HOURS),
        },
    ),
    "AmazonEFS": (
        "file_system",
        {
            ("TimedStorage-ByteHrs", ""): ("standard_gb_month", _GB_MONTH),
            ("TimedStorage-Z-ByteHrs", ""): ("one_zone_gb_month", _GB_MONTH),
            **{
                (f"{usage}-{part}", operation): (item, _GB_MONTH)
                for usage, item in (
                    ("IATimedStorage", "ia_gb_month"),
                    ("IATimedStorage-ET", "ia_elastic_gb_month"),
                    ("IATimedStorage-Z", "one_zone_ia_gb_month"),
                    ("ArchiveTimedStorage", "archive_gb_month"),
                )
                for part, operation in (("ByteHrs", ""), ("SmallFiles", "Overhead"))
            },
            ("ProvisionedTP-MiBpsHrs", ""): ("provisioned_mibps_month", {"MiBps-Mo"}),
            ("ETDataAccess-Bytes", "Read"): ("elastic_read_gb", {"GB"}),
            ("ETDataAccess-Bytes", "Write"): ("elastic_write_gb", {"GB"}),
            **{
                (f"{tier}DataAccess-Bytes", operation): (f"{tier.lower()}_access_gb", {"GB"})
                for tier in ("IA", "Archive")
                for operation in ("Read", "Write")
            },
        },
    ),
}
_BUCKET_USAGE = {usage: (usage, _GB_MONTH) for usage in S3_USAGE.values()}
# Without these the file is of no use, so the Region is refused.
_REQUIRED = {
    ("disk", "gp2_gb_month"),
    ("disk", "gp3_gb_month"),
    ("disk", "snapshot_gb_month"),
    ("database", "single gp3_gb_month"),
    ("database", "aurora storage_gb_month"),
    ("bucket", "TimedStorage-ByteHrs"),
    ("transfer", "internet"),
}


class _Table:
    """Prices by row and column. A cell with two different prices keeps neither."""

    def __init__(self, columns: tuple[str, ...]) -> None:
        self.columns = columns
        self.rows: dict[tuple[str, str], dict[str, str | None]] = defaultdict(dict)
        self.sizes: dict[str, dict[str, str]] = defaultdict(dict)

    def add(self, row: tuple[str, str], column: str, usd: str | None) -> None:
        if self.rows[row].setdefault(column, usd) != usd:
            self.rows[row][column] = None

    def add_size(self, name: str, row: Row) -> None:
        """A product may leave a value out, but two products must not disagree."""
        for column, value in _size(row).items():
            if value is not None and self.sizes[name].setdefault(column, value) != value:
                raise BuildError(f"{prices._safe(name)} has two values for {column}")

    def finish(self, label: str, gaps: dict[str, str]) -> dict[str, dict[str, str]]:
        found: dict[str, dict[str, str]] = defaultdict(dict)
        missing: dict[str, set[str]] = defaultdict(set)
        for (name, key), cells in sorted(self.rows.items()):
            if cells.get("on_demand") is None:
                gaps[prices._safe(f"{label} {name} {key}")] = "no single on-demand price"
                continue
            values = [cells.get(column) for column in self.columns]
            missing[name] |= {
                " ".join(column.split(" ")[:2])
                for column, value in zip(self.columns, values, strict=True)
                if value is None
            }
            found[name][key] = " ".join(value or "-" for value in values)
        for name, terms in missing.items():
            if terms:  # a "-" in the row says exactly which
                gaps[f"{label} {name}"] = f"some rows lack: {' and '.join(sorted(terms))}"
        for name, entry in found.items():
            size = [self.sizes[name].get(column) for column in _SIZE_PARTS]
            unknown = [c for c, value in zip(_SIZE_PARTS, size, strict=True) if value is None]
            if unknown:
                gaps[prices._safe(f"{label} {name} size")] = f"not stated: {' and '.join(unknown)}"
            entry[SIZE_KEY] = " ".join(value or "-" for value in size)
        if not found:
            raise BuildError(f"no usable {label} prices")
        return dict(found)


class _Units:
    """Prices per unit, with tiers. An item with two prices for one tier keeps none."""

    def __init__(self) -> None:
        self.tiers: dict[tuple[str, str], dict[str, tuple[str, str | None]]] = defaultdict(dict)

    def add(self, group: str, item: str, start: str, end: str, usd: str | None) -> None:
        if self.tiers[group, item].setdefault(start, (end, usd)) != (end, usd):
            self.tiers[group, item][start] = (end, None)

    def finish(self, region: str, gaps: dict[str, str]) -> dict[str, dict[str, list[list[str]]]]:
        units: dict[str, dict[str, list[list[str]]]] = {}
        for group, items in ITEMS.items():
            units[group] = {}
            for item in sorted(items - {region}):
                tiers = self._contiguous((group, item))
                if tiers:
                    units[group][item] = tiers
                elif (group, item) in _REQUIRED:
                    raise BuildError(f"no single price for {group} {item}")
                else:
                    listed = (group, item) in self.tiers
                    gaps[f"{group} {item}"] = "no single price" if listed else "not in price list"
        return units

    def _contiguous(self, key: tuple[str, str]) -> list[list[str]] | None:
        tiers = self.tiers.get(key, {})
        found: list[list[str]] = []
        start = "0"
        while start != "Inf":
            end, usd = tiers.get(start, ("", None))
            if usd is None or len(found) > len(tiers):
                return None
            found.append([start, usd])
            start = end
        return found if len(found) == len(tiers) else None


def _size(row: Row) -> dict[str, str | None]:
    vcpu, current = row["vCPU"], row["Current Generation"]
    # Some RDS rows leave "GiB" out.
    memory = _MEMORY.fullmatch(row["Memory"].replace(",", ""))
    processor = row["Physical Processor"]
    architecture = None
    if "Graviton" in processor:
        architecture = Architecture.ARM64
    elif re.search("Intel|AMD", processor) or row["Processor Architecture"] in _X86_ONLY:
        architecture = Architecture.X86_64
    values = (
        vcpu if _WHOLE.fullmatch(vcpu) else None,
        prices._normalise(memory.group(1)) if memory and float(memory.group(1)) else None,
        architecture,
        {"Yes": "yes", "No": "no"}.get(current),
    )
    return dict(zip(_SIZE_PARTS, values, strict=True))


def _positive(price: str, currency: str) -> str | None:
    usd = prices._usd({"PricePerUnit": price, "Currency": currency})
    return None if usd is None or Decimal(usd) == 0 else usd


def _usage(row: Row, column: str = "usageType") -> str:
    return USAGE_PREFIX.sub("", row[column])


def _add_unit(
    units: _Units, group: str, usages: Mapping[str, tuple[str, Collection[str]]], row: Row
) -> None:
    usage = _usage(row)
    if usage not in usages or row["TermType"] != "OnDemand":
        return
    item, expected = usages[usage]
    usd = _positive(row["PricePerUnit"], row["Currency"]) if row["Unit"] in expected else None
    if usd is not None and row["Unit"] == "GiBps-mo":
        # AWS prices throughput per GiBps but sells it per MiBps.
        usd = prices._normalise(f"{Decimal(usd) / 1024:.10f}")
    start, end = _IO2_RANGE.get(usage, (row["StartingRange"], row["EndingRange"]))
    units.add(group, item, start, end, usd)


def _add_hourly(table: _Table, key: tuple[str, str], row: Row) -> None:
    """An On-Demand price, or one part of a standard Reserved Instance."""
    if row["TermType"] == "OnDemand":
        usd = _positive(row["PricePerUnit"], row["Currency"]) if row["Unit"] in _HOURS else None
        table.add(key, "on_demand", usd)
        table.add_size(key[0], row)
        return
    if row["TermType"] != "Reserved" or row["OfferingClass"] != "standard":
        return
    payment, years = _PAYMENT.get(row["PurchaseOption"]), row["LeaseContractLength"]
    part = {"Hrs": "hourly", "Quantity": "upfront"}.get(row["Unit"])
    if payment is None or years not in {"1yr", "3yr"} or part is None:
        raise BuildError("a Reserved Instance has an unexpected term")
    usd = _positive(row["PricePerUnit"], row["Currency"])
    if (payment, part) == ("all", "hourly"):
        if usd is not None:
            raise BuildError("an All Upfront Reserved Instance has a price per hour")
        return
    table.add(key, f"reserved {years[0]} {payment} {part}", usd)


def _read_ec2(rows: Iterable[Row], region: str, table: _Table, units: _Units) -> dict[str, Any]:
    """Fill the tables. Returns the row of the table that each On-Demand SKU stands for."""
    skus: dict[str, tuple[str, str]] = {}
    for row in rows:
        if row["Region Code"] != region or row["Location Type"] != "AWS Region":
            continue
        if prices._location_name(row["Location"]) != REGION_NAMES[region]:
            raise BuildError("the price list names this Region differently from core/regions.py")
        if row["EBS AZ Configuration"] in {"", "single-az"}:
            _add_unit(units, "disk", _DISK_USAGE, row)
        _add_unit(units, "nat_gateway", _NAT_USAGE, row)
        operation = row["operation"]
        if (
            operation not in EC2_OPERATIONS
            or row["Tenancy"] != "Shared"
            or row["CapacityStatus"] != "Used"
            or row["MarketOption"] != "OnDemand"
            or not _usage(row).startswith("BoxUsage")
        ):
            continue
        if (
            row["Operating System"] != EC2_OPERATIONS[operation]
            or row["License Model"] != "No License required"
            or row["Pre Installed S/W"] != "NA"
        ):
            raise BuildError("an EC2 operation code has an unexpected meaning")
        key = (row["Instance Type"], operation)
        _add_hourly(table, key, row)
        if row["TermType"] == "OnDemand":
            skus[row["SKU"]] = key
    return skus


def _read_savings_plans(
    rows: Iterable[Row], region: str, skus: Mapping[str, tuple[str, str]], table: _Table
) -> set[str]:
    """Add the rates. Returns the instance types that have rates but no On-Demand price."""
    unknown: set[str] = set()
    for row in rows:
        operation = row["DiscountedOperation"]
        if (
            row["DiscountedServiceCode"] != "AmazonEC2"
            or row["DiscountedRegionCode"] != region
            or operation not in EC2_OPERATIONS
            or not _usage(row, "DiscountedUsageType").startswith("BoxUsage")
        ):
            continue
        key = skus.get(row["DiscountedSKU"])
        if key is None:
            unknown.add(row["DiscountedInstanceType"])
            continue
        plan, payment = _PLAN.get(row["Product Family"]), _PAYMENT.get(row["PurchaseOption"])
        years = row["LeaseContractLength"]
        if (
            key != (row["DiscountedInstanceType"], operation)
            or plan is None
            or payment is None
            or years not in {"1", "3"}
            or row["LeaseContractLengthUnit"] != "year"
            or row["Unit"] != "Hrs"
        ):
            raise BuildError("a Savings Plans rate has an unexpected product or term")
        rate = _positive(row["DiscountedRate"], row["Currency"])
        table.add(key, f"{plan} {years} {payment}", rate)
    return unknown


_SQL_SERVER = {"0010", "0011", "0012", "0015"}  # Express, Web, Standard, Enterprise


def _read_databases(
    rows: Iterable[Row], region: str, table: _Table, units: _Units, gaps: dict[str, str]
) -> None:
    for row in rows:
        # A column that only some products use is absent from the file of a Region without them.
        if (
            row["Region Code"] != region
            or row["Location Type"] != "AWS Region"
            or row.get("Deployment Model") == "Custom"
        ):
            continue
        _add_unit(units, "database", _DATABASE_USAGE, row)
        if row["Product Family"] != "Database Instance":
            continue
        operation = row["operation"].removeprefix("CreateDBInstance:")
        usage = _usage(row).split(":")[0]
        if usage == "UnusedBox":  # a capacity reservation that nothing runs in
            continue
        if usage not in _DEPLOYMENT:
            raise BuildError("a database has an unexpected usage type")
        if operation not in DATABASE_OPERATIONS:
            gaps[prices._safe(f"databases operation {operation}")] = "engine or licence not covered"
        elif row.get("Unbundled Licensing") == "TRUE":
            # The SQL Server and Windows licences are billed on top, per vCPU.
            gaps[prices._safe(f"databases {row['Instance Type']} {operation}")] = (
                "licence is billed separately"
            )
        elif operation in _SQL_SERVER and "Unbundled Licensing" not in row:
            gaps[prices._safe(f"databases {row['Instance Type']} {operation}")] = (
                "licence billing is not stated"
            )
        else:
            _add_hourly(table, (row["Instance Type"], f"{operation} {_DEPLOYMENT[usage]}"), row)


def _read_buckets(rows: Iterable[Row], region: str, units: _Units) -> None:
    for row in rows:
        # A row with an operation is a special case, such as the overhead of an archived object.
        in_region = row["Region Code"] == region and row["Location Type"] == "AWS Region"
        if in_region and not row["operation"]:
            _add_unit(units, "bucket", _BUCKET_USAGE, row)


def _read_service(
    offer: str, rows: Iterable[Row], region: str, units: _Units, gaps: dict[str, str]
) -> None:
    group, known = _SERVICE_USAGE[offer]
    usages = {usage for usage, _ in known}
    seen: set[tuple[str, str]] = set()
    uncovered: set[str] = set()
    for row in rows:
        usage, operation = _usage(row), row["operation"]
        if (
            row["Region Code"] != region
            or row["Location Type"] != "AWS Region"
            or row["TermType"] != "OnDemand"
            or usage not in usages
        ):
            continue
        if (usage, operation) in known:
            seen.add((usage, operation))
            _add_unit(units, group, {usage: known[usage, operation]}, row)
        else:  # such as a new kind of load balancer, which the usage type alone would hide
            uncovered.add(usage)
            gaps[prices._safe(f"{group} {usage} {operation}")] = "operation not covered"
    found = {known[key][0] for key in seen}
    for (usage, operation), (item, _) in known.items():
        incomplete = (usage, operation) not in seen and not usage.endswith("-SmallFiles")
        if incomplete if item in found else usage in uncovered:
            # Listed, but not usable: "no single price", never "not in price list" (not sold).
            units.tiers[group, item].clear()


def _read_transfer(rows: Iterable[Row], region: str, units: _Units) -> None:
    for row in rows:
        if row["From Region Code"] != region or row["From Location Type"] != "AWS Region":
            continue
        usage, kind = _usage(row), row["Transfer Type"]
        if kind == "AWS Outbound" and usage == "DataTransfer-Out-Bytes":
            _add_unit(units, "transfer", {usage: ("internet", {"GB"})}, row)
        elif (
            kind == "IntraRegion"
            and usage == "DataTransfer-Regional-Bytes"
            and row["To Region Code"] == region
        ):
            _add_unit(units, "transfer", {usage: ("zones", {"GB"})}, row)
        elif (
            kind == "InterRegion Outbound"
            and row["To Location Type"] == "AWS Region"
            and row["To Region Code"] in REGION_NAMES
            and usage.endswith("-AWS-Out-Bytes")  # not "-MultipathResilience-Out-Bytes"
        ):
            _add_unit(units, "transfer", {usage: (row["To Region Code"], {"GB"})}, row)


def build_document(
    files: Mapping[str, Iterable[Row]],
    *,
    region: str,
    versions: Mapping[str, str],
    now: datetime,
) -> dict[str, Any]:
    """Turn the rows of the offers into a sealed document that the production loader accepts."""
    ec2, databases, units = _Table(EC2_COLUMNS), _Table(DATABASE_COLUMNS), _Units()
    gaps: dict[str, str] = {}
    skus = _read_ec2(files["AmazonEC2"], region, ec2, units)
    for name in _read_savings_plans(files["SavingsPlans"], region, skus, ec2):
        gaps[prices._safe(f"ec2 {name} on demand")] = "Savings Plans rates but no on-demand price"
    _read_databases(files["AmazonRDS"], region, databases, units, gaps)
    _read_buckets(files["AmazonS3"], region, units)
    _read_buckets(files["AmazonS3GlacierDeepArchive"], region, units)
    _read_transfer(files["AWSDataTransfer"], region, units)
    for offer in _SERVICE_USAGE:
        _read_service(offer, files[offer], region, units, gaps)
    body = {
        "schema_version": SCHEMA_VERSION,
        "source": AWS_PRICE_LIST_SOURCE,
        "region": region,
        "currency": "USD",
        "generated_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "price_list_version": versions["AmazonEC2"],
        "offer_versions": {o: v for o, v in versions.items() if o != "AmazonEC2"},
        "columns": {"ec2": list(EC2_COLUMNS), "databases": list(DATABASE_COLUMNS)},
        "ec2": ec2.finish("ec2", gaps),
        "databases": databases.finish("databases", gaps),
        "units": units.finish(region, gaps),
    }
    body["coverage_gaps"] = [{"item": i, "reason": r} for i, r in sorted(gaps.items())]
    document = seal(body)
    parse_service_prices(document, now=now)  # the production loader must accept what we wrote
    return document


def fetch_and_build(
    region: str, versions: Mapping[str, str], output: Path, work_dir: Path | None
) -> str:
    """Build and write one Region. Returns a line about it."""

    def rows(offer: str) -> Iterator[Row]:
        base, code, columns = _OFFERS[offer]
        target = work / f"{offer}.csv"
        path = f"{base}/{versions[offer]}/{region}/index.csv"
        prices._download(path, target, prices.MAX_PRICE_FILE_BYTES)
        yield from prices.read_rows(target, version=versions[offer], offer=code, columns=columns)
        target.unlink()

    with tempfile.TemporaryDirectory(prefix=f"service-prices-{region}-", dir=work_dir) as name:
        work = Path(name)
        document = build_document(
            {offer: rows(offer) for offer in _OFFERS},
            region=region,
            versions=versions,
            now=datetime.now(UTC),
        )
    prices.write_snapshot(document, output, load_service_prices)
    return (
        f"{region}: {len(document['ec2'])} instance types, {len(document['databases'])} database "
        f"classes, {len(document['coverage_gaps'])} coverage gaps, {output.stat().st_size} bytes"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--region", action="append", help="only this Region (repeatable)")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--work-dir", type=Path, help="where the temporary directories are made")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="service-prices-", dir=args.work_dir) as name:
        try:
            versions = {o: prices.fetch_versions(Path(name), _OFFERS[o][0]) for o in _OFFERS}
        except BuildError as error:
            print(f"ERROR: {error}; nothing was written.", file=sys.stderr)
            return 1
    args.output_dir.mkdir(parents=True, exist_ok=True)
    wanted = sorted(set(args.region or REGION_NAMES))
    failed: dict[str, str] = {}
    with ProcessPoolExecutor(WORKERS) as pool:
        jobs = {}
        for region in wanted:
            if region not in REGION_NAMES or any(region not in v for v in versions.values()):
                failed[region] = "not in the price list of every service"
                continue
            chosen = {offer: found[region] for offer, found in versions.items()}
            output = args.output_dir / f"{region}.json"
            jobs[pool.submit(fetch_and_build, region, chosen, output, args.work_dir)] = region
        for job in as_completed(jobs):
            try:
                print(job.result(), flush=True)
            except BuildError as error:
                failed[jobs[job]] = str(error)
            except SnapshotRefusedError:
                failed[jobs[job]] = "the file failed its own verification"

    print(f"Wrote {len(wanted) - len(failed)} of {len(wanted)} files.")
    for region, reason in sorted(failed.items()):
        print(f"NOT WRITTEN {region}: {reason}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
