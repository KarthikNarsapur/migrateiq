"""Prices of the AWS services that a customer already runs, from a sealed file for one Region.

The files (`service_prices/<region>.json`) are produced by `scripts/build_service_prices.py` from
AWS's public price list, and are sealed, dated and refused exactly like the price snapshots (see
price_snapshot.py). What they hold, the units and the known gaps: docs/aws-service-prices.md.

Every lookup returns None when the file has no price. None is never zero: a caller must show the
item as not priced.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from pathlib import Path
from typing import Any, Final

from migrateiq.core.price_snapshot import (
    LOAD_TOKEN,
    SnapshotRefusedError,
    VerifiedSnapshot,
    read_document,
    refusing,
    verify_envelope,
)
from migrateiq.core.pricing import Architecture
from migrateiq.core.regions import REGION_NAMES


class Plan(StrEnum):
    COMPUTE = "compute"
    INSTANCE = "instance"


class Payment(StrEnum):
    NO_UPFRONT = "no"
    PARTIAL_UPFRONT = "partial"
    ALL_UPFRONT = "all"


class Deployment(StrEnum):
    SINGLE_AZ = "single"
    MULTI_AZ = "multi"
    CLUSTER = "cluster"  # Multi-AZ DB cluster with two readable standbys
    IO_OPTIMIZED = "io_optimized"  # Aurora I/O-Optimized


class NoCharge(StrEnum):
    """Why an item has no price of its own. Unlike None, this is not a missing price."""

    IO_INCLUDED = "Aurora I/O-Optimized has no charge per I/O"


# EC2 UsageOperation of the images without extra software, and the price list's name for it.
EC2_OPERATIONS: Final = {
    "RunInstances": "Linux",
    "RunInstances:0002": "Windows",
    "RunInstances:0010": "RHEL",
    "RunInstances:000g": "SUSE",
}

# A row is one string of prices in this order, separated by spaces, with "-" for no price.
_RESERVED_COLUMNS = tuple(
    f"reserved {years} {column}"
    for years in (1, 3)
    for column in ("no hourly", "partial upfront", "partial hourly", "all upfront")
)
EC2_COLUMNS: Final = (
    "on_demand",
    *(f"{plan} {years} {payment}" for plan in Plan for years in (1, 3) for payment in Payment),
    *_RESERVED_COLUMNS,
)
DATABASE_COLUMNS: Final = ("on_demand", *_RESERVED_COLUMNS)

# The RDS operation code of an engine, for engines whose licence changes nothing or is a choice.
_ONE_LICENCE = {
    "mysql": "0002",
    "postgres": "0014",
    "aurora-mysql": "0016",
    "mariadb": "0018",
    "aurora-postgresql": "0021",
}
_BY_LICENCE = {
    ("oracle-ee", "bring-your-own-license"): "0005",
    ("oracle-ee-cdb", "bring-your-own-license"): "0005",
    ("oracle-se2", "bring-your-own-license"): "0019",
    ("oracle-se2-cdb", "bring-your-own-license"): "0019",
    ("oracle-se2", "license-included"): "0020",
    ("oracle-se2-cdb", "license-included"): "0020",
    ("sqlserver-ex", "license-included"): "0010",
    ("sqlserver-web", "license-included"): "0011",
    ("sqlserver-se", "license-included"): "0012",
    ("sqlserver-ee", "license-included"): "0015",
    ("db2-se", "bring-your-own-license"): "0028",
    ("db2-ae", "bring-your-own-license"): "0029",
}
DATABASE_OPERATIONS: Final = frozenset({*_ONE_LICENCE.values(), *_BY_LICENCE.values()})
_ENGINES = {*_ONE_LICENCE, *(engine for engine, _ in _BY_LICENCE)}

# CloudWatch StorageType to S3 usage type. Overheads are charged at the class named here.
S3_USAGE: Final = {
    "StandardStorage": "TimedStorage-ByteHrs",
    "IntelligentTieringFAStorage": "TimedStorage-INT-FA-ByteHrs",
    "IntelligentTieringIAStorage": "TimedStorage-INT-IA-ByteHrs",
    "IntelligentTieringAIAStorage": "TimedStorage-INT-AIA-ByteHrs",
    "IntelligentTieringAAStorage": "TimedStorage-INT-AA-ByteHrs",
    "IntelligentTieringDAAStorage": "TimedStorage-INT-DAA-ByteHrs",
    "StandardIAStorage": "TimedStorage-SIA-ByteHrs",
    "StandardIASizeOverhead": "TimedStorage-SIA-SmObjects",
    "OneZoneIAStorage": "TimedStorage-ZIA-ByteHrs",
    "OneZoneIASizeOverhead": "TimedStorage-ZIA-SmObjects",
    "ReducedRedundancyStorage": "TimedStorage-RRS-ByteHrs",
    "GlacierInstantRetrievalStorage": "TimedStorage-GIR-ByteHrs",
    "GlacierIRSizeOverhead": "TimedStorage-GIR-SmObjects",
    "GlacierStorage": "TimedStorage-GlacierByteHrs",
    "GlacierStagingStorage": "TimedStorage-GlacierStaging",
    "GlacierObjectOverhead": "TimedStorage-GlacierByteHrs",
    "GlacierS3ObjectOverhead": "TimedStorage-ByteHrs",
    "DeepArchiveStorage": "TimedStorage-GDA-ByteHrs",
    "DeepArchiveStagingStorage": "TimedStorage-GDA-Staging",
    "DeepArchiveObjectOverhead": "TimedStorage-GDA-ByteHrs",
    "DeepArchiveS3ObjectOverhead": "TimedStorage-ByteHrs",
    "ExpressOneZone": "TimedStorage-XZ-ByteHrs",
}

_VOLUME_ITEMS = (
    "gp2_gb_month",
    "gp3_gb_month",
    "gp3_iops_month",
    "gp3_mibps_month",
    "io1_gb_month",
    "io1_iops_month",
    "io2_gb_month",
    "io2_iops_month",
    "standard_gb_month",
)
_LOAD_BALANCERS = ("application", "network", "gateway")  # those with capacity units
# Every item with a price per unit. The builder lists an absent one as a gap.
ITEMS: Final[Mapping[str, frozenset[str]]] = {
    "disk": frozenset(
        {
            *_VOLUME_ITEMS,
            "st1_gb_month",
            "sc1_gb_month",
            "standard_io",
            "snapshot_gb_month",
            "snapshot_archive_gb_month",
        }
    ),
    "database": frozenset(
        {
            *(f"{d} {i}" for d in ("single", "multi", "mirror", "cluster") for i in _VOLUME_ITEMS),
            "backup_gb_month",
            "aurora backup_gb_month",
            "aurora storage_gb_month",
            "aurora io",
            "aurora io_optimized_storage_gb_month",
            "aurora serverless_v2_acu_hour",
            "aurora io_optimized_serverless_v2_acu_hour",
        }
    )
    - {"cluster gp2_gb_month", "cluster standard_gb_month"},  # not in the price list
    "bucket": frozenset(S3_USAGE.values()),
    "transfer": frozenset({"internet", "zones", *REGION_NAMES}),
    "load_balancer": frozenset(
        {
            *(f"{kind}_{i}" for kind in _LOAD_BALANCERS for i in ("hour", "lcu_hour")),
            "classic_hour",
            "classic_gb",
        }
    ),
    "nat_gateway": frozenset({"hour", "gb", "regional_hour", "regional_gb"}),
    "public_address": frozenset({"in_use_hour", "idle_hour"}),
    "file_system": frozenset(
        {
            "standard_gb_month",
            "one_zone_gb_month",
            "ia_gb_month",  # Bursting or Provisioned throughput
            "ia_elastic_gb_month",  # Elastic throughput
            "one_zone_ia_gb_month",
            "archive_gb_month",
            "provisioned_mibps_month",
            "elastic_read_gb",
            "elastic_write_gb",
            "ia_access_gb",
            "archive_access_gb",
        }
    ),
}

# The prefix of a usage type ("APS3-", "EU-") varies by Region. In us-east-1 most have none, so the
# trust store of a load balancer ("TS-LoadBalancerUsage") must not be read as a load balancer.
USAGE_PREFIX: Final = re.compile(r"^(?!TS-)[A-Z0-9]+-(?=[A-Z])", re.ASCII)

# (Cost Explorer's service, usage type without USAGE_PREFIX) to (group, items) of ITEMS, for
# `unit_price`. More than one item means that the usage type does not tell which one it is: the kind
# of load balancer, or a read from a write. The items are NOT ALL it can be where coverage_gaps has
# "operation not covered" for the usage type (Envoy load balancers, which cost more): the highest
# of them is then no upper limit, so do not say "at most".
# NOT YET CONFIRMED ON A REAL BILL: the service names, the service each usage type is under, and
# the billed units (such as MiBps-hours or MiBps-months). Before using a price, compare the billed
# amount for one unit with the list price of the Region it was billed in.
# A name that is not here must stay unknown, never guessed.
_EC2_OTHER = "EC2 - Other"
_ELB = "Amazon Elastic Load Balancing"
_VPC = "Amazon Virtual Private Cloud"
_EFS = "Amazon Elastic File System"
BILLED_ITEMS: Final[Mapping[tuple[str, str], tuple[str, tuple[str, ...]]]] = {
    (_ELB, "LoadBalancerUsage"): (
        "load_balancer",
        (*(f"{kind}_hour" for kind in _LOAD_BALANCERS), "classic_hour"),
    ),
    (_ELB, "LCUUsage"): ("load_balancer", tuple(f"{kind}_lcu_hour" for kind in _LOAD_BALANCERS)),
    (_ELB, "DataProcessing-Bytes"): ("load_balancer", ("classic_gb",)),
    (_EC2_OTHER, "NatGateway-Hours"): ("nat_gateway", ("hour",)),
    (_EC2_OTHER, "NatGateway-Bytes"): ("nat_gateway", ("gb",)),
    (_EC2_OTHER, "RegionalNatGateway-Hours"): ("nat_gateway", ("regional_hour",)),
    (_EC2_OTHER, "RegionalNatGateway-Bytes"): ("nat_gateway", ("regional_gb",)),
    (_EC2_OTHER, "EBS:SnapshotUsage"): ("disk", ("snapshot_gb_month",)),
    (_EC2_OTHER, "EBS:SnapshotArchiveStorage"): ("disk", ("snapshot_archive_gb_month",)),
    **{
        (service, usage): ("transfer", (item,))
        for service in (_EC2_OTHER, _ELB)
        for usage, item in (
            ("DataTransfer-Regional-Bytes", "zones"),
            ("DataTransfer-Out-Bytes", "internet"),
        )
    },
    (_VPC, "PublicIPv4:InUseAddress"): ("public_address", ("in_use_hour",)),
    (_VPC, "PublicIPv4:IdleAddress"): ("public_address", ("idle_hour",)),
    (_EFS, "TimedStorage-ByteHrs"): ("file_system", ("standard_gb_month",)),
    (_EFS, "TimedStorage-Z-ByteHrs"): ("file_system", ("one_zone_gb_month",)),
    (_EFS, "IATimedStorage-ByteHrs"): ("file_system", ("ia_gb_month",)),
    (_EFS, "IATimedStorage-SmallFiles"): ("file_system", ("ia_gb_month",)),
    (_EFS, "IATimedStorage-ET-ByteHrs"): ("file_system", ("ia_elastic_gb_month",)),
    (_EFS, "IATimedStorage-ET-SmallFiles"): ("file_system", ("ia_elastic_gb_month",)),
    (_EFS, "IATimedStorage-Z-ByteHrs"): ("file_system", ("one_zone_ia_gb_month",)),
    (_EFS, "IATimedStorage-Z-SmallFiles"): ("file_system", ("one_zone_ia_gb_month",)),
    (_EFS, "ArchiveTimedStorage-ByteHrs"): ("file_system", ("archive_gb_month",)),
    (_EFS, "ArchiveTimedStorage-SmallFiles"): ("file_system", ("archive_gb_month",)),
    (_EFS, "ProvisionedTP-MiBpsHrs"): ("file_system", ("provisioned_mibps_month",)),
    (_EFS, "ETDataAccess-Bytes"): ("file_system", ("elastic_read_gb", "elastic_write_gb")),
    (_EFS, "IADataAccess-Bytes"): ("file_system", ("ia_access_gb",)),
    (_EFS, "ArchiveDataAccess-Bytes"): ("file_system", ("archive_access_gb",)),
}

_BODY_KEYS = {"region", "currency", "columns", "offer_versions", "ec2", "databases", "units"}
# More than zero: a zero in the price list means "not sold like this", never "free".
_PRICE_TEXT = r"(?=[0-9.]*[1-9])[0-9]{1,9}(?:\.[0-9]{1,10})?"
_PRICE = re.compile(_PRICE_TEXT, re.ASCII)
# vCPU, memory in GiB, architecture, current generation. "-" is a value AWS does not state.
SIZE_KEY: Final = "size"
_SIZE = re.compile(
    rf"(?:-|[1-9][0-9]{{0,3}}) (?:-|{_PRICE_TEXT}) (?:-|{'|'.join(Architecture)}) (?:-|yes|no)",
    re.ASCII,
)
_START = re.compile(r"0|[1-9][0-9]{0,11}", re.ASCII)
_EC2_TYPE = re.compile(r"[a-z0-9\-]{1,24}\.[a-z0-9\-]{1,24}", re.ASCII)
_DATABASE_CLASS = re.compile(r"db(?:\.[a-z0-9\-]{1,24}){2,4}", re.ASCII)
_OFFER_VERSION = re.compile(r"[0-9]{14}", re.ASCII)
_OFFERS = {
    "AmazonRDS",
    "AmazonS3",
    "AmazonS3GlacierDeepArchive",
    "AWSDataTransfer",
    "SavingsPlans",
    "AWSELB",
    "AmazonVPC",
    "AmazonEFS",
}
_EC2_KEYS = frozenset(EC2_OPERATIONS)
_DATABASE_KEYS = frozenset(f"{o} {d}" for o in DATABASE_OPERATIONS for d in Deployment)


@dataclass(frozen=True, slots=True)
class Size:
    """What an instance type or database class is. None is a value that AWS does not state."""

    vcpu: int | None
    memory_gib: Decimal | None
    architecture: Architecture | None
    current_generation: bool | None


@dataclass(frozen=True, slots=True)
class Reserved:
    """A standard Reserved Instance: one payment for the whole term, and a price per hour."""

    upfront: Decimal
    hourly: Decimal


@dataclass(frozen=True, slots=True)
class TieredPrice:
    """A price per unit and month. `steps` are (first unit, price), starting at 0."""

    steps: tuple[tuple[Decimal, Decimal], ...]

    def cost(self, quantity: Decimal) -> Decimal:
        """The cost of `quantity` units in one month, each tier at its own price."""
        if not quantity.is_finite() or quantity < 0:
            raise ValueError("quantity must be zero or more")
        ends = [start for start, _ in self.steps[1:]] + [quantity]
        return sum(
            (
                max(min(quantity, end) - start, Decimal(0)) * price
                for (start, price), end in zip(self.steps, ends, strict=True)
            ),
            Decimal(0),
        )


type _Rows = Mapping[str, Mapping[str, str]]


class ServicePrices(VerifiedSnapshot):
    """Construct it only through `load_service_prices`."""

    __slots__ = ("_database_sizes", "_databases", "_ec2", "_ec2_sizes", "_units")

    def __init__(self, token: object, **fields: Any) -> None:
        super().__init__(token, **fields)
        self._ec2: _Rows
        self._ec2_sizes: Mapping[str, Size]
        self._ec2, self._ec2_sizes = fields["ec2"]
        self._databases: _Rows
        self._database_sizes: Mapping[str, Size]
        self._databases, self._database_sizes = fields["databases"]
        self._units: Mapping[str, Mapping[str, TieredPrice]] = fields["units"]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("the service prices cannot be subclassed")

    # -- EC2, by instance type and UsageOperation, USD per hour -------------

    def ec2_size(self, instance_type: str) -> Size | None:
        return self._ec2_sizes.get(instance_type)

    def ec2_types(self) -> tuple[str, ...]:
        return tuple(sorted(self._ec2))

    def ec2_on_demand(self, instance_type: str, operation: str) -> Decimal | None:
        return _cell(self._ec2, instance_type, operation, EC2_COLUMNS, "on_demand")

    def ec2_savings_plan(
        self, instance_type: str, operation: str, plan: Plan, years: int, payment: Payment
    ) -> Decimal | None:
        """The rate per hour that uses up the commitment, whatever was paid upfront."""
        column = f"{plan} {years} {payment}"
        return _cell(self._ec2, instance_type, operation, EC2_COLUMNS, column)

    def ec2_reserved(
        self, instance_type: str, operation: str, years: int, payment: Payment
    ) -> Reserved | None:
        return _reserved(self._ec2, instance_type, operation, EC2_COLUMNS, years, payment)

    # -- RDS and Aurora, by class, engine and licence as RDS names them -----

    def database_size(self, db_class: str) -> Size | None:
        """The size of one server of the class, whatever the deployment."""
        return self._database_sizes.get(db_class)

    def database_classes(self) -> tuple[str, ...]:
        return tuple(sorted(self._databases))

    def database_on_demand(
        self, db_class: str, engine: str, licence: str | None, deployment: Deployment
    ) -> Decimal | None:
        """USD per hour. For Multi-AZ it covers all the servers; Aurora is priced per instance,
        and a Multi-AZ DB cluster as a whole."""
        key = _database_key(engine, licence, deployment)
        return _cell(self._databases, db_class, key, DATABASE_COLUMNS, "on_demand")

    def database_reserved(
        self,
        db_class: str,
        engine: str,
        licence: str | None,
        deployment: Deployment,
        years: int,
        payment: Payment,
    ) -> Reserved | None:
        key = _database_key(engine, licence, deployment)
        return _reserved(self._databases, db_class, key, DATABASE_COLUMNS, years, payment)

    def database_storage(
        self, engine: str, deployment: Deployment, item: str
    ) -> TieredPrice | NoCharge | None:
        """`item` is one of ITEMS["database"] without its first word. Multi-AZ covers all copies.

        Aurora I/O-Optimized has its own storage and ACU prices, and never falls back to Standard.
        """
        if engine not in _ENGINES:
            return None
        if engine.startswith("aurora-"):
            if deployment is Deployment.IO_OPTIMIZED and item != "backup_gb_month":
                if item == "io":
                    return NoCharge.IO_INCLUDED
                item = f"io_optimized_{item.removeprefix('io_optimized_')}"
            return self._units["database"].get(f"aurora {item}")
        if item == "backup_gb_month":
            return self._units["database"].get(item)
        mirrored = engine.startswith("sqlserver-") and deployment is Deployment.MULTI_AZ
        return self._units["database"].get(f"{'mirror' if mirrored else deployment} {item}")

    # -- Prices per unit ----------------------------------------------------

    def disk(self, item: str) -> TieredPrice | None:
        """`item` is one of ITEMS["disk"]. The io2 tiers apply to each volume on its own."""
        return self._units["disk"].get(item)

    def bucket_storage(self, storage_type: str) -> TieredPrice | None:
        """Per GB-month, by CloudWatch StorageType. Tiers count the account's total per Region."""
        return self._units["bucket"].get(S3_USAGE.get(storage_type, ""))

    def internet_out(self) -> TieredPrice | None:
        """Per GB. AWS's free 100 GB per account and month is not taken off."""
        return self._units["transfer"].get("internet")

    def region_out(self, target_region: str) -> TieredPrice | None:
        """Per GB sent from this Region to another one."""
        return self.unit_price("transfer", target_region) if target_region in REGION_NAMES else None

    def unit_price(self, group: str, item: str) -> TieredPrice | None:
        """The price of an item of ITEMS, such as one that BILLED_ITEMS names."""
        return self._units[group].get(item)


def _cell(
    rows: _Rows, name: str, key: str | None, columns: tuple[str, ...], column: str
) -> Decimal | None:
    position = columns.index(column)  # a term that AWS does not sell is a ValueError
    row = rows.get(name, {}).get(key or "")
    value = "-" if row is None else row.split(" ")[position]
    return None if value == "-" else Decimal(value)


def _reserved(
    rows: _Rows,
    name: str,
    key: str | None,
    columns: tuple[str, ...],
    years: int,
    payment: Payment,
) -> Reserved | None:
    def part(kind: str) -> Decimal | None:
        return _cell(rows, name, key, columns, f"reserved {years} {payment} {kind}")

    upfront = Decimal(0) if payment is Payment.NO_UPFRONT else part("upfront")
    hourly = Decimal(0) if payment is Payment.ALL_UPFRONT else part("hourly")
    return None if upfront is None or hourly is None else Reserved(upfront, hourly)


def _database_key(engine: str, licence: str | None, deployment: Deployment) -> str | None:
    operation = _ONE_LICENCE.get(engine) or _BY_LICENCE.get((engine, licence or ""))
    return f"{operation} {deployment}" if operation else None


def _parse_rows(
    value: object, name: re.Pattern[str], keys: frozenset[str], columns: tuple[str, ...]
) -> tuple[_Rows, Mapping[str, Size]]:
    # The first column, on demand, is always there.
    row_pattern = re.compile(
        rf"{_PRICE_TEXT}(?: (?:-|{_PRICE_TEXT})){{{len(columns) - 1}}}", re.ASCII
    )
    if not isinstance(value, dict) or not value:
        raise SnapshotRefusedError("service prices have no rows")
    found: dict[str, Mapping[str, str]] = {}
    sizes: dict[str, Size] = {}
    for entry, cells in value.items():
        if not name.fullmatch(entry) or not isinstance(cells, dict) or len(cells) < 2:
            raise SnapshotRefusedError("service prices have a malformed entry")
        # Kept apart from the prices, so that no key can read a size as a price.
        rows = {key: row for key, row in cells.items() if key != SIZE_KEY}
        found[entry], sizes[entry] = rows, _parse_size(cells[SIZE_KEY])
        if not rows.keys() <= keys or not all(map(row_pattern.fullmatch, rows.values())):
            raise SnapshotRefusedError("service prices have a malformed row")
    return found, sizes


def _parse_size(value: str) -> Size:
    if not _SIZE.fullmatch(value):
        raise SnapshotRefusedError("service prices have a malformed size")
    vcpu, memory, architecture, current = value.split(" ")
    return Size(
        vcpu=None if vcpu == "-" else int(vcpu),
        memory_gib=None if memory == "-" else Decimal(memory),
        architecture=None if architecture == "-" else Architecture(architecture),
        current_generation=None if current == "-" else current == "yes",
    )


def _parse_tiers(value: object) -> TieredPrice:
    if not isinstance(value, list) or not value:
        raise SnapshotRefusedError("service prices have a malformed tier")
    for start, price in value:
        if not _START.fullmatch(start) or not _PRICE.fullmatch(price):
            raise SnapshotRefusedError("service prices have a malformed tier")
    steps = tuple((Decimal(start), Decimal(price)) for start, price in value)
    if steps[0][0] != 0 or any(a[0] >= b[0] for a, b in pairwise(steps)):
        raise SnapshotRefusedError("service prices have tiers out of order")
    return TieredPrice(steps)


def _parse(raw: object, now: datetime | None) -> ServicePrices:
    document, envelope = verify_envelope(raw, _BODY_KEYS, now)
    versions = document["offer_versions"]
    if (
        document["region"] not in REGION_NAMES
        or document["currency"] != "USD"
        or document["columns"] != {"ec2": list(EC2_COLUMNS), "databases": list(DATABASE_COLUMNS)}
        or versions.keys() != _OFFERS
        or not all(map(_OFFER_VERSION.fullmatch, versions.values()))
        or document["units"].keys() != ITEMS.keys()
    ):
        raise SnapshotRefusedError("service prices are not in the expected format")
    units = {}
    for group, items in document["units"].items():
        if not items.keys() <= ITEMS[group]:
            raise SnapshotRefusedError("service prices have an unknown item")
        units[group] = {item: _parse_tiers(tiers) for item, tiers in items.items()}
    return ServicePrices(
        LOAD_TOKEN,
        region=document["region"],
        ec2=_parse_rows(document["ec2"], _EC2_TYPE, _EC2_KEYS, EC2_COLUMNS),
        databases=_parse_rows(
            document["databases"], _DATABASE_CLASS, _DATABASE_KEYS, DATABASE_COLUMNS
        ),
        units=units,
        **envelope,
    )


def parse_service_prices(document: object, *, now: datetime | None = None) -> ServicePrices:
    """Verify and parse a document. Every failure is a SnapshotRefusedError."""
    return refusing(_parse, document, now)


def load_service_prices(path: Path | str, *, now: datetime | None = None) -> ServicePrices:
    """Read, verify and age-check the file at `path`."""
    return parse_service_prices(read_document(path), now=now)
