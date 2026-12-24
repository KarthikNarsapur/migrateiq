"""A made-up AWS account, its bill and a small price file, for the tests of the calculation core.

Cost Explorer's own names here are the ones we expect. No real file has confirmed them yet.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from migrateiq.core.aws_inventory import (
    AwsInventory,
    AwsServer,
    Bucket,
    BucketStorage,
    Commitment,
    Cost,
    CostLine,
    Database,
    Disk,
    RegionStatus,
    ServerPayment,
    Usage,
)
from migrateiq.core.price_snapshot import seal
from migrateiq.core.service_prices import (
    DATABASE_COLUMNS,
    EC2_COLUMNS,
    ServicePrices,
    parse_service_prices,
)

D = Decimal
REGION = "ap-south-1"
EC2 = "Amazon Elastic Compute Cloud - Compute"
OTHER = "EC2 - Other"
RDS = "Amazon Relational Database Service"
S3 = "Amazon Simple Storage Service"
ON_DEMAND = "On Demand Instances"
RESERVED = "Standard Reserved Instances"
PLANS = "Savings Plans"
MONTH = D(720)  # November
BEFORE = datetime(2026, 1, 5, tzinfo=UTC)
AFTER = datetime(2026, 12, 10, tzinfo=UTC)
GIB = 2**30


def row(columns: tuple[str, ...], on_demand: str, **others: str) -> str:
    named = {name.replace(" ", "_"): name for name in columns}
    prices = {named[name]: price for name, price in others.items()}
    return " ".join([on_demand, *(prices.get(name, "-") for name in columns[1:])])


def ec2(size: str, on_demand: str, plan: str = "-", plan3: str = "-", **extra: str) -> Any:
    linux = row(EC2_COLUMNS, on_demand, compute_1_no=plan, compute_3_no=plan3, instance_3_all=plan3)
    return {"size": size, "RunInstances": linux, **extra}


def rds(size: str, single: str, multi: str = "0.9", postgres: str = "0.9", **reserved: str) -> Any:
    return {
        "size": size,
        "0002 single": row(DATABASE_COLUMNS, single, **reserved),
        "0002 multi": row(DATABASE_COLUMNS, multi),
        "0014 single": row(DATABASE_COLUMNS, postgres),
    }


def flat(price: str) -> list[list[str]]:
    return [["0", price]]


WINDOWS = "RunInstances:0002"
DOCUMENT: dict[str, Any] = {
    "ec2": {
        "t2.medium": ec2("2 4 x86_64 yes", "0.05", "0.035", "0.025"),
        "t3.medium": ec2(
            "2 4 x86_64 yes",
            "0.04",
            "0.03",
            "0.02",
            **{WINDOWS: row(EC2_COLUMNS, "0.06", compute_1_no="0.053", instance_3_all="0.045")},
        ),
        "t4g.medium": ec2("2 4 arm64 yes", "0.03", "0.02", "0.015"),
        "m4.xlarge": ec2("4 16 x86_64 yes", "0.21", "0.15", "0.1"),
        "m5.xlarge": ec2(
            "4 16 x86_64 yes",
            "0.2",
            "0.14",
            "0.1",
            **{WINDOWS: row(EC2_COLUMNS, "0.4", compute_1_no="0.34", instance_3_all="0.3")},
        ),
        "m7a.xlarge": ec2("4 16 x86_64 yes", "0.22", "0.16", "0.11"),
        # AWS rounds each plan price, so the discount differs a little between the sizes.
        "m5.4xlarge": ec2("16 64 x86_64 yes", "0.8", "0.565", "0.4"),
        "m5.large": ec2("2 8 x86_64 yes", "0.1", "0.07", "0.05"),
        "m5d.xlarge": ec2("4 16 x86_64 yes", "0.24", "0.17", "0.12"),
        "r5.large": ec2("2 16 x86_64 yes", "0.13", "0.09", "0.06"),
        "m6g.xlarge": ec2("4 16 arm64 yes", "0.16", "0.11", "0.08"),
        "r6g.large": ec2("2 16 arm64 yes", "0.1", "0.07", "0.05"),
        "c4.large": ec2("2 3.75 x86_64 yes", "0.01"),  # cheap, but old
        "m6i.xlarge": ec2("4 16 x86_64 no", "0.01"),  # cheap, but marked as old by AWS
        "m7i-flex.xlarge": ec2("4 16 x86_64 yes", "0.01"),  # cheap, but slower for long loads
        # Red Hat, where the plan costs more than on demand.
        "c5.large": {
            "size": "2 4 x86_64 yes",
            "RunInstances:0010": row(EC2_COLUMNS, "0.1", compute_1_no="0.12", compute_3_no="0.11"),
        },
    },
    "databases": {
        "db.m4.xlarge": rds("4 16 x86_64 yes", "0.5", "1", "0.6"),
        "db.m5.xlarge": rds("4 16 x86_64 yes", "0.4", "0.8", "0.5"),
        "db.r5.large": rds(
            "2 16 x86_64 yes",
            "0.25",
            "0.5",
            "0.3",
            reserved_1_no_hourly="0.2",
            reserved_3_partial_upfront="1800",  # 50 a month
            reserved_3_partial_hourly="0.1",
        ),
        # Reserved for more than on demand, as for some SQL Server classes.
        "db.r5.xlarge": rds("4 32 x86_64 yes", "0.9", reserved_1_no_hourly="0.95"),
        "db.r6g.large": rds("2 16 arm64 yes", "0.2", "0.4", "0.25"),
    },
    "units": {
        "disk": {
            "gp2_gb_month": flat("0.1"),
            "gp3_gb_month": flat("0.08"),
            "gp3_iops_month": flat("0.005"),
            "gp3_mibps_month": flat("0.04"),
            "io1_gb_month": flat("0.12"),
        },
        "database": {"single gp3_gb_month": flat("0.13"), "aurora storage_gb_month": flat("0.11")},
        "bucket": {
            "TimedStorage-ByteHrs": [["0", "0.025"], ["1000", "0.02"]],
            "TimedStorage-SIA-ByteHrs": flat("0.0125"),
        },
        "transfer": {},
        "load_balancer": {},
        "nat_gateway": {},
        "public_address": {},
        "file_system": {},
    },
}


def price_file(
    region: str = REGION, m8i: str = "0.3", document: dict[str, Any] = DOCUMENT
) -> ServicePrices:
    """`m8i` is the price of m8i.xlarge."""
    types = {**document["ec2"], "m8i.xlarge": ec2("4 16 x86_64 yes", m8i)}
    now = datetime.now(UTC)
    offers = ("AWSDataTransfer", "AWSELB", "AmazonEFS", "AmazonRDS", "AmazonS3", "AmazonVPC")
    return parse_service_prices(
        seal(
            {
                "schema_version": 1,
                "source": "aws-price-list",
                "price_list_version": "20261201000000",
                "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "coverage_gaps": [],
                "region": region,
                "currency": "USD",
                "columns": {"ec2": list(EC2_COLUMNS), "databases": list(DATABASE_COLUMNS)},
                "offer_versions": dict.fromkeys(
                    (*offers, "AmazonS3GlacierDeepArchive", "SavingsPlans"), "20261201000000"
                ),
                **document,
                "ec2": types,
            }
        ),
        now=now,
    )


PRICES: Mapping[str, ServicePrices] = {REGION: price_file()}


def cpu(p95: float = 90, average: float = 10, maximum: float = 95, hours: int = 336) -> Usage:
    return Usage(hours, average, p95, maximum)


def server(number: int = 1, kind: str = "m5.xlarge", **changes: Any) -> AwsServer:
    one = AwsServer(
        id=f"i-{number:017x}",
        name=None,
        region=REGION,
        state="running",
        type=kind,
        platform="Linux/UNIX",
        operation="RunInstances",
        tenancy="default",
        lifecycle="on-demand",
        launched_at=BEFORE,
        cpu=cpu(),
        memory=None,
    )
    return replace(one, **changes)


def disk(number: int = 1, kind: str = "gp2", size: int = 100, **changes: Any) -> Disk:
    one = Disk(
        id=f"vol-{number:017x}",
        region=REGION,
        type=kind,
        size_gib=size,
        iops=None,
        throughput_mibps=None,
        state="in-use",
        attached_to=(f"i-{1:017x}",),
    )
    return replace(one, **changes)


def database(name: str = "orders", kind: str | None = "db.m5.xlarge", **changes: Any) -> Database:
    one = Database(
        id=name,
        kind="instance",
        cluster_id=None,
        region=REGION,
        engine="mysql",
        engine_version="8.0.40",
        status="available",
        class_name=kind,
        multi_az=False,
        licence="general-public-license",
        storage_type="gp3",
        storage_gib=100.0,
        iops=3000,
        throughput_mibps=125,
        cpu=cpu(),
    )
    return replace(one, **changes)


def bucket(name: str = "images", gib: int = 1000, **changes: Any) -> Bucket:
    one = Bucket(name, REGION, (BucketStorage("StandardStorage", gib * GIB),), 1000)
    return replace(one, **changes)


def commitment(kind: str = "savings_plan", **changes: Any) -> Commitment:
    one = Commitment(kind, None, "Compute", None, None, D(1), "No Upfront", None)
    return replace(one, **changes)


def line(
    usage_type: str,
    amount: str | Decimal,
    usage: str | Decimal,
    service: str = EC2,
    net: str | Decimal | None = None,
    region: str = REGION,
) -> CostLine:
    paid = D(amount) if net is None else D(net)
    return CostLine(region, service, usage_type, D(amount), paid, D(usage))


def paid(
    kind: str,
    amount: str | Decimal,
    hours: str | Decimal,
    purchase: str = ON_DEMAND,
    operation: str = "RunInstances",
) -> ServerPayment:
    return ServerPayment(REGION, f"APS3-{kind}", operation, purchase, D(amount), D(hours))


def bill(*lines: CostLine, payments: tuple[ServerPayment, ...] = (), **changes: Any) -> Cost:
    return replace(Cost("available", "2026-11", "USD", lines, (), payments), **changes)


NO_BILL = Cost("denied", None, None, (), (), ())


def inventory(cost: Cost = NO_BILL, **parts: Any) -> AwsInventory:
    empty: dict[str, Any] = dict.fromkeys(
        ("servers", "disks", "databases", "buckets", "commitments"), ()
    )
    regions = parts.pop("regions", (RegionStatus(REGION, ()),))
    return AwsInventory(
        "1.0.0",
        "Test",
        datetime(2026, 12, 22, tzinfo=UTC),
        regions,
        **{**empty, **parts},
        cost=cost,
    )


def server_bill(kind: str, *payments: ServerPayment) -> Cost:
    amount = sum((p.amortized for p in payments), D(0))
    hours = sum((p.usage for p in payments), D(0))
    return bill(line(f"APS3-BoxUsage:{kind}", amount, hours), payments=payments)
