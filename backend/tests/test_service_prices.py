"""The service price files: the loader refuses, the lookups never guess, the builder never picks.

The rows are SYNTHETIC, in the shape of AWS's public price list. No test uses the network.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.price_snapshot import MAX_SNAPSHOT_AGE, SnapshotRefusedError, seal
from migrateiq.core.pricing import Architecture
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.service_prices import (
    BILLED_ITEMS,
    EC2_COLUMNS,
    ITEMS,
    USAGE_PREFIX,
    Deployment,
    NoCharge,
    Payment,
    Plan,
    Reserved,
    ServicePrices,
    Size,
    TieredPrice,
    load_service_prices,
    parse_service_prices,
)

ROOT = Path(__file__).resolve().parents[2]
COMMITTED = ROOT / "backend" / "src" / "migrateiq" / "core" / "service_prices"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
LINUX, WINDOWS = "RunInstances", "RunInstances:0002"
Rows = dict[str, list[dict[str, str]]]


@pytest.fixture(scope="module")
def builder() -> Any:
    spec = importlib.util.spec_from_file_location(
        "build_service_prices", ROOT / "scripts" / "build_service_prices.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_service_prices"] = module
    spec.loader.exec_module(module)
    return module


# -- Synthetic price list rows ------------------------------------------------------------------


def row(usage: str, usd: str, unit: str = "GB-Mo", **extra: str) -> dict[str, str]:
    return {
        "SKU": usage + extra.get("operation", ""),
        "TermType": "OnDemand",
        "Unit": unit,
        "PricePerUnit": usd,
        "Currency": "USD",
        "usageType": f"APS3-{usage}",
        "operation": "",
        "Location": "Asia Pacific (Mumbai)",
        "Location Type": "AWS Region",
        "Region Code": "ap-south-1",
        "StartingRange": "0",
        "EndingRange": "Inf",
        "EBS AZ Configuration": "",
        "Tenancy": "",
        **extra,
    }


SIZE = {
    "vCPU": "2",
    "Memory": "4 GiB",
    "Physical Processor": "Intel Xeon Family",
    "Processor Architecture": "64-bit",
    "Current Generation": "No",
}


def ec2(
    name: str, usd: str, operation: str = LINUX, os: str = "Linux", unit: str = "Hrs", **extra: str
) -> dict[str, str]:
    columns = {
        "operation": operation,
        "Instance Type": name,
        "Operating System": os,
        "Tenancy": "Shared",
        "CapacityStatus": "Used",
        "MarketOption": "OnDemand",
        "License Model": "No License required",
        "Pre Installed S/W": "NA",
        **SIZE,
        **extra,
    }
    return row(f"BoxUsage:{name}", usd, unit, **columns)


def reserved(years: str, payment: str) -> dict[str, str]:
    return {
        "TermType": "Reserved",
        "LeaseContractLength": years,
        "PurchaseOption": payment,
        "OfferingClass": "standard",
    }


def database(
    name: str, usd: str, code: str, usage: str = "InstanceUsage", unit: str = "Hrs", **extra: str
) -> dict[str, str]:
    columns = {
        "Product Family": "Database Instance",
        "operation": f"CreateDBInstance:{code}",
        "Instance Type": name,
        **SIZE,
        **extra,
    }
    return row(f"{usage}:{name}", usd, unit, **columns)


def plan(name: str, usd: str, family: str = "ComputeSavingsPlans", **extra: str) -> dict[str, str]:
    return {
        "Unit": "Hrs",
        "DiscountedRate": usd,
        "Currency": "USD",
        "DiscountedSKU": f"BoxUsage:{name}{LINUX}",
        "DiscountedServiceCode": "AmazonEC2",
        "DiscountedUsageType": f"APS3-BoxUsage:{name}",
        "DiscountedOperation": LINUX,
        "DiscountedInstanceType": name,
        "DiscountedRegionCode": "ap-south-1",
        "PurchaseOption": "No Upfront",
        "LeaseContractLength": "1",
        "LeaseContractLengthUnit": "year",
        "Product Family": family,
        **extra,
    }


def transfer(usage: str, usd: str, to: str, **extra: str) -> dict[str, str]:
    return row(
        usage,
        usd,
        "GB",
        **{
            "From Region Code": "ap-south-1",
            "From Location Type": "AWS Region",
            "Transfer Type": "InterRegion Outbound" if to else "AWS Outbound",
            "To Location Type": "AWS Region" if to else "Other",
            "To Region Code": to,
            **extra,
        },
    )


def database_unit(usage: str, usd: str, unit: str = "GB-Mo", **extra: str) -> dict[str, str]:
    return row(usage, usd, unit, **{"Product Family": "Database Storage", **extra})


def zones(usd: str, **extra: str) -> dict[str, str]:
    columns = {"Transfer Type": "IntraRegion", "To Location Type": "AWS Region", **extra}
    return transfer("DataTransfer-Regional-Bytes", usd, "ap-south-1", **columns)


def balancer(kind: str, usage: str, usd: str, unit: str = "Hrs", **extra: str) -> dict[str, str]:
    return row(usage, usd, unit, operation=f"LoadBalancing{kind and ':' + kind}", **extra)


def nat(usage: str, usd: str, unit: str, operation: str, **extra: str) -> dict[str, str]:
    return row(usage, usd, unit, operation=operation, **extra)


def offers() -> Rows:
    return {
        "AmazonEC2": [
            ec2("t2.medium", "0.05"),
            ec2("t2.medium", "0.07", WINDOWS, "Windows"),
            ec2("t2.medium", "0.03", **reserved("1yr", "No Upfront")),
            ec2("t2.medium", "100", unit="Quantity", **reserved("1yr", "Partial Upfront")),
            ec2("t2.medium", "0.01", **reserved("1yr", "Partial Upfront")),
            ec2("t2.medium", "190", unit="Quantity", **reserved("1yr", "All Upfront")),
            ec2("t2.medium", "0", **reserved("1yr", "All Upfront")),
            row("EBS:VolumeUsage.gp2", "0.1"),
            row("EBS:VolumeUsage.gp3", "0.08"),
            row("EBS:VolumeP-Throughput.gp3", "40.96", "GiBps-mo"),
            row("EBS:VolumeP-IOPS.io2", "0.06", "IOPS-Mo"),
            row("EBS:VolumeP-IOPS.io2.tier2", "0.04", "IOPS-Mo"),
            row("EBS:VolumeP-IOPS.io2.tier3", "0.03", "IOPS-Mo"),
            row("EBS:VolumeUsage.MULTI_AZ_1.gp3", "9", **{"EBS AZ Configuration": "multi-az-1"}),
            row("EBS:SnapshotUsage", "0.05"),
            row("EBS:SnapshotArchiveStorage", "0.0125"),
            nat("NatGateway-Hours", "0.056", "Hrs", "NatGateway"),
            nat("NatGateway-Bytes", "0.055", "GB", "NatGateway"),
            nat("NatGateway-Prvd-Gbps", "1.076", "Gbps-hrs", "NatGateway"),
            nat("RegionalNatGateway-Hours", "0.054", "Hrs", "RegionalNatGateway"),
            nat("RegionalNatGateway-Hours", "0.054", "Hrs", "TransitGatewayVPC"),
            nat("RegionalNatGateway-Bytes", "0.053", "GB", "RegionalNatGateway"),
        ],
        "SavingsPlans": [
            plan("t2.medium", "0.04"),
            plan("t2.medium", "0.035", "EC2InstanceSavingsPlans", LeaseContractLength="3"),
        ],
        "AmazonRDS": [
            database("db.m5.large", "0.2", "0002"),
            database("db.m5.large", "0.4", "0002", "Multi-AZUsage"),
            database("db.m5.large", "0.12", "0002", **reserved("3yr", "No Upfront")),
            database("db.m5.large", "2", "0012", "MirrorUsage", **{"Unbundled Licensing": "FALSE"}),
            database("db.r6g.large", "0.3", "0021"),
            database("db.r6g.large", "0.39", "0021", "InstanceUsageIOOptimized"),
            database_unit("RDS:GP3-Storage", "0.13", operation="CreateDBInstance:0002"),
            database_unit("RDS:GP3-Storage", "0.13", operation="CreateDBInstance:0014"),
            database_unit("RDS:Multi-AZ-GP3-Storage", "0.26"),
            database_unit("RDS:Mirror-GP3-Storage", "0.27"),
            database_unit("RDS:ChargedBackupUsage", "0.095"),
            database_unit("Aurora:StorageUsage", "0.11"),
            database_unit("Aurora:BackupUsage", "0.021"),
            database_unit("Aurora:IO-OptimizedStorageUsage", "0.225"),
            database_unit("Aurora:ServerlessV2Usage", "0.12", "ACU-Hr"),
            database_unit("Aurora:ServerlessV2IOOptimizedUsage", "0.16", "ACU-Hr"),
            database_unit("Aurora:StorageIOUsage", "0.0000002200", "IOs"),
        ],
        "AmazonS3": [
            row("TimedStorage-ByteHrs", "0.023", StartingRange="512000"),
            row("TimedStorage-ByteHrs", "0.025", EndingRange="51200"),
            row("TimedStorage-ByteHrs", "0.024", StartingRange="51200", EndingRange="512000"),
            row("TimedStorage-ByteHrs", "0.5", operation="INTAAS3ObjectOverhead"),
        ],
        "AmazonS3GlacierDeepArchive": [row("TimedStorage-GDA-ByteHrs", "0.002")],
        "AWSDataTransfer": [
            transfer("DataTransfer-Out-Bytes", "0.11", "", EndingRange="10240"),
            transfer("DataTransfer-Out-Bytes", "0.08", "", StartingRange="10240"),
            transfer("APS1-AWS-Out-Bytes", "0.086", "ap-southeast-1"),
            transfer("APS1-MultipathResilience-Out-Bytes", "0.09", "ap-southeast-1"),
            zones("0.01"),
            zones("0", **{"usageType": "Global-DataTransfer-Regional-Bytes", "EndingRange": "1"}),
        ],
        "AWSELB": [
            balancer("Application", "LoadBalancerUsage", "0.0239"),
            balancer("Network", "LoadBalancerUsage", "0.0238"),
            balancer("Gateway", "LoadBalancerUsage", "0.0133"),
            balancer("", "LoadBalancerUsage", "0.0266"),
            balancer("Application", "LCUUsage", "0.008", "LCU-Hrs"),
            balancer("Network", "LCUUsage", "0.006", "LCU-Hrs"),
            balancer("Gateway", "LCUUsage", "0.004", "LCU-Hrs"),
            balancer("", "DataProcessing-Bytes", "0.0081", "GB"),
            balancer("Application", "TS-LoadBalancerUsage", "0.0053"),
            balancer("Application", "ReservedLCUUsage", "0.9", "ReservedLCU-Hr"),
        ],
        "AmazonVPC": [
            row("PublicIPv4:InUseAddress", "0.005", "Hrs"),
            row("PublicIPv4:IdleAddress", "0.0051", "Hrs"),
            row("PublicIPv4:ContiguousBlock", "0.008", "Hrs", operation="ProvisionIpamPoolCidr"),
        ],
        "AmazonEFS": [
            row("TimedStorage-ByteHrs", "0.33"),
            row("TimedStorage-Z-ByteHrs", "0.176"),
            row("IATimedStorage-ByteHrs", "0.0272"),
            row("IATimedStorage-SmallFiles", "0.0272", operation="Overhead"),
            row("IATimedStorage-ET-ByteHrs", "0.02"),
            row("IATimedStorage-ET-SmallFiles", "0.02", operation="Overhead"),
            row("IATimedStorage-Z-ByteHrs", "0.0145"),
            row("IATimedStorage-Z-SmallFiles", "0.0145", operation="Overhead"),
            row("ArchiveTimedStorage-ByteHrs", "0.01"),
            row("ArchiveTimedStorage-SmallFiles", "0.01", operation="Overhead"),
            row("ProvisionedTP-MiBpsHrs", "6.6", "MiBps-Mo"),
            row("IncludedTP-MiBpsHrs", "0", "MiBps-Mo"),
            row("ETDataAccess-Bytes", "0.03", "GB", operation="Read"),
            row("ETDataAccess-Bytes", "0.07", "GB", operation="Write"),
            row("IADataAccess-Bytes", "0.011", "GB", operation="Read"),
            row("IADataAccess-Bytes", "0.011", "GB", operation="Write"),
            row("ArchiveDataAccess-Bytes", "0.033", "GB", operation="Read"),
            row("ArchiveDataAccess-Bytes", "0.033", "GB", operation="Write"),
        ],
    }


def build(builder: Any, files: Rows | None = None) -> dict[str, Any]:
    versions = dict.fromkeys(builder._OFFERS, "20261201000000")
    return builder.build_document(
        files or offers(), region="ap-south-1", versions=versions, now=NOW
    )


def built(builder: Any, files: Rows | None = None) -> ServicePrices:
    # Through JSON, as the file is read.
    return parse_service_prices(json.loads(json.dumps(build(builder, files))), now=NOW)


def gaps(prices: ServicePrices) -> dict[str, str]:
    return dict(prices.coverage_gaps())


# -- Lookups ------------------------------------------------------------------------------------


def test_ec2_prices_by_type_and_operation(builder: Any) -> None:
    prices = built(builder)
    assert prices.source == "aws-price-list"
    assert prices.ec2_on_demand("t2.medium", LINUX) == Decimal("0.05")
    assert prices.ec2_on_demand("t2.medium", WINDOWS) == Decimal("0.07")
    no, partial, full = Payment
    assert prices.ec2_savings_plan("t2.medium", LINUX, Plan.COMPUTE, 1, no) == Decimal("0.04")
    assert prices.ec2_savings_plan("t2.medium", LINUX, Plan.INSTANCE, 3, no) == Decimal("0.035")
    assert prices.ec2_reserved("t2.medium", LINUX, 1, no) == Reserved(Decimal(0), Decimal("0.03"))
    assert prices.ec2_reserved("t2.medium", LINUX, 1, partial) == Reserved(
        Decimal(100), Decimal("0.01")
    )
    assert prices.ec2_reserved("t2.medium", LINUX, 1, full) == Reserved(Decimal(190), Decimal(0))


@pytest.mark.parametrize(
    ("stated", "size"),
    [
        ({}, Size(2, Decimal(4), Architecture.X86_64, False)),
        (
            {"Physical Processor": "AWS Graviton4 Processor", "Current Generation": "Yes"},
            Size(2, Decimal(4), Architecture.ARM64, True),
        ),
        ({"Memory": "6,144.0 GiB"}, Size(2, Decimal(6144), Architecture.X86_64, False)),
        ({"Memory": "0.5"}, Size(2, Decimal("0.5"), Architecture.X86_64, False)),
        (
            {"Physical Processor": "", "Processor Architecture": "x86"},
            Size(2, Decimal(4), Architecture.X86_64, False),
        ),
    ],
)
def test_the_size_of_a_type_and_of_a_class(
    builder: Any, stated: dict[str, str], size: Size
) -> None:
    files = offers()
    files["AmazonEC2"].append(ec2("m9.huge", "1", **stated))
    files["AmazonRDS"].append(database("db.m9.huge", "1", "0002", **stated))
    prices = built(builder, files)
    assert prices.ec2_size("m9.huge") == size
    assert prices.database_size("db.m9.huge") == size
    assert prices.ec2_size("m9.tiny") is None
    assert prices.database_size("m9.huge") is None
    assert prices.ec2_on_demand("m9.huge", "size") is None  # a size is never read as a price


def test_a_size_that_is_not_stated_is_none_and_a_named_gap(builder: Any) -> None:
    files = offers()
    unknown = {"vCPU": "0", "Memory": "NA", "Physical Processor": "", "Current Generation": ""}
    files["AmazonEC2"].append(ec2("m9.huge", "1", **unknown))
    prices = built(builder, files)
    assert prices.ec2_size("m9.huge") == Size(None, None, None, None)
    reason = "not stated: vCPU and memory and architecture and generation"
    assert gaps(prices)["ec2 m9.huge size"] == reason


@pytest.mark.parametrize(
    "other",
    [
        {"vCPU": "4"},
        {"Memory": "8 GiB"},
        {"Physical Processor": "AWS Graviton2"},
        {"Current Generation": "Yes"},
    ],
)
def test_two_products_that_disagree_on_a_size_stop_the_region(
    builder: Any, other: dict[str, str]
) -> None:
    for offer, extra in (
        ("AmazonEC2", ec2("t2.medium", "0.06", "RunInstances:0010", "RHEL", **other)),
        ("AmazonRDS", database("db.m5.large", "0.3", "0014", **other)),
    ):
        files = offers()
        files[offer].append(extra)
        with pytest.raises(builder.BuildError, match="two values"):
            build(builder, files)


def test_a_product_that_leaves_a_size_out_does_not_disagree(builder: Any) -> None:
    files = offers()
    blank = {"Physical Processor": "", "Memory": "4.0"}
    files["AmazonRDS"].append(database("db.m5.large", "0.3", "0014", **blank))
    size = built(builder, files).database_size("db.m5.large")
    assert size == Size(2, Decimal(4), Architecture.X86_64, False)


def test_a_missing_price_is_none_and_never_zero(builder: Any) -> None:
    prices = built(builder)
    assert prices.ec2_on_demand("m9.huge", LINUX) is None
    assert prices.ec2_on_demand("t2.medium", "RunInstances:0006") is None  # SQL Server
    assert (
        prices.ec2_savings_plan("t2.medium", WINDOWS, Plan.COMPUTE, 1, Payment.NO_UPFRONT) is None
    )
    for payment in Payment:
        assert prices.ec2_reserved("t2.medium", LINUX, 3, payment) is None
        assert prices.ec2_reserved("m9.huge", LINUX, 1, payment) is None
    assert prices.disk("st1_gb_month") is None
    assert prices.bucket_storage("GlacierStorage") is None
    assert prices.bucket_storage("SomethingNew") is None
    assert prices.region_out("eu-west-1") is None
    assert prices.region_out("internet") is None
    assert prices.region_out("zones") is None
    assert prices.unit_price("load_balancer", "envoy_hour") is None
    assert "some rows lack" in gaps(prices)["ec2 t2.medium"]
    assert gaps(prices)["disk st1_gb_month"] == "not in price list"


def test_a_term_that_aws_does_not_sell_is_an_error(builder: Any) -> None:
    with pytest.raises(ValueError):
        built(builder).ec2_reserved("t2.medium", LINUX, 2, Payment.NO_UPFRONT)


def test_database_prices_by_engine_licence_and_deployment(builder: Any) -> None:
    prices = built(builder)
    single, multi, cluster, io = Deployment
    gpl = "general-public-license"
    assert prices.database_on_demand("db.m5.large", "mysql", gpl, single) == Decimal("0.2")
    assert prices.database_on_demand("db.m5.large", "mysql", gpl, multi) == Decimal("0.4")
    assert prices.database_on_demand("db.m5.large", "mysql", gpl, cluster) is None
    assert prices.database_reserved(
        "db.m5.large", "mysql", gpl, single, 3, Payment.NO_UPFRONT
    ) == Reserved(Decimal(0), Decimal("0.12"))
    sql = ("db.m5.large", "sqlserver-se")
    assert prices.database_on_demand(*sql, "license-included", multi) == Decimal(2)
    assert prices.database_on_demand(*sql, "bring-your-own-media", multi) is None
    assert prices.database_on_demand(*sql, None, multi) is None
    aurora = ("db.r6g.large", "aurora-postgresql", None)
    assert prices.database_on_demand(*aurora, single) == Decimal("0.3")
    assert prices.database_on_demand(*aurora, io) == Decimal("0.39")
    assert prices.database_on_demand("db.m5.large", "custom-oracle-ee", None, single) is None


def test_database_storage_by_engine_and_deployment(builder: Any) -> None:
    prices = built(builder)

    def first(engine: str, deployment: Deployment, item: str) -> str | None:
        tiers = prices.database_storage(engine, deployment, item)
        return None if not isinstance(tiers, TieredPrice) else f"{tiers.steps[0][1]:f}"

    multi = Deployment.MULTI_AZ
    assert first("postgres", Deployment.SINGLE_AZ, "gp3_gb_month") == "0.13"
    assert first("postgres", multi, "gp3_gb_month") == "0.26"
    assert first("sqlserver-se", multi, "gp3_gb_month") == "0.27"
    assert first("mysql", multi, "backup_gb_month") == "0.095"
    assert first("aurora-mysql", Deployment.SINGLE_AZ, "storage_gb_month") == "0.11"
    assert first("aurora-mysql", Deployment.SINGLE_AZ, "io") == "0.00000022"
    assert first("aurora-mysql", Deployment.SINGLE_AZ, "gp3_gb_month") is None
    assert first("custom-oracle-ee", Deployment.SINGLE_AZ, "gp3_gb_month") is None


@pytest.mark.parametrize("engine", ["aurora-mysql", "aurora-postgresql"])
def test_aurora_io_optimized_has_its_own_prices_and_no_io_charge(builder: Any, engine: str) -> None:
    prices = built(builder)

    def price(deployment: Deployment, item: str) -> Decimal | NoCharge | None:
        found = prices.database_storage(engine, deployment, item)
        return found.steps[0][1] if isinstance(found, TieredPrice) else found

    standard, optimized = Deployment.SINGLE_AZ, Deployment.IO_OPTIMIZED
    assert price(standard, "storage_gb_month") == Decimal("0.11")
    assert price(optimized, "storage_gb_month") == Decimal("0.225")
    assert price(standard, "serverless_v2_acu_hour") == Decimal("0.12")
    assert price(optimized, "serverless_v2_acu_hour") == Decimal("0.16")
    assert price(standard, "io") == Decimal("0.00000022")
    assert price(optimized, "io") is NoCharge.IO_INCLUDED
    # Backup has one price, and the full item name means the same thing.
    assert price(standard, "backup_gb_month") == price(optimized, "backup_gb_month")
    assert price(optimized, "backup_gb_month") == Decimal("0.021")
    assert price(optimized, "io_optimized_storage_gb_month") == Decimal("0.225")
    assert price(optimized, "gp3_gb_month") is None


def test_a_missing_io_optimized_price_is_none_and_not_the_standard_one(builder: Any) -> None:
    files = offers()
    files["AmazonRDS"] = [r for r in files["AmazonRDS"] if "IO-Opt" not in r["usageType"]]
    optimized = Deployment.IO_OPTIMIZED
    found = built(builder, files).database_storage("aurora-mysql", optimized, "storage_gb_month")
    assert found is None


def test_tiers_and_units(builder: Any) -> None:
    prices = built(builder)
    standard = prices.bucket_storage("StandardStorage")
    assert standard and standard.cost(Decimal(0)) == 0
    assert standard.cost(Decimal(51200)) == Decimal("1280")
    assert standard.cost(Decimal(51201)) == Decimal("1280.024")
    assert standard.cost(Decimal(600000)) == 1280 + Decimal("11059.2") + Decimal("2024")
    io2 = prices.disk("io2_iops_month")
    assert io2 and io2.cost(Decimal(70000)) == 1920 + 1280 + 180
    throughput = prices.disk("gp3_mibps_month")  # listed per GiBps
    assert throughput and throughput.cost(Decimal(125)) == 5
    internet, singapore = prices.internet_out(), prices.region_out("ap-southeast-1")
    assert internet and internet.cost(Decimal(10241)) == Decimal("1126.48")
    assert singapore and singapore.cost(Decimal(10)) == Decimal("0.86")
    archive = prices.bucket_storage("DeepArchiveStorage")
    assert archive and archive.cost(Decimal(1000)) == 2


@pytest.mark.parametrize("quantity", ["-1", "NaN", "Infinity"])
def test_a_quantity_that_is_not_an_amount_is_refused(quantity: str) -> None:
    with pytest.raises(ValueError):
        TieredPrice(((Decimal(0), Decimal(1)),)).cost(Decimal(quantity))


# -- The builder never picks one of two prices ---------------------------------------------------


@pytest.mark.parametrize(
    ("offer", "extra", "gap"),
    [
        ("AmazonEC2", ec2("t2.medium", "0.06"), "ec2 t2.medium RunInstances"),
        ("AmazonEC2", ec2("m9.huge", "0"), "ec2 m9.huge RunInstances"),
        ("AmazonEC2", ec2("m9.huge", "1", unit="Quantity"), "ec2 m9.huge RunInstances"),
        ("AmazonEC2", ec2("m9.huge", "1", Currency="CNY"), "ec2 m9.huge RunInstances"),
        ("AmazonRDS", database("db.m5.large", "9", "0002"), "databases db.m5.large 0002 single"),
        (
            "AmazonRDS",
            database_unit("RDS:Multi-AZ-GP3-Storage", "9"),
            "database multi gp3_gb_month",
        ),
        ("AmazonEC2", row("EBS:VolumeP-IOPS.io2.tier2", "9", "IOPS-Mo"), "disk io2_iops_month"),
        (
            "AWSDataTransfer",
            transfer("APS1-AWS-Out-Bytes", "9", "ap-southeast-1"),
            "transfer ap-southeast-1",
        ),
        ("AWSDataTransfer", zones("9"), "transfer zones"),
        (
            "AWSELB",
            balancer("Application", "LoadBalancerUsage", "9"),
            "load_balancer application_hour",
        ),
        ("AWSELB", balancer("Network", "LCUUsage", "0.006"), "load_balancer network_lcu_hour"),
        ("AWSELB", balancer("", "LoadBalancerUsage", "0"), "load_balancer classic_hour"),
        (
            "AmazonEC2",
            nat("RegionalNatGateway-Hours", "9", "Hrs", "CloudWANVPC"),
            "nat_gateway regional_hour",
        ),
        ("AmazonVPC", row("PublicIPv4:IdleAddress", "9", "Hrs"), "public_address idle_hour"),
        (
            "AmazonEFS",
            row("IATimedStorage-SmallFiles", "9", operation="Overhead"),
            "file_system ia_gb_month",
        ),
        (
            "AmazonEFS",
            row("ArchiveDataAccess-Bytes", "9", "GB", operation="Write"),
            "file_system archive_access_gb",
        ),
    ],
)
def test_an_ambiguous_or_unusable_price_becomes_a_named_gap(
    builder: Any, offer: str, extra: dict[str, str], gap: str
) -> None:
    files = offers()
    for order in (files[offer] + [extra], [extra] + files[offer]):
        document = build(builder, {**files, offer: order})
        assert "no single" in gaps(parse_service_prices(document, now=NOW))[gap]


def test_an_ambiguous_commitment_drops_only_that_rate(builder: Any) -> None:
    files = offers()
    files["SavingsPlans"].append(plan("t2.medium", "0.041"))
    prices = built(builder, files)
    no = Payment.NO_UPFRONT
    assert prices.ec2_savings_plan("t2.medium", LINUX, Plan.COMPUTE, 1, no) is None
    assert prices.ec2_savings_plan("t2.medium", LINUX, Plan.INSTANCE, 3, no) is not None
    assert prices.ec2_on_demand("t2.medium", LINUX) == Decimal("0.05")


def test_a_tier_that_is_missing_makes_the_item_a_gap(builder: Any) -> None:
    files = offers()
    files["AmazonEC2"] = [r for r in files["AmazonEC2"] if "tier2" not in r["usageType"]]
    assert built(builder, files).disk("io2_iops_month") is None


@pytest.mark.parametrize(
    ("offer", "usage"),
    [
        ("AmazonEC2", "EBS:VolumeUsage.gp3"),
        ("AmazonEC2", "EBS:SnapshotUsage"),
        ("AmazonRDS", "Aurora:StorageUsage"),
        ("AmazonS3", "TimedStorage-ByteHrs"),
        ("AWSDataTransfer", "DataTransfer-Out-Bytes"),
        ("AmazonEC2", "BoxUsage:t2.medium"),
    ],
)
def test_a_region_without_an_expected_product_is_not_built(
    builder: Any, offer: str, usage: str
) -> None:
    files = offers()
    files[offer] = [r for r in files[offer] if r["usageType"] != f"APS3-{usage}"]
    with pytest.raises(builder.BuildError):
        build(builder, files)


@pytest.mark.parametrize(
    ("offer", "extra"),
    [
        ("AmazonEC2", ec2("t2.medium", "1", LINUX, "Windows")),
        ("AmazonEC2", ec2("t2.medium", "1", Location="Asia Pacific (Elsewhere)")),
        ("AmazonEC2", ec2("t2.medium", "1", **reserved("5yr", "No Upfront"))),
        ("AmazonEC2", ec2("t2.medium", "1", **reserved("1yr", "All Upfront"))),
        ("AmazonRDS", database("db.m5.large", "1", "0002", "NewUsage")),
        ("SavingsPlans", plan("t2.medium", "1", LeaseContractLength="2")),
        ("SavingsPlans", plan("t2.medium", "1", DiscountedInstanceType="t2.large")),
    ],
)
def test_a_product_that_changed_its_meaning_stops_the_region(
    builder: Any, offer: str, extra: dict[str, str]
) -> None:
    files = offers()
    files[offer].append(extra)
    with pytest.raises(builder.BuildError):
        build(builder, files)


@pytest.mark.parametrize(
    "other",
    [
        {"Tenancy": "Dedicated"},
        {"CapacityStatus": "AllocatedCapacityReservation"},
        {"MarketOption": "CapacityBlock"},
        {"operation": "RunInstances:0006"},
        {"Region Code": "us-east-1"},
        {"Location Type": "AWS Local Zone"},
        {**reserved("1yr", "No Upfront"), "OfferingClass": "convertible"},
    ],
)
def test_other_ec2_rows_change_nothing(builder: Any, other: dict[str, str]) -> None:
    files = offers()
    files["AmazonEC2"].append(ec2("t2.medium", "9", **other))
    assert build(builder, files) == build(builder)


def test_a_database_whose_licence_is_billed_apart_is_a_gap(builder: Any) -> None:
    files = offers()
    files["AmazonRDS"].append(
        database("db.m7i.large", "0.25", "0012", **{"Unbundled Licensing": "TRUE"})
    )
    prices = built(builder, files)
    sql = ("db.m7i.large", "sqlserver-se", "license-included")
    assert prices.database_on_demand(*sql, Deployment.SINGLE_AZ) is None
    assert gaps(prices)["databases db.m7i.large 0012"] == "licence is billed separately"


def test_prices_of_load_balancers_gateways_addresses_and_files(builder: Any) -> None:
    prices = built(builder)
    expected = {
        "load_balancer": {
            "application_hour": "0.0239",  # not the trust store
            "network_hour": "0.0238",
            "gateway_hour": "0.0133",
            "classic_hour": "0.0266",
            "application_lcu_hour": "0.008",  # not the reserved units
            "network_lcu_hour": "0.006",
            "gateway_lcu_hour": "0.004",
            "classic_gb": "0.0081",
        },
        "nat_gateway": {
            "hour": "0.056",
            "gb": "0.055",
            "regional_hour": "0.054",
            "regional_gb": "0.053",
        },
        "public_address": {"in_use_hour": "0.005", "idle_hour": "0.0051"},
        "file_system": {
            "standard_gb_month": "0.33",
            "one_zone_gb_month": "0.176",
            "ia_gb_month": "0.0272",
            "ia_elastic_gb_month": "0.02",
            "one_zone_ia_gb_month": "0.0145",
            "archive_gb_month": "0.01",
            "provisioned_mibps_month": "6.6",
            "elastic_read_gb": "0.03",
            "elastic_write_gb": "0.07",
            "ia_access_gb": "0.011",
            "archive_access_gb": "0.033",
        },
    }
    for group, items in expected.items():
        assert items.keys() == ITEMS[group]
        for item, usd in items.items():
            assert prices.unit_price(group, item) == TieredPrice(((Decimal(0), Decimal(usd)),))
    assert prices.unit_price("transfer", "zones") == TieredPrice(((Decimal(0), Decimal("0.01")),))


@pytest.mark.parametrize(
    ("offer", "extra"),
    [
        (offer, {**extra, **other})
        for offer, extra in (
            ("AWSELB", balancer("Application", "LoadBalancerUsage", "9")),
            ("AmazonVPC", row("PublicIPv4:IdleAddress", "9", "Hrs")),
            ("AmazonEFS", row("TimedStorage-ByteHrs", "9")),
            ("AmazonEC2", nat("NatGateway-Hours", "9", "Hrs", "NatGateway")),
        )
        for other in ({"Region Code": "us-east-1"}, {"Location Type": "AWS Outposts"})
    ]
    + [
        ("AWSDataTransfer", zones("9", **{"From Region Code": "us-east-1"})),
        ("AWSDataTransfer", zones("9", **{"To Region Code": "us-east-1"})),
        ("AWSELB", balancer("Application", "LoadBalancerUsage", "9", TermType="Reserved")),
    ],
)
def test_rows_of_another_place_change_no_service_price(
    builder: Any, offer: str, extra: dict[str, str]
) -> None:
    files = offers()
    files[offer].append(extra)
    assert build(builder, files) == build(builder)


def test_a_service_that_the_region_does_not_sell_is_a_named_gap(builder: Any) -> None:
    files = offers()
    files["AmazonEC2"] = [r for r in files["AmazonEC2"] if "NatGateway" not in r["usageType"]]
    files["AmazonEFS"] = [r for r in files["AmazonEFS"] if "-Z-" not in r["usageType"]]
    prices = built(builder, files)
    for group, item in (
        *(("nat_gateway", item) for item in ITEMS["nat_gateway"]),
        ("file_system", "one_zone_gb_month"),
        ("file_system", "one_zone_ia_gb_month"),
    ):
        assert prices.unit_price(group, item) is None
        assert gaps(prices)[f"{group} {item}"] == "not in price list"
    assert prices.unit_price("file_system", "standard_gb_month") is not None


def test_a_new_kind_of_load_balancer_is_a_gap_and_changes_no_price(builder: Any) -> None:
    files = offers()
    files["AWSELB"].append(balancer("Envoy", "LoadBalancerUsage", "0.0292"))
    prices = built(builder, files)
    found = gaps(prices)
    assert found["load_balancer LoadBalancerUsage LoadBalancing:Envoy"] == "operation not covered"
    del found["load_balancer LoadBalancerUsage LoadBalancing:Envoy"]
    assert found == gaps(built(builder))


def test_an_item_seen_only_under_a_new_operation_is_not_reported_as_not_sold(builder: Any) -> None:
    files = offers()
    for one in files["AWSELB"]:
        if one["usageType"] == "APS3-LCUUsage" and one["operation"].endswith("Network"):
            one["operation"] = "LoadBalancing:Network2"
    prices = built(builder, files)
    assert prices.unit_price("load_balancer", "network_lcu_hour") is None
    assert prices.unit_price("load_balancer", "gateway_lcu_hour") is not None
    assert gaps(prices)["load_balancer network_lcu_hour"] == "no single price"
    new = "load_balancer LCUUsage LoadBalancing:Network2"
    assert gaps(prices)[new] == "operation not covered"


@pytest.mark.parametrize(
    ("usage", "operation", "item"),
    [
        ("IATimedStorage-ByteHrs", "", "ia_gb_month"),
        ("IATimedStorage-ET-ByteHrs", "", "ia_elastic_gb_month"),
        ("IATimedStorage-Z-ByteHrs", "", "one_zone_ia_gb_month"),
        ("ArchiveTimedStorage-ByteHrs", "", "archive_gb_month"),
        ("IADataAccess-Bytes", "Read", "ia_access_gb"),
        ("IADataAccess-Bytes", "Write", "ia_access_gb"),
        ("ArchiveDataAccess-Bytes", "Read", "archive_access_gb"),
        ("ArchiveDataAccess-Bytes", "Write", "archive_access_gb"),
    ],
)
def test_a_shared_item_is_not_priced_from_a_part_of_its_rows(
    builder: Any, usage: str, operation: str, item: str
) -> None:
    files = offers()
    files["AmazonEFS"] = [
        r
        for r in files["AmazonEFS"]
        if (r["usageType"], r["operation"]) != (f"APS3-{usage}", operation)
    ]
    prices = built(builder, files)
    assert prices.unit_price("file_system", item) is None
    before = gaps(built(builder))
    assert gaps(prices) == {**before, f"file_system {item}": "no single price"}


def test_a_region_that_does_not_list_the_small_files_keeps_its_prices(builder: Any) -> None:
    files = offers()
    files["AmazonEFS"] = [r for r in files["AmazonEFS"] if "SmallFiles" not in r["usageType"]]
    assert build(builder, files) == build(builder)


def test_the_trust_store_is_no_load_balancer_where_usage_types_have_no_prefix(builder: Any) -> None:
    """In us-east-1 it is "TS-LoadBalancerUsage", which looks like a Region's prefix."""
    files = offers()
    for one in files["AWSELB"]:
        one["usageType"] = one["usageType"].removeprefix("APS3-")
    assert build(builder, files) == build(builder)


@pytest.mark.parametrize(
    ("billed", "usage"),
    [
        ("APS3-LoadBalancerUsage", "LoadBalancerUsage"),
        ("LoadBalancerUsage", "LoadBalancerUsage"),
        ("TS-LoadBalancerUsage", "TS-LoadBalancerUsage"),
        ("APS3-TS-LoadBalancerUsage", "TS-LoadBalancerUsage"),
        ("EU-NatGateway-Hours", "NatGateway-Hours"),
        ("USE1-ETDataAccess-Bytes", "ETDataAccess-Bytes"),
        ("Global-DataTransfer-Regional-Bytes", "Global-DataTransfer-Regional-Bytes"),
    ],
)
def test_the_prefix_of_a_usage_type(billed: str, usage: str) -> None:
    assert USAGE_PREFIX.sub("", billed) == usage


def test_every_billed_name_leads_to_priced_items(builder: Any) -> None:
    """The table and the builder must read a usage type the same way."""
    files = offers()
    prices = built(builder, files)
    offer_of = {
        "Amazon Elastic Load Balancing": "AWSELB",
        "EC2 - Other": "AmazonEC2",
        "Amazon Virtual Private Cloud": "AmazonVPC",
        "Amazon Elastic File System": "AmazonEFS",
    }
    for (service, usage), (group, items) in BILLED_ITEMS.items():
        assert items and set(items) <= ITEMS[group]
        offer = "AWSDataTransfer" if group == "transfer" else offer_of[service]
        listed = {
            Decimal(r["PricePerUnit"]) for r in files[offer] if r["usageType"] == f"APS3-{usage}"
        }
        found = {prices.unit_price(group, item) for item in items}
        assert listed
        assert {step[1] for p in found if p for step in p.steps} == listed
    # Every item of the new groups can be reached from a bill.
    reached = {(group, item) for group, items in BILLED_ITEMS.values() for item in items}
    for group in ("load_balancer", "nat_gateway", "public_address", "file_system"):
        assert {item for g, item in reached if g == group} == ITEMS[group]
    assert len(BILLED_ITEMS["Amazon Elastic Load Balancing", "LoadBalancerUsage"][1]) == 4


def test_the_savings_plans_index_is_a_list_of_addresses(builder: Any) -> None:
    base = builder._OFFERS["SavingsPlans"][0]

    def versions(url: object) -> dict[str, str]:
        listed = [{"regionCode": "ap-south-1", "versionUrl": url}, {"regionCode": "us-gov-west-1"}]
        return builder.prices.region_versions({"regions": listed}, base)

    good = f"{base}/20261201000000/ap-south-1/index.json"
    assert versions(good) == {"ap-south-1": "20261201000000"}
    for bad in (None, good.replace("aws", "other"), good.replace("south", "north")):
        with pytest.raises(builder.BuildError):
            versions(bad)


def test_without_the_licence_column_sql_server_is_left_out(builder: Any) -> None:
    files = offers()
    files["AmazonRDS"] = [
        {k: v for k, v in r.items() if k != "Unbundled Licensing"} for r in files["AmazonRDS"]
    ]
    prices = built(builder, files)
    sql = ("db.m5.large", "sqlserver-se", "license-included")
    assert prices.database_on_demand(*sql, Deployment.MULTI_AZ) is None
    assert gaps(prices)["databases db.m5.large 0012"] == "licence billing is not stated"
    mysql = ("db.m5.large", "mysql", None)
    assert prices.database_on_demand(*mysql, Deployment.SINGLE_AZ) == Decimal("0.2")


# -- The loader ---------------------------------------------------------------------------------


def test_an_edited_file_is_refused(builder: Any, tmp_path: Path) -> None:
    document = build(builder)
    path = tmp_path / "ap-south-1.json"
    path.write_text(json.dumps(document))
    assert load_service_prices(path, now=NOW).region == "ap-south-1"
    path.write_text(json.dumps(document).replace("0.05", "0.04", 1))
    with pytest.raises(SnapshotRefusedError, match="hash"):
        load_service_prices(path, now=NOW)
    with pytest.raises(SnapshotRefusedError):
        load_service_prices(tmp_path / "missing.json", now=NOW)


def test_a_stale_or_future_file_is_refused(builder: Any) -> None:
    document = build(builder)
    parse_service_prices(document, now=NOW + MAX_SNAPSHOT_AGE)
    for now in (NOW + MAX_SNAPSHOT_AGE + timedelta(seconds=1), NOW - timedelta(hours=1)):
        with pytest.raises(SnapshotRefusedError, match="stale"):
            parse_service_prices(document, now=now)


SIZED = {"size": "2 4 x86_64 no"}
ROW = " ".join(["0.1", *["-"] * (len(EC2_COLUMNS) - 1)])


@pytest.mark.parametrize(
    "change",
    [
        {"source": "fixture"},
        {"region": "zz-nowhere-1"},
        {"currency": "EUR"},
        {"extra": 1},
        {"columns": {"ec2": list(EC2_COLUMNS)[::-1], "databases": []}},
        {"offer_versions": {}},
        {"offer_versions": None},
        {"ec2": {}},
        {"ec2": []},
        {"ec2": {"t2.medium": {}}},
        {"ec2": {"t2.medium": SIZED}},
        {"ec2": {"t2.medium": {LINUX: ROW}}},
        *(
            {"ec2": {"t2.medium": {"size": size, LINUX: ROW}}}
            for size in ("0 4 x86_64 no", "2 0 x86_64 no", "2 4 mips no", "2 4 x86_64 1", "2 4", 2)
        ),
        {"ec2": {"t2.medium": {**SIZED, "RunInstances:0006": ROW}}},
        {"ec2": {"../x": {**SIZED, LINUX: ROW}}},
        {"ec2": {"t2.medium": {**SIZED, LINUX: ROW[:-2]}}},
        {"ec2": {"t2.medium": {**SIZED, LINUX: ROW.replace("0.1", "-")}}},
        {"ec2": {"t2.medium": {**SIZED, LINUX: ROW.replace("0.1", "0.0")}}},
        {"ec2": {"t2.medium": {**SIZED, LINUX: ROW.replace("0.1", "1e3")}}},
        {"ec2": {"t2.medium": {**SIZED, LINUX: 5}}},
        {"units": {}},
        {"units": {group: {} for group in ITEMS if group != "nat_gateway"}},
        {"units": {**dict.fromkeys(ITEMS, {}), "disk": {"gp9": [["0", "1"]]}}},
        {"units": {**dict.fromkeys(ITEMS, {}), "nat_gateway": {"day": [["0", "1"]]}}},
        *(
            {"units": {**dict.fromkeys(ITEMS, {}), "nat_gateway": {"hour": t}}}
            for t in (
                [],
                [["1", "0.1"]],
                [["0", "0"]],
                [["0", "0.1"], ["0", "0.2"]],
                [["0", 1]],
                [["0"]],
                "x",
            )
        ),
    ],
)
def test_a_malformed_file_is_refused_even_when_sealed(builder: Any, change: Any) -> None:
    with pytest.raises(SnapshotRefusedError):
        parse_service_prices(seal({**build(builder), **change}), now=NOW)


def test_the_sealed_rows_of_the_malformed_cases_are_otherwise_accepted(builder: Any) -> None:
    units = {**dict.fromkeys(ITEMS, {}), "nat_gateway": {"hour": [["0", "0.1"]]}}
    good = {"ec2": {"t2.medium": {**SIZED, LINUX: ROW}}, "units": units}
    prices = parse_service_prices(seal({**build(builder), **good}), now=NOW)
    assert prices.unit_price("nat_gateway", "hour") == TieredPrice(((Decimal(0), Decimal("0.1")),))
    assert prices.ec2_on_demand("t2.medium", LINUX) == Decimal("0.1")


def test_an_edited_size_is_refused(builder: Any) -> None:
    document = build(builder)
    document["ec2"]["t2.medium"]["size"] = "4 4 x86_64 no"
    with pytest.raises(SnapshotRefusedError, match="hash"):
        parse_service_prices(document, now=NOW)


def test_it_cannot_be_constructed_or_subclassed() -> None:
    with pytest.raises(TypeError):
        ServicePrices(object())
    with pytest.raises(TypeError):
        type("Mine", (ServicePrices,), {})


# -- The committed files ------------------------------------------------------------------------


def test_every_region_has_a_valid_file() -> None:
    files = sorted(COMMITTED.glob("*.json"))
    assert {path.stem for path in files} == REGION_NAMES.keys()
    for path in files:
        generated = json.loads(path.read_text())["generated_at"]
        now = datetime.strptime(generated, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        prices = load_service_prices(path, now=now)
        assert prices.region == path.stem
        named = gaps(prices)
        for group in ("load_balancer", "nat_gateway", "public_address", "file_system"):
            for item in ITEMS[group]:
                assert prices.unit_price(group, item) or f"{group} {item}" in named
        assert prices.unit_price("transfer", "zones")


def test_prices_checked_by_hand_for_mumbai() -> None:
    """Compared with the rows of AWS's list of 2026-12-24. They change only if AWS changes them."""
    path = COMMITTED / "ap-south-1.json"
    now = datetime.fromisoformat(json.loads(path.read_text())["generated_at"])
    prices = load_service_prices(path, now=now)
    for group, item, usd in (
        ("load_balancer", "application_hour", "0.0239"),
        ("load_balancer", "classic_hour", "0.0266"),
        ("load_balancer", "network_lcu_hour", "0.006"),
        ("nat_gateway", "hour", "0.056"),
        ("nat_gateway", "gb", "0.056"),
        ("public_address", "in_use_hour", "0.005"),
        ("file_system", "standard_gb_month", "0.33"),
        ("file_system", "provisioned_mibps_month", "6.6"),
        ("transfer", "zones", "0.01"),
    ):
        assert prices.unit_price(group, item) == TieredPrice(((Decimal(0), Decimal(usd)),))
