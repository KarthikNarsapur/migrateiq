"""Mapping an Azure estate to AWS and comparing the cost (docs/azure-move.md).

The price files are SYNTHETIC, with round numbers, so that every expected figure can be checked by
hand. The committed files are used for invariants and for time. Every inventory goes through the
strict reader, so that no test uses a file that cannot exist.
"""

from __future__ import annotations

import random
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core import price_snapshot
from migrateiq.core.azure_move import (
    AzureMoveItem,
    AzureMovePlan,
    Kind,
    NoSaving,
    NotAnalysed,
    Note,
    Reason,
    plan_azure_move,
)
from migrateiq.core.price_snapshot import load_snapshot, parse_snapshot, seal
from migrateiq.core.pricing import JsonPricingProvider
from migrateiq.core.service_prices import EC2_COLUMNS, load_service_prices
from migrateiq.core.sizing import Confidence
from test_aws_move import COMMITTED, MUMBAI, SINGAPORE, db_row, document, parsed, without
from test_azure_inventory import (
    accept,
    database,
    disk,
    scale_set,
    server,
    storage_account,
    usage,
    valid,
    without_cost,
)

D = Decimal
GIB = 2**30
NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures/pricing_fixture.json"
OLD, IN_NOVEMBER = "2025-03-01T08:30:00Z", "2026-11-10T00:00:00Z"

VM, LICENCES, STORAGE = "Virtual Machines", "Virtual Machines Licenses", "Storage"
SQL, INSTANCE = "SQL Database", "SQL Managed Instance"
POSTGRESQL, MYSQL = "Azure Database for PostgreSQL", "Azure Database for MySQL"


# -- Prices -----------------------------------------------------------------------------------


def ec2(on_demand: str, plan: str = "-") -> str:
    row = [on_demand] + ["-"] * (len(EC2_COLUMNS) - 1)
    row[EC2_COLUMNS.index("compute 1 no")] = plan
    return " ".join(row)


def rds(size: str, **prices: str) -> dict[str, str]:
    """`sql_multi="2"` is SQL Server Standard, `pg_single` PostgreSQL, `my_single` MySQL."""
    codes = {"sql": "0012", "pg": "0014", "my": "0002"}
    rows = {"size": size}
    for name, price in prices.items():
        engine, deployment = name.split("_")
        rows[f"{codes[engine]} {deployment}"] = db_row(price)
    return rows


SERVICES: dict[str, Any] = {
    "ec2": {
        "m7i.large": {
            "RunInstances": ec2("0.1", "0.07"),
            "RunInstances:0002": ec2("0.2", "0.17"),
            "size": "2 8 x86_64 yes",
        },
        "m7i.xlarge": {
            "RunInstances": ec2("0.2", "0.14"),
            "RunInstances:0002": ec2("0.4", "0.34"),
            "size": "4 16 x86_64 yes",
        },
        "m7g.large": {"RunInstances": ec2("0.08", "0.06"), "size": "2 8 arm64 yes"},
        "m7g.xlarge": {"RunInstances": ec2("0.16"), "size": "4 16 arm64 yes"},
    },
    "databases": {
        "db.t3.medium": rds("2 4 x86_64 yes", pg_single="0.1", my_single="0.1", sql_single="0.5"),
        # Cheap, and of an old generation.
        "db.r4.large": rds("2 16 x86_64 yes", pg_single="0.01", sql_single="0.01"),
        "db.m4.large": rds("2 8 x86_64 no", pg_single="0.01", sql_single="0.01"),
        "db.m6i.large": rds(
            "2 8 x86_64 yes",
            pg_single="0.3",
            pg_multi="0.6",
            my_single="0.3",
            sql_single="1",
            sql_multi="2",
        ),
        # Larger than db.m6i.large, and cheaper for PostgreSQL.
        "db.r6g.large": rds("2 16 arm64 yes", pg_single="0.25"),
        "db.r6i.large": rds("2 16 x86_64 yes", sql_single="1.1", sql_multi="2.2"),
        "db.m6i.xlarge": rds("4 16 x86_64 yes", sql_single="2", pg_single="0.6"),
        "db.r6i.xlarge": rds("4 32 x86_64 yes", sql_single="2.2", sql_multi="4.4"),
        "db.r6i.16xlarge": rds("64 512 x86_64 yes", sql_single="35"),
    },
}


def services(**changes: Any) -> dict[str, Any]:
    body = document(MUMBAI, **SERVICES, **changes)
    body["units"]["database"]["mirror gp3_gb_month"] = [["0", "0.25"]]
    body["units"]["bucket"]["TimedStorage-GIR-ByteHrs"] = [["0", "0.005"]]
    return body


def instance(name: str, vcpu: int, memory: int, architecture: str, **prices: str) -> dict[str, Any]:
    return {
        "name": name,
        "family": name.split(".")[0],
        "category": "general",
        "architecture": architecture,
        "vcpu": vcpu,
        "memory_gb": memory,
        "prices": {system: {"on_demand_hourly": price} for system, price in prices.items()},
    }


SIZES = parse_snapshot(
    seal(
        {
            "schema_version": 1,
            "source": "aws-price-list",
            "region": MUMBAI,
            "currency": "USD",
            "generated_at": "2026-12-22T00:00:00Z",
            "price_list_version": "TEST-SYNTHETIC-1",
            "storage_gp3_gb_month": "0.08",
            "coverage_gaps": [],
            "instance_types": [
                instance("m7i.large", 2, 8, "x86_64", linux="0.1", windows="0.2"),
                instance("m7i.xlarge", 4, 16, "x86_64", linux="0.2", windows="0.4"),
                instance("m7g.large", 2, 8, "arm64", linux="0.08"),
                instance("m7g.xlarge", 4, 16, "arm64", linux="0.16"),
            ],
        }
    ),
    now=NOW,
)
PRICES = parsed(services())


# -- Inventory --------------------------------------------------------------------------------


def vm(name: str = "web", **changes: Any) -> dict[str, Any]:
    """Linux, 4 vCPU and 16 GiB, always on, and busy enough to keep its size."""
    busy = usage(average=50, p95=80, maximum=90)
    plain = {"os": "linux", "image": None, "licence": None, "sql_edition": None}
    own = {"id": f"s1/rg/{name}", "name": name, "sql_licence": None, "cpu": busy, "memory": busy}
    return server(**plain, **own) | changes


def volume(name: str = "data", **changes: Any) -> dict[str, Any]:
    own = {"id": f"s1/rg/{name}", "name": name, "attached_to": [], "created_at": OLD}
    return disk(**own, size_gib=100, iops=500, throughput_mibps=100) | changes


def db(name: str = "orders", on: str = "sql", **changes: Any) -> dict[str, Any]:
    return database(id=f"s1/rg/{on}/{name}", name=name) | changes


def pool(name: str = "pool", on: str = "sql", **changes: Any) -> dict[str, Any]:
    return db(name, on, kind="sql_pool") | changes


def member(name: str, of: str = "pool", on: str = "sql", **changes: Any) -> dict[str, Any]:
    return db(name, on, pool_id=f"s1/rg/{on}/{of}", capacity=None, capacity_unit=None) | changes


def flexible(name: str = "pg", **changes: Any) -> dict[str, Any]:
    own = {"id": f"s1/rg/{name}", "name": name, "kind": "postgresql", "memory_gib": 8}
    return database(**own, licence=None, sku="Standard_D2ds_v5", engine_version="16") | changes


def managed(name: str = "mi", **changes: Any) -> dict[str, Any]:
    return database(id=f"s1/rg/{name}", name=name, kind="sql_managed_instance") | changes


def account(name: str = "images", hot: int = 100, **changes: Any) -> dict[str, Any]:
    """100 GiB cost 3.00 on S3."""
    blobs = [{"tier": "Hot", "size_bytes": hot * GIB}]
    return storage_account(id=f"s1/rg/{name}", name=name, blobs=blobs) | changes


def blobs(**tiers: int) -> list[dict[str, Any]]:
    return [{"tier": tier, "size_bytes": size * GIB} for tier, size in tiers.items()]


def paid(
    where: str | None, name: str | None, category: str, amount: str, usd: str | None = None
) -> dict[str, Any]:
    """One cost of a resource. In dollars it is the same, unless the test says otherwise."""
    resource_id = f"s1/rg/{name}" if name else None
    own = {"list": where, "id": resource_id, "category": category, "amount": amount}
    return own | {"usd": amount if usd is None else usd}


def costs(rows: Iterable[dict[str, Any]], currency: str = "USD") -> dict[str, Any]:
    rows = list(rows)
    # The calculation uses the resources only, and the file needs a line.
    usd = None if any(row["usd"] is None for row in rows) else "0"
    line = {"service": "Any", "region_name": "Any", "amount": "0", "usd": usd}
    head = {"status": "available", "month": "2026-11", "currency": currency}
    return {**head, "lines": [line], "charges": [], "resources": rows}


def no_dollars(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row | {"usd": None} for row in rows]


def subscription(key: str, cost: dict[str, Any], unread: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"key": key, "name": key, "unread": list(unread), "cost": cost}


EMPTY: dict[str, list[Any]] = {str(kind): [] for kind in Kind}


def move(
    *rows: dict[str, Any],
    currency: str = "USD",
    subscriptions: list[dict[str, Any]] | None = None,
    prices: Any = PRICES,
    sizes: Any = SIZES,
    collected_at: str = "2026-12-22T10:00:00Z",
    **lists: Any,
) -> AzureMovePlan:
    file = valid() | EMPTY | lists | {"collected_at": collected_at}
    file["subscriptions"] = subscriptions or [subscription("s1", costs(rows, currency))]
    return plan_azure_move(accept(file), prices, sizes, MUMBAI)


def only(plan: AzureMovePlan) -> AzureMoveItem:
    (item,) = plan.items
    return item


def one_server(**changes: Any) -> AzureMoveItem:
    """With its disk, which would be missing otherwise."""
    root = volume(attached_to=["s1/rg/web"])
    plan = move(paid("servers", "web", VM, "500"), servers=[vm() | changes], disks=[root])
    return plan.items[0]


def one_disk(**changes: Any) -> AzureMoveItem:
    return only(move(paid("disks", "data", STORAGE, "1"), disks=[volume(**changes)]))


def one_database(*rows: dict[str, Any]) -> AzureMoveItem:
    return only(move(databases=list(rows)))


def one_account(**changes: Any) -> AzureMoveItem:
    return only(
        move(
            paid("storage_accounts", "images", STORAGE, "0.4"),
            storage_accounts=[account(**changes)],
        )
    )


def check(plan: AzureMovePlan) -> None:
    """What must hold for every plan."""
    for item in plan.items:
        no_price = item.aws_on_demand is None
        assert not no_price or set(item.reasons) - {Reason.NEW, Reason.NO_COST}, item
        assert no_price or item.aws_on_demand >= 0
        assert no_price == (item.target is None) or item.kind is Kind.STORAGE, item
        assert item.reasons or item.today is not None and item.today > 0
        assert (item.currency is None) == (item.today is None)
    for total in plan.totals:
        assert total.total == total.compared + total.not_compared + total.not_analysed, total
        assert total.compared_share is None or 0 <= total.compared_share <= 1
    found = plan.comparison
    assert (found.no_saving is None) == (found.saving_on_demand is not None)
    assert found.items == sum(not item.reasons for item in plan.items)


# -- Servers ----------------------------------------------------------------------------------


def test_a_server_gets_a_size_and_both_prices() -> None:
    item = one_server()
    assert item.target == "m7i.xlarge"
    assert item.aws_on_demand == D("146.00")  # 0.2 x 730
    assert item.aws_savings_plan == D("102.20")  # 0.14 x 730
    assert (item.today, item.currency, item.today_usd) == (D("500.00"), "USD", D("500.00"))
    assert (item.reasons, item.notes, item.confidence) == ((), (), Confidence.NORMAL)
    assert (item.count, item.multi_az, item.resources) == (1, False, ("s1/rg/web",))


def test_a_server_is_sized_on_its_95th_percentile() -> None:
    # 30% x 1.25 of 4 vCPU and 16 GiB is 1.5 vCPU and 6 GiB, whatever the maximum is.
    low = usage(average=10, p95=30, maximum=100)
    assert one_server(cpu=low, memory=low).target == "m7i.large"


def test_a_server_without_figures_keeps_its_size_and_is_unsure() -> None:
    item = one_server(cpu=None, memory=None)
    assert item.target == "m7i.xlarge" and item.aws_on_demand == D("146.00")
    assert item.notes == (Note.ALLOCATED,) and item.confidence is Confidence.LOW


def test_a_smaller_server_is_marked_and_needs_both_figures() -> None:
    low = usage(average=10, p95=30, maximum=100)
    small = one_server(cpu=low, memory=low)
    assert small.notes == (Note.SMALLER,) and small.confidence is Confidence.NORMAL
    for missing in ("cpu", "memory"):
        item = one_server(**{"cpu": low, "memory": low} | {missing: None})
        assert item.target == "m7i.xlarge" and item.notes == (Note.ALLOCATED,)
        assert item.confidence is Confidence.LOW


@pytest.mark.parametrize(
    ("changes", "node"),
    [
        ({"name": "aks-pool1-37663765-vmss_0"}, True),
        ({"name": "akswin000000"}, True),
        ({"image": "microsoft-aks/aks/aks-ubuntu-2204"}, True),
        ({"name": "breaks-1", "image": "Canonical/aks/server"}, False),
    ],
)
def test_a_node_of_kubernetes_keeps_its_size(changes: dict[str, Any], node: bool) -> None:
    """Containers are placed by what they reserve, not by what they use."""
    low = usage(average=10, p95=30, maximum=100)
    item = one_server(**changes, cpu=low, memory=low)
    assert item.target == ("m7i.xlarge" if node else "m7i.large")
    assert item.notes == ((Note.KUBERNETES,) if node else (Note.SMALLER,))


@pytest.mark.parametrize(
    ("size", "full"),
    [
        ("Standard_F2as_v6", True),
        ("Standard_F2als_v7", True),
        ("Standard_F2amds_v7", True),
        ("Standard_F16-8ams_v6", True),
        ("Standard_HB120-64rs_v3", True),
        ("Standard_HC44rs", True),
        ("Standard_HX176rs", True),
        ("Standard_F2s_v2", False),
        ("Standard_D2as_v7", False),
        ("Standard_D2s_v5", False),
    ],
)
def test_a_vcpu_that_is_a_full_core_counts_twice(size: str, full: bool) -> None:
    item = one_server(size=size, vcpus=2, memory_gib=8)
    assert item.target == ("m7i.xlarge" if full else "m7i.large")
    assert item.notes == ((Note.FULL_CORES,) if full else ())


@pytest.mark.parametrize(
    ("cpu", "memory", "part"),
    [
        (320, 320, False),  # 95.2% of 336 hours
        (319, 319, True),  # 94.9%
        (100, 336, False),  # one of the two was read
        (319, 336, False),
        (336, None, False),
    ],
)
def test_part_time_is_only_a_note(cpu: int, memory: int | None, part: bool) -> None:
    """The window is not the billed month, so the price is for the full month."""

    def figures(hours: int | None) -> dict[str, Any] | None:
        return hours and usage(hours=hours, average=50, p95=80, maximum=90)

    item = one_server(cpu=figures(cpu), memory=figures(memory))
    assert (item.aws_on_demand, item.aws_savings_plan) == (D("146.00"), D("102.20"))
    assert (Note.PART_TIME in item.notes) is part and item.reasons == ()
    assert not part or item.confidence is Confidence.LOW


@pytest.mark.parametrize(
    ("cpu", "memory", "short"),
    [(167, 336, True), (336, 167, True), (168, 168, False), (168, 336, False)],
)
def test_few_figures_are_unsure(cpu: int, memory: int, short: bool) -> None:
    item = one_server(
        cpu=usage(hours=cpu, average=50, p95=80, maximum=90),
        memory=usage(hours=memory, average=50, p95=80, maximum=90),
    )
    assert (Note.SHORT_HISTORY in item.notes) is short
    assert not short or item.confidence is Confidence.LOW


def test_a_server_that_no_disk_names_has_no_price_for_its_disk() -> None:
    item = only(move(paid("servers", "web", VM, "500"), servers=[vm()]))
    assert item.notes == (Note.NO_DISK,) and item.confidence is Confidence.LOW
    assert item.reasons == () and Note.NO_DISK not in one_server().notes


@pytest.mark.parametrize("month", [None, "0000-12"])
def test_the_first_month_of_the_calendar(month: str | None) -> None:
    cost = costs([paid("servers", "web", VM, "5")]) | {"month": month} if month else without_cost()
    plan = move(
        subscriptions=[subscription("s1", cost, () if month else ("cost",))],
        servers=[vm(created_at="0001-01-02T00:00:00Z")],
        collected_at="0001-01-05T00:00:00Z",
    )
    assert (Reason.NEW in only(plan).reasons) is (month is not None)


def test_a_stopped_server_is_billed_for_every_hour() -> None:
    few = usage(hours=10, average=50, p95=80, maximum=90)
    item = one_server(state="stopped", cpu=few, memory=few)
    assert item.aws_on_demand == D("146.00") and not item.reasons
    assert Note.STOPPED in item.notes and Note.PART_TIME not in item.notes


def test_a_server_in_another_state_counts_as_running() -> None:
    item = one_server(state="other")
    assert item.notes == (Note.STATE_UNKNOWN,) and item.aws_on_demand == D("146.00")


def test_a_deallocated_server_is_in_no_total_and_its_disk_is() -> None:
    plan = move(
        paid("servers", "web", VM, "10"),
        paid("disks", "data", STORAGE, "30"),
        servers=[vm(state="deallocated")],
        disks=[volume(state="reserved", type="Premium_LRS", attached_to=["s1/rg/web"])],
    )
    machine, data = plan.items
    assert machine.reasons == (Reason.DEALLOCATED,) and machine.aws_on_demand is None
    assert machine.today == D("10.00")
    assert plan.aws_on_demand == data.aws_on_demand == D("8.00")
    assert plan.totals[0].not_compared == D("10.00")


def test_a_new_server_has_the_price_of_a_full_month_and_is_not_compared() -> None:
    few = usage(hours=40, average=50, p95=80, maximum=90)
    created = "2026-12-20T00:00:00Z"
    item = only(move(servers=[vm(created_at=created, cpu=few, memory=few)]))
    assert item.reasons == (Reason.NEW, Reason.NO_COST)
    assert item.aws_on_demand == D("146.00") and Note.PART_TIME not in item.notes


@pytest.mark.parametrize(
    ("created", "new"),
    [("2026-11-01T00:00:00Z", False), ("2026-11-01T00:00:01Z", True), (None, False)],
)
def test_created_after_the_month_began(created: str | None, new: bool) -> None:
    assert one_server(created_at=created).reasons == ((Reason.NEW,) if new else ())
    assert one_disk(created_at=created).reasons == ((Reason.NEW,) if new else ())


def test_arm_stays_on_graviton() -> None:
    small = one_server(architecture="arm64", vcpus=2, memory_gib=8)
    assert small.target == "m7g.large"
    assert (small.aws_on_demand, small.aws_savings_plan) == (D("58.40"), D("43.80"))
    assert one_server(architecture="x64", vcpus=2, memory_gib=8).target == "m7i.large"
    assert one_server(architecture=None, vcpus=2, memory_gib=8).target == "m7i.large"


def test_a_missing_savings_plan_price_is_named_and_leaves_no_total() -> None:
    plan = move(paid("servers", "web", VM, "500"), servers=[vm(architecture="arm64")])
    item = only(plan)
    assert item.target == "m7g.xlarge" and item.aws_on_demand == D("116.80")
    assert item.aws_savings_plan is None and Note.NO_SAVINGS_PLAN in item.notes
    assert plan.aws_savings_plan is plan.comparison.saving_savings_plan is None
    assert plan.comparison.saving_on_demand == D("383.20")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"gpus": 1}, Reason.GPU),
        ({"vcpus": None, "memory_gib": None}, Reason.SIZE_UNKNOWN),
        ({"architecture": "arm64", "os": "windows"}, Reason.WINDOWS_ON_ARM),
        ({"vcpus": 8}, Reason.TOO_LARGE),
        ({"architecture": "arm64", "memory_gib": 17}, Reason.TOO_LARGE),
    ],
)
def test_servers_without_a_mapping(changes: dict[str, Any], reason: Reason) -> None:
    item = one_server(**changes)
    assert item.reasons == (reason,)
    assert item.aws_on_demand is item.aws_savings_plan is item.target is None


def test_windows_has_its_licence_and_a_benefit_is_a_new_cost() -> None:
    item = one_server(os="windows")
    assert (item.aws_on_demand, item.aws_savings_plan) == (D("292.00"), D("248.20"))
    assert item.notes == ()
    for licence in ("Windows_Server", "Windows_Client"):
        own = one_server(os="windows", licence=licence)
        assert own.aws_on_demand == D("292.00") and own.notes == (Note.NEW_LICENCE_COST,)


@pytest.mark.parametrize(
    ("changes", "notes"),
    [
        ({"image": "RedHat/RHEL/9-lvm"}, (Note.OS_LICENCE,)),
        ({"image": "SUSE/sles-15-sp5/gen2"}, (Note.OS_LICENCE,)),
        ({"licence": "RHEL_BYOS"}, (Note.OS_LICENCE,)),
        ({"image": "Canonical/ubuntu-24_04/server"}, ()),
        # Linux, whatever its image is called.
        ({"image": "maker/linux-for-windows-users/one"}, ()),
        ({"sql_edition": "Standard"}, (Note.DATABASE_LICENCE,)),
        ({"sql_edition": "unknown", "sql_licence": "AHUB"}, (Note.DATABASE_LICENCE,)),
        ({"sql_edition": "Developer"}, ()),
        ({"sql_edition": "Express"}, ()),
        ({"image": "MicrosoftSQLServer/sql2022-ws2022/web"}, (Note.DATABASE_LICENCE,)),
        ({"name": "mssql01"}, (Note.DATABASE_LICENCE,)),
        ({"os": "unknown"}, (Note.OS_UNKNOWN,)),
    ],
)
def test_licences_that_are_not_priced(changes: dict[str, Any], notes: tuple[Note, ...]) -> None:
    item = one_server(**changes)
    assert item.notes == notes and item.aws_on_demand == D("146.00")
    assert item.confidence is (Confidence.LOW if notes else Confidence.NORMAL)


def test_an_arm_server_with_an_unknown_system_is_priced_as_linux() -> None:
    item = one_server(os="unknown", architecture="arm64")
    assert item.target == "m7g.xlarge" and Note.OS_UNKNOWN in item.notes


def test_a_spot_server_has_the_on_demand_price() -> None:
    item = one_server(spot=True)
    assert item.aws_on_demand == D("146.00") and item.notes == (Note.SPOT,)


def test_a_scale_set_is_its_size_times_its_servers() -> None:
    workers = scale_set(id="s1/rg/workers", spot=False)  # three of 2 vCPU and 8 GiB on Arm
    item = only(move(paid("scale_sets", "workers", VM, "300"), scale_sets=[workers]))
    assert (item.kind, item.target, item.count) == (Kind.SCALE_SET, "m7g.large", 3)
    assert item.aws_on_demand == D("175.20")  # 3 x 0.08 x 730
    assert item.aws_savings_plan == D("131.40")  # 3 x 0.06 x 730
    # Last month it can have had more or fewer.
    assert item.reasons == (Reason.COUNT_CAN_DIFFER,)
    assert item.notes == (Note.ALLOCATED,) and item.confidence is Confidence.LOW


def test_an_empty_scale_set_does_not_look_free() -> None:
    workers = scale_set(id="s1/rg/workers", count=0)
    plan = move(paid("scale_sets", "workers", VM, "300"), scale_sets=[workers])
    assert only(plan).reasons == (Reason.NO_SERVERS, Reason.COUNT_CAN_DIFFER)
    assert only(plan).aws_on_demand is None
    assert plan.comparison.no_saving is NoSaving.NOTHING_COMPARED


# -- Disks ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "target", "price"),
    [
        ({}, "gp3", "8.00"),  # 100 x 0.08
        # 1,000 x 0.08 + 2,000 x 0.005 + 75 x 0.04
        ({"size_gib": 1000, "iops": 5000, "throughput_mibps": 200}, "gp3", "93.00"),
        # 750 MiB/s need the 3,000 IOPS that are included: 80 + 625 x 0.04
        ({"size_gib": 1000, "iops": 3000, "throughput_mibps": 750}, "gp3", "105.00"),
        # 1,000 MiB/s need 4,000 IOPS: 80 + 1,000 x 0.005 + 875 x 0.04
        ({"size_gib": 1000, "iops": 3000, "throughput_mibps": 1000}, "gp3", "120.00"),
        # The most of gp3: 80 + 77,000 x 0.005 + 1,875 x 0.04
        ({"size_gib": 1000, "iops": 80_000, "throughput_mibps": 2000}, "gp3", "540.00"),
        # 125 + 32,000 x 0.06 + 32,000 x 0.04 + 16,001 x 0.03
        ({"size_gib": 1000, "iops": 80_001, "throughput_mibps": 100}, "io2", "3805.03"),
        # 125 + 8,004 x 0.06, for the 2,001 MiB/s
        ({"size_gib": 1000, "iops": 5000, "throughput_mibps": 2001}, "io2", "605.24"),
        # 500 IOPS for each GiB: 100 x 0.08 + 47,000 x 0.005, then 12.5 + 1,920 + 18,001 x 0.04
        ({"iops": 50_000}, "gp3", "243.00"),
        ({"iops": 50_001}, "io2", "2652.54"),
        # A small disk still has the 3,000 IOPS.
        ({"size_gib": 4, "iops": 3000}, "gp3", "0.32"),
        ({"size_gib": 65_536}, "gp3", "5242.88"),
    ],
)
def test_the_volume_and_its_price(changes: dict[str, Any], target: str, price: str) -> None:
    item = one_disk(type="UltraSSD_LRS", **changes)
    assert (item.target, item.aws_on_demand) == (target, D(price))
    assert item.reasons == item.notes == () and item.aws_savings_plan is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"size_gib": 65_537}, Reason.TOO_LARGE),
        ({"size_gib": 1000, "iops": 256_001}, Reason.TOO_FAST),
        ({"size_gib": 1000, "throughput_mibps": 4001}, Reason.TOO_FAST),
        ({"iops": 100_001}, Reason.TOO_FAST),  # more than 1,000 for each GiB
        ({"iops": None}, Reason.PERFORMANCE_UNKNOWN),
        ({"throughput_mibps": None}, Reason.PERFORMANCE_UNKNOWN),
    ],
)
def test_disks_without_a_mapping(changes: dict[str, Any], reason: Reason) -> None:
    item = one_disk(type="PremiumV2_LRS", **changes)
    assert item.reasons == (reason,) and item.aws_on_demand is item.target is None


def test_the_most_of_io2() -> None:
    item = one_disk(type="UltraSSD_LRS", size_gib=1000, iops=256_000, throughput_mibps=4000)
    # 125 + 1,920 + 1,280 + 192,000 x 0.03
    assert (item.target, item.aws_on_demand) == ("io2", D("9085.00"))


def test_a_standard_disk_gets_what_gp3_includes() -> None:
    item = one_disk(type="StandardSSD_LRS", iops=6000, throughput_mibps=750)
    assert item.aws_on_demand == D("8.00") and item.notes == (Note.LOWER_PERFORMANCE,)
    for faster in ({"iops": 3001}, {"iops": 500, "throughput_mibps": 126}):
        assert one_disk(type="StandardSSD_LRS", **faster).notes == (Note.LOWER_PERFORMANCE,)
    unknown = one_disk(type="Standard_LRS", iops=None, throughput_mibps=None)
    assert unknown.aws_on_demand == D("8.00") and unknown.notes == ()


def test_notes_of_disks() -> None:
    assert one_disk(state="unattached").notes == (Note.UNATTACHED,)
    assert one_disk(state="unattached").aws_on_demand == D("8.00")
    assert one_disk(state="reserved").notes == ()


@pytest.mark.parametrize("kind", ["Premium_ZRS", "StandardSSD_ZRS"])
def test_a_disk_with_copies_in_several_zones_is_not_compared(kind: str) -> None:
    item = one_disk(type=kind)
    assert item.reasons == (Reason.ZONE_COPIES,) and item.aws_on_demand == D("8.00")


SHARED = ["s1/rg/a", "s1/rg/b"]


@pytest.mark.parametrize("kind", ["Premium_LRS", "StandardSSD_LRS"])
def test_a_disk_of_several_servers_becomes_io2(kind: str) -> None:
    item = one_disk(type=kind, attached_to=SHARED)
    assert (item.target, item.notes) == ("io2", (Note.SHARED,))
    assert item.aws_on_demand == D("42.50")  # 100 x 0.125 + 500 x 0.06
    assert one_disk(type=kind, attached_to=SHARED[:1]).target == "gp3"
    unknown = one_disk(type=kind, attached_to=SHARED, iops=None)
    assert unknown.reasons == (Reason.PERFORMANCE_UNKNOWN,)


# -- Databases --------------------------------------------------------------------------------


def test_postgresql_gets_the_cheapest_class_that_is_large_enough() -> None:
    plan = move(paid("databases", "pg", POSTGRESQL, "400"), databases=[flexible()])
    item = only(plan)
    # Not db.m6i.large, which is smaller and dearer, nor the cheap old ones.
    assert (item.target, item.multi_az) == ("db.r6g.large", False)
    assert item.aws_on_demand == D("185.70")  # 0.25 x 730 + 32 x 0.1
    # The bill does not show what else is in the cost of a database.
    assert item.notes == (Note.TODAY_HAS_BACKUPS,) and item.confidence is Confidence.LOW
    assert not item.reasons and item.aws_savings_plan is None
    # A plan is for servers only: a database costs the same in both totals.
    assert plan.comparison.aws_savings_plan == plan.comparison.aws_on_demand == D("185.70")


def test_high_availability_becomes_multi_az() -> None:
    item = one_database(flexible(high_availability=True))
    assert (item.target, item.multi_az) == ("db.m6i.large", True)
    assert item.aws_on_demand == D("444.40")  # 0.6 x 730 + 32 x 0.2


def test_only_a_burstable_size_gets_a_burstable_class() -> None:
    small = {"capacity": 1, "memory_gib": 2, "storage_gib": 32}
    assert one_database(flexible(tier="Burstable", **small)).target == "db.t3.medium"
    assert one_database(flexible(tier="GeneralPurpose", **small)).target == "db.r6g.large"


def test_mysql_has_no_standby_because_of_its_tier() -> None:
    item = one_database(flexible(kind="mysql", tier="BusinessCritical"))
    assert (item.target, item.multi_az) == ("db.m6i.large", False)
    assert item.aws_on_demand == D("222.20")  # 0.3 x 730 + 3.2


def test_the_smallest_storage() -> None:
    item = one_database(flexible(storage_gib=5))
    assert item.aws_on_demand == D("184.50")  # 182.50 + 20 x 0.1


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (flexible(nodes=2), Reason.CLUSTER),
        (flexible(state="stopped"), Reason.STOPPED),
        (flexible(memory_gib=None), Reason.SIZE_UNKNOWN),
        (flexible(capacity=None, capacity_unit=None), Reason.SIZE_UNKNOWN),
        (flexible(storage_gib=None), Reason.STORAGE_UNKNOWN),
        (flexible(capacity=5), Reason.TOO_LARGE),
        (db(storage_gib=None), Reason.STORAGE_UNKNOWN),  # Hyperscale
        (db(capacity=None, capacity_unit=None), Reason.SIZE_UNKNOWN),
        (member("orders", of="gone"), Reason.POOL_NOT_IN_FILE),
        (db(capacity=65), Reason.TOO_LARGE),
        (
            db(tier="DataWarehouse", sku="DW100c", capacity=None, capacity_unit=None),
            Reason.DATA_WAREHOUSE,
        ),
    ],
)
def test_databases_without_a_mapping(row: dict[str, Any], reason: Reason) -> None:
    item = one_database(row)
    assert item.reasons == (reason, Reason.NO_COST)
    assert item.aws_on_demand is item.target is None


def test_one_sql_database() -> None:
    plan = move(paid("databases", "sql/orders", SQL, "900"), databases=[db()])
    item = only(plan)
    # 2 vCores need 10.2 GiB, so db.m6i.large with 8 is too small.
    assert (item.id, item.target) == ("s1/rg/sql", "db.r6i.large")
    assert item.aws_on_demand == D("806.20")  # 1.1 x 730 + 32 x 0.1
    assert item.notes == (Note.CHECK_EDITION, Note.MAXIMUM_STORAGE, Note.TODAY_HAS_BACKUPS)
    assert item.confidence is Confidence.LOW and not item.reasons


def test_several_databases_and_a_pool_on_one_server_become_one_instance() -> None:
    plan = move(
        paid("databases", "sql/orders", SQL, "300"),
        paid("databases", "sql/pool", SQL, "400"),
        paid("databases", "sql/small", SQL, "15"),
        databases=[
            db(capacity=2, storage_gib=100),
            pool(tier="Standard", sku="StandardPool", capacity=100, capacity_unit="dtus")
            | {"storage_gib": 200},
            # In the pool: neither their size nor their storage counts again.
            member("a", storage_gib=250),
            member("b", storage_gib=250),
            db(
                "small", tier="Standard", sku="S0", capacity=10, capacity_unit="dtus", storage_gib=2
            ),
            db("other", on="sql2"),
        ],
    )
    first, second = plan.items
    # 2 + 1 + 0.1 vCores need 15.81 GiB: db.m6i.xlarge. 2 x 730 + 302 x 0.1
    assert (first.id, first.target) == ("s1/rg/sql", "db.m6i.xlarge")
    assert first.aws_on_demand == D("1490.20")
    assert first.today == D("715.00") and first.reasons == ()
    assert first.resources == tuple(f"s1/rg/sql/{n}" for n in ("a", "b", "orders", "pool", "small"))
    assert Note.ONE_SERVER in first.notes
    assert (second.id, second.reasons) == ("s1/rg/sql2", (Reason.NO_COST,))
    assert plan.data.databases_gb == D("334.00")  # 100 + 200 + 2 + 32


@pytest.mark.parametrize(
    ("tier", "dtus", "target"),
    [
        # 5.1 GiB for each of 100 or 125 DTU. Only the first two fit in 8 GiB.
        ("Basic", 5, "db.m6i.large"),
        ("Standard", 150, "db.m6i.large"),  # 7.65 GiB
        ("Standard", 200, "db.r6i.large"),  # 2 vCores, 10.2 GiB
        ("Standard", 201, "db.m6i.xlarge"),  # 2.01 vCores
        ("Premium", 250, "db.r6i.large"),  # 2 vCores
        ("Premium", 251, "db.r6i.xlarge"),
    ],
)
def test_dtus(tier: str, dtus: int, target: str) -> None:
    item = one_database(db(tier=tier, sku=tier, capacity=dtus, capacity_unit="dtus"))
    assert (item.target, item.multi_az) == (target, tier == "Premium")


@pytest.mark.parametrize(
    "row",
    [
        db(tier="BusinessCritical"),
        db(high_availability=True),
        managed(tier="BusinessCritical"),
        managed(high_availability=True),
    ],
)
def test_sql_with_standbys(row: dict[str, Any]) -> None:
    item = one_database(row)
    assert (item.target, item.multi_az) == ("db.r6i.large", True)
    assert item.aws_on_demand == D("1614.00")  # 2.2 x 730 + 32 x 0.25, the mirrored price


def test_one_premium_database_makes_the_whole_server_multi_az() -> None:
    premium = db("vip", tier="Premium", sku="P1", capacity=125, capacity_unit="dtus")
    item = one_database(db(capacity=1), premium)
    assert (item.target, item.multi_az) == ("db.r6i.large", True)


@pytest.mark.parametrize(
    ("row", "memory"),
    [
        (db(sku="GP_Gen5"), "5.1"),
        (db(sku="GP_S_Gen5"), "5.1"),
        (db(sku="HS_PRMS", tier="Hyperscale"), "5.1"),
        (db(sku="HS_MOPRMS", tier="Hyperscale"), "10.2"),
        (db(sku="BC_DC"), "4.5"),
        (pool(sku="HS_MOPRMS_4", tier="Hyperscale"), "10.2"),
        (managed(sku="GP_Gen5"), "5.1"),
        (managed(sku="GP_G8IM"), "7"),
        (managed(sku="BC_G8IH"), "13.6"),
        (db(sku="S0", tier="Standard", capacity=200, capacity_unit="dtus"), "5.1"),
        (db(sku="GP_Fsv2"), None),
        (managed(sku="GP_Gen9"), None),
    ],
)
def test_the_memory_of_each_vcore_depends_on_the_hardware(
    row: dict[str, Any], memory: str | None
) -> None:
    """The classes have 2 vCPU, and just enough or a little too little memory for 2 vCores."""
    need = 2 * D(memory or "5.1")
    body = services()
    body["databases"] = {
        "db.m6i.large": rds(f"2 {need - D('0.1')} x86_64 yes", sql_single="1", sql_multi="1"),
        "db.r6i.large": rds(f"2 {need} x86_64 yes", sql_single="2", sql_multi="2"),
    }
    item = only(move(databases=[row], prices=parsed(body)))
    assert item.target == "db.r6i.large"
    assert (Note.HARDWARE_UNKNOWN in item.notes) is (memory is None)


def test_a_managed_instance_is_one_instance() -> None:
    rows = [managed("one"), managed("two", capacity=4)]
    plan = move(
        paid("databases", "one", INSTANCE, "900"),
        paid("databases", "two", INSTANCE, "1800"),
        databases=rows,
    )
    assert [item.target for item in plan.items] == ["db.r6i.large", "db.r6i.xlarge"]
    assert not any(item.reasons for item in plan.items)
    assert only(move(databases=[managed(state="stopped")])).reasons[0] is Reason.STOPPED


def test_notes_of_databases() -> None:
    def notes(row: dict[str, Any]) -> set[Note]:
        usual = {Note.CHECK_EDITION, Note.MAXIMUM_STORAGE, Note.TODAY_HAS_BACKUPS}
        return set(one_database(row).notes) - usual

    assert notes(db(licence="BasePrice")) == {Note.NEW_LICENCE_COST}
    assert notes(db(serverless=True)) == {Note.SERVERLESS}
    assert notes(db(replicas=1, high_availability=True)) == set()
    assert notes(db(replicas=2, high_availability=True)) == {Note.REPLICAS}
    # 25 vCores need 127.5 GiB.
    assert notes(db(capacity=25)) == set()
    assert notes(db(capacity=26)) == {Note.ABOVE_STANDARD_EDITION}
    many = [db(f"d{n}") for n in range(30)]
    assert Note.MANY_DATABASES not in one_database(*many, pool()).notes
    assert Note.MANY_DATABASES in one_database(*many, member("one-more"), pool()).notes
    assert notes(db(storage_gib=16_384)) == set()
    assert notes(db(storage_gib=16_385)) == {Note.STORAGE_ABOVE_LIMIT}
    large = one_database(flexible(storage_gib=16_385))
    assert Note.STORAGE_ABOVE_LIMIT in large.notes and large.confidence is Confidence.LOW
    assert notes(flexible(iops=3000)) == set()
    assert notes(flexible(iops=3001)) == {Note.PERFORMANCE_NOT_INCLUDED}


def test_a_logical_server_is_compared_only_as_a_whole() -> None:
    both = [db("orders"), db("shop")]
    first = paid("databases", "sql/orders", SQL, "300")
    second = paid("databases", "sql/shop", SQL, "300")
    assert only(move(first, second, databases=both)).reasons == ()
    # One of the two has no cost, or was not there the whole month.
    assert only(move(first, databases=both)).reasons == (Reason.NO_COST,)
    both[1]["created_at"] = IN_NOVEMBER
    assert only(move(first, second, databases=both)).reasons == (Reason.NEW,)
    # A cost of zero in the bill is one that is known.
    free = paid("databases", "sql/shop", SQL, "0")
    both[1]["created_at"] = OLD
    assert only(move(first, free, databases=both)).reasons == ()
    # A new database in an old pool changes no price.
    pooled = [pool(), member("a", created_at=IN_NOVEMBER)]
    assert only(move(paid("databases", "sql/pool", SQL, "900"), databases=pooled)).reasons == ()


@pytest.mark.parametrize(
    ("row", "category"),
    [
        (flexible("x"), POSTGRESQL),
        (flexible("x", kind="mysql"), MYSQL),
        (managed("x"), INSTANCE),
        (db("x"), SQL),
        (db("x", tier="DataWarehouse"), "SQL Data Warehouse"),
        (db("x", tier="DataWarehouse"), "Azure Synapse Analytics"),
    ],
)
def test_the_categories_of_databases(row: dict[str, Any], category: str) -> None:
    cost = {"list": "databases", "id": row["id"], "category": category}
    plan = move(cost | {"amount": "300", "usd": "300"}, databases=[row])
    assert only(plan).today == D("300.00") and plan.not_analysed == ()


def test_only_a_database_server_can_be_stopped() -> None:
    assert Reason.STOPPED not in one_database(db(state="stopped")).reasons
    assert Reason.STOPPED in one_database(flexible(kind="mysql", state="stopped")).reasons


def test_a_data_warehouse_does_not_stop_the_databases_beside_it() -> None:
    warehouse = db("dw", tier="DataWarehouse", capacity=None, capacity_unit=None)
    plan = move(
        paid("databases", "sql/orders", SQL, "300"),
        paid("databases", "sql/dw", "Azure Synapse Analytics", "700"),
        databases=[db(), warehouse],
    )
    assert [item.reasons for item in plan.items] == [(), (Reason.DATA_WAREHOUSE,)]
    assert plan.totals[0].not_compared == D("700.00")


# -- Blob storage -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tier", "price"),
    [
        ("Hot", "3.00"),
        ("Premium", "3.00"),
        ("Untiered", "3.00"),
        ("Cool", "1.00"),
        ("Cold", "0.50"),
        ("Archive", "0.40"),
    ],
)
def test_each_tier_has_its_storage_class(tier: str, price: str) -> None:
    item = one_account(blobs=blobs(**{tier: 100}))
    assert item.aws_on_demand == D(price)
    premium = tier == "Premium"
    assert item.reasons == ((Reason.PREMIUM_STORAGE,) if premium else ())
    assert item.notes == (Note.TODAY_HAS_REQUESTS, *((Note.SLOWER_STORAGE,) if premium else ()))


def test_a_premium_account_is_not_compared_and_has_its_price() -> None:
    item = one_account(sku="Premium_ZRS", blobs=blobs(Hot=100))
    assert item.reasons == (Reason.PREMIUM_STORAGE,) and item.aws_on_demand == D("3.00")


def test_the_tiers_of_the_price_count_all_accounts() -> None:
    plan = move(storage_accounts=[account("a", 1500), account("b", 500)])
    # 1,000 x 0.03 + 1,000 x 0.02 = 50, by share
    assert [item.aws_on_demand for item in plan.items] == [D("37.50"), D("12.50")]


def test_an_account_with_several_tiers() -> None:
    item = one_account(blobs=blobs(Hot=100, Cool=100, Archive=0, P10=0))
    assert item.aws_on_demand == D("4.00") and item.reasons == ()


@pytest.mark.parametrize(
    ("sku", "second"),
    [
        ("Standard_LRS", False),
        ("Standard_ZRS", False),
        ("Standard_GRS", True),
        ("Standard_RAGRS", True),
        ("Standard_GZRS", True),
        ("Standard_RAGZRS", True),
    ],
)
def test_copies_in_a_second_region(sku: str, second: bool) -> None:
    item = one_account(sku=sku)
    assert item.reasons == ((Reason.SECOND_REGION,) if second else ())
    assert item.aws_on_demand == D("3.00")


@pytest.mark.parametrize(
    ("found", "reason"),
    [
        (None, Reason.SIZE_UNKNOWN),
        ([], Reason.NO_BLOBS),
        (blobs(Hot=0), Reason.NO_BLOBS),
        (blobs(Hot=100, Smart=1), Reason.TIER_NOT_MAPPED),
        (blobs(P30=100), Reason.TIER_NOT_MAPPED),  # disks of servers
        (blobs(Standard=100), Reason.TIER_NOT_MAPPED),
    ],
)
def test_accounts_without_a_price(found: list[Any] | None, reason: Reason) -> None:
    item = one_account(blobs=found)
    assert item.reasons == (reason,) and item.aws_on_demand is None


@pytest.mark.parametrize("sku", ["Standard_LRS", "Standard_ZRS"])
def test_a_cost_that_is_not_only_from_blobs_is_no_saving(sku: str) -> None:
    def costing(amount: str) -> AzureMovePlan:
        row = paid("storage_accounts", "images", STORAGE, amount)
        return move(row, storage_accounts=[account(sku=sku)])  # 3.00 on S3

    assert only(costing("3.75")).reasons == ()  # 3.00 is 0.8 of it
    plan = costing("3.76")  # file shares, or many requests
    assert only(plan).reasons == (Reason.COST_NOT_ONLY_BLOBS,)
    assert only(plan).aws_on_demand == D("3.00")
    assert plan.totals[0].not_compared == D("3.76")


# What a bill has and the AWS price has not. The file has one amount for each resource.


def billed_database(category: str, amount: str, row: dict[str, Any], **more: Any) -> AzureMovePlan:
    plan = move(paid("databases", row["name"], category, amount), databases=[row], **more)
    check(plan)
    assert plan.totals[0].total == D(amount)
    return plan


@pytest.mark.parametrize(
    ("row", "category", "amount"),
    [
        # 230.00 for the server, and 0.057 for each of the 9,400 IOPS above those that are free.
        (flexible(kind="mysql", storage_gib=100, iops=10_000), MYSQL, "765.80"),
        (flexible(storage_gib=100, iops=10_000), POSTGRESQL, "765.80"),
        (managed(storage_gib=1024, iops=6400), INSTANCE, "1077.05"),
    ],
)
def test_paid_speed_of_a_database_is_no_saving(
    row: dict[str, Any], category: str, amount: str
) -> None:
    plan = billed_database(category, amount, row)
    item = only(plan)
    assert item.reasons == (Reason.FASTER_THAN_PRICED,)
    assert Note.PERFORMANCE_NOT_INCLUDED in item.notes and item.aws_on_demand is not None
    assert plan.totals[0].not_compared == D(amount) and plan.totals[0].compared == 0
    assert plan.comparison.saving_on_demand is None
    # These AWS prices have 3,000 IOPS, so up to there both sides are for the same.
    assert only(billed_database(category, amount, row | {"iops": 3000})).reasons == ()
    assert only(billed_database(category, amount, row | {"iops": None})).reasons == ()
    # Without a cost it is only a note.
    assert only(move(databases=[row])).reasons == (Reason.NO_COST,)


@pytest.mark.parametrize(
    ("row", "category", "most"),
    [
        (flexible(storage_gib=399), POSTGRESQL, 3_000),
        (flexible(storage_gib=400), POSTGRESQL, 12_000),
        (flexible(kind="mysql", storage_gib=399), MYSQL, 3_000),
        (flexible(kind="mysql", storage_gib=400), MYSQL, 12_000),
        (managed(storage_gib=1024), INSTANCE, 3_000),
    ],
)
def test_the_speed_that_rds_includes(row: dict[str, Any], category: str, most: int) -> None:
    """What Azure charges for speed that AWS includes is a true difference."""
    slow = billed_database(category, "1000", row | {"iops": most})
    assert only(slow).reasons == () and slow.comparison.saving_on_demand is not None
    assert Note.PERFORMANCE_NOT_INCLUDED not in only(slow).notes
    fast = only(billed_database(category, "1000", row | {"iops": most + 1}))
    assert fast.reasons == (Reason.FASTER_THAN_PRICED,)
    assert Note.PERFORMANCE_NOT_INCLUDED in fast.notes


def test_one_fast_database_stops_the_whole_logical_server() -> None:
    rows = [db("orders"), db("shop", iops=3001)]
    costs_of_both = [paid("databases", f"sql/{one['name']}", SQL, "900") for one in rows]
    assert only(move(*costs_of_both, databases=rows)).reasons == (Reason.FASTER_THAN_PRICED,)


@pytest.mark.parametrize(("replicas", "compared"), [(0, True), (1, True), (2, False)])
def test_paid_replicas_that_have_no_price_are_no_saving(replicas: int, compared: bool) -> None:
    row = db(replicas=replicas, high_availability=replicas > 0, tier="Hyperscale")
    item = only(move(paid("databases", "sql/orders", SQL, "3000"), databases=[row]))
    assert item.reasons == (() if compared else (Reason.UNPRICED_REPLICAS,))


@pytest.mark.parametrize(
    ("kind", "version", "month", "paid_for"),
    [
        ("postgresql", "11", "2026-08", False),
        ("postgresql", "11", "2026-09", True),
        ("postgresql", "12", "2026-08", False),
        ("postgresql", "12", "2026-09", True),
        ("postgresql", "13", "2026-09", True),
        ("postgresql", "13", "2026-08", False),
        ("postgresql", "11.22", "2026-11", True),
        ("postgresql", "14", "2027-01", False),
        ("postgresql", "14", "2027-02", True),
        ("postgresql", "16", "2027-02", False),
        ("mysql", "5.7", "2026-10", True),
        ("mysql", "5.7.44", "2026-09", False),
        ("mysql", "8.0.21", "2027-01", False),
        ("mysql", "8.0.21", "2027-02", True),
        ("mysql", "8.4", "2027-02", False),
        ("mysql", None, "2027-02", False),
        ("sql_managed_instance", "13", "2027-02", False),
    ],
)
def test_extended_support_is_no_saving(
    kind: str, version: str | None, month: str, paid_for: bool
) -> None:
    row = flexible(kind=kind, engine_version=version)
    if kind == "sql_managed_instance":
        row = managed("pg", engine_version=version)
    category = {"mysql": MYSQL, "postgresql": POSTGRESQL}.get(kind, INSTANCE)
    year, number = map(int, month.split("-"))
    after = f"{year + number // 12}-{number % 12 + 1:02}-22T10:00:00Z"
    cost = costs([paid("databases", "pg", category, "900")]) | {"month": month}
    plan = move(subscriptions=[subscription("s1", cost)], databases=[row], collected_at=after)
    assert (only(plan).reasons == (Reason.EXTENDED_SUPPORT,)) is paid_for
    assert paid_for or not only(plan).reasons


def test_a_large_premium_disk_can_have_paid_bursting() -> None:
    def costing(amount: str, **changes: Any) -> AzureMovePlan:
        speed = {"iops": 5000, "throughput_mibps": 200}
        row = volume(**({"type": "Premium_LRS", "size_gib": 1024} | speed | changes))
        plan = move(paid("disks", "data", STORAGE, amount), disks=[row])
        check(plan)
        assert plan.totals[0].total == D(amount)
        return plan

    price = only(costing("130")).aws_on_demand
    assert price is not None
    limit = (price / D("0.65")).quantize(D("0.01"), rounding=ROUND_DOWN)
    usual = costing(str(limit))
    assert only(usual).reasons == ()
    assert only(usual).notes == (Note.TODAY_CAN_HAVE_BURSTING,)
    assert only(usual).confidence is Confidence.LOW
    assert usual.comparison.low_confidence_usd == usual.comparison.today_usd
    # 650 x 0.08 is 52.00, which is exactly 0.65 of 80.00.
    edge = {"size_gib": 650, "iops": 3000, "throughput_mibps": 125}
    assert only(costing("80", **edge)).reasons == ()
    assert only(costing("80.01", **edge)).reasons == (Reason.COST_NOT_ONLY_DISK,)
    # The fee for bursting and for its operations.
    more = costing(str(limit + D("34.41")))
    assert only(more).reasons == (Reason.COST_NOT_ONLY_DISK,)
    assert more.comparison.saving_on_demand is None
    # Azure has paid bursting only for Premium SSD above 512 GiB.
    for other in ({"size_gib": 512}, {"type": "PremiumV2_LRS"}, {"type": "StandardSSD_LRS"}):
        item = only(costing("130", **other))
        assert Note.TODAY_CAN_HAVE_BURSTING not in item.notes and item.reasons == ()
        assert item.confidence is Confidence.NORMAL
    assert Note.TODAY_CAN_HAVE_BURSTING in only(costing("130", size_gib=513)).notes
    without = only(move(disks=[volume(type="Premium_LRS", size_gib=1024)]))
    assert without.notes == () and without.confidence is Confidence.NORMAL


@pytest.mark.parametrize("tier", ["Hot", "Archive"])
def test_the_cost_of_a_storage_account_is_always_unsure(tier: str) -> None:
    """Requests, files and queues can be in it, below the limit for blobs too."""
    row = account(blobs=blobs(**{tier: 1000}))
    price = only(move(storage_accounts=[row])).aws_on_demand
    assert price is not None
    for rupees in (False, True):  # without dollars too
        paying = [paid("storage_accounts", "images", STORAGE, str(price))]
        paying = no_dollars(paying) if rupees else paying
        item = only(move(*paying, currency="INR" if rupees else "USD", storage_accounts=[row]))
        assert (item.reasons, item.confidence) == ((), Confidence.LOW)
    assert only(move(storage_accounts=[row])).confidence is Confidence.NORMAL  # no cost


def test_the_limits_are_in_dollars() -> None:
    """300 rupees are 3 dollars. The limit must not read them as 300 dollars, nor the reverse."""

    def in_rupees(amount: str, usd: str | None) -> tuple[Reason, ...]:
        row = paid("storage_accounts", "images", STORAGE, amount, usd or "0")
        rows = [row] if usd else no_dollars([row])
        return only(move(*rows, currency="INR", storage_accounts=[account()])).reasons

    assert in_rupees("300", "3") == ()
    assert in_rupees("3", "300") == (Reason.PRICE_FAR_BELOW_COST, Reason.COST_NOT_ONLY_BLOBS)
    assert in_rupees("300", None) == ()  # not known, and then there is no saving either


@pytest.mark.parametrize(("amount", "far"), [("730", False), ("730.01", True)])
def test_a_price_far_below_the_cost_is_not_plausible(amount: str, far: bool) -> None:
    plan = move(paid("servers", "web", VM, amount), servers=[vm()])  # 146.00 is 0.2 of 730
    assert only(plan).reasons == ((Reason.PRICE_FAR_BELOW_COST,) if far else ())
    assert only(plan).aws_on_demand == D("146.00")


def test_the_check_is_for_every_kind_of_item() -> None:
    plan = move(
        paid("servers", "web", VM, "5000"),
        paid("scale_sets", "workers", VM, "5000"),
        paid("disks", "data", STORAGE, "5000"),
        paid("databases", "pg", POSTGRESQL, "5000"),
        paid("storage_accounts", "images", STORAGE, "5000"),
        servers=[vm()],
        scale_sets=[scale_set(id="s1/rg/workers")],
        disks=[volume()],
        databases=[flexible()],
        storage_accounts=[account()],
    )
    assert len(plan.items) == 5
    assert all(Reason.PRICE_FAR_BELOW_COST in item.reasons for item in plan.items)


# -- Missing prices ---------------------------------------------------------------------------


def test_what_the_price_file_does_not_have_is_not_priced() -> None:
    body = services()
    without(body, "units", "disk", "gp3_gb_month")
    without(body, "units", "database", "single gp3_gb_month")
    without(body, "units", "bucket", "TimedStorage-ByteHrs")
    plan = move(
        disks=[volume()],
        databases=[flexible(), db(), flexible("ha", high_availability=True)],
        storage_accounts=[account()],
        prices=parsed(body),
    )
    # Only the storage of Multi-AZ is still there.
    priced = [item.id for item in plan.items if Reason.NOT_PRICED not in item.reasons]
    assert priced == ["s1/rg/ha"]
    assert plan.without_aws_price == 4
    assert plan.aws_on_demand == D("444.40")


def test_an_engine_without_any_class_is_not_priced() -> None:
    body = services()
    body["databases"] = {"db.m6i.large": rds("2 8 x86_64 yes", sql_multi="2")}
    assert only(move(databases=[db()], prices=parsed(body))).reasons[0] is Reason.NOT_PRICED


def test_windows_without_a_price_is_not_priced() -> None:
    linux_only = [instance("m7i.xlarge", 4, 16, "x86_64", linux="0.2")]
    file = {
        "region": MUMBAI,
        "currency": "USD",
        "storage_gp3_gb_month": "0.08",
        "instance_types": linux_only,
    }
    plan = move(servers=[vm(os="windows")], sizes=JsonPricingProvider.from_mapping(file))
    assert only(plan).reasons == (Reason.NOT_PRICED, Reason.NO_COST)


# -- Today's cost -----------------------------------------------------------------------------


def test_only_the_cost_of_the_service_itself_is_compared() -> None:
    plan = move(
        paid("servers", "web", VM, "500.10"),
        paid("servers", "web", "Bandwidth", "20.05"),
        paid("disks", "data", STORAGE, "30"),
        paid("disks", "data", VM, "1"),
        paid(None, None, VM, "70"),  # a server that is gone
        paid(None, None, "Bandwidth", "4"),
        servers=[vm()],
        disks=[volume()],
    )
    assert [item.today for item in plan.items] == [D("500.10"), D("30.00")]
    assert plan.not_analysed == (
        NotAnalysed("USD", VM, D("71.00")),
        NotAnalysed("USD", "Bandwidth", D("24.05")),
    )
    (total,) = plan.totals
    assert (total.total, total.compared) == (D("625.15"), D("530.10"))
    assert (total.not_compared, total.not_analysed) == (D("0.00"), D("95.05"))
    found = plan.comparison
    assert (found.items, found.today_usd) == (2, D("530.10"))
    assert (found.aws_on_demand, found.aws_savings_plan) == (D("154.00"), D("110.20"))
    assert (found.saving_on_demand, found.saving_savings_plan) == (D("376.10"), D("419.90"))
    check(plan)


@pytest.mark.parametrize(
    ("changes", "counted"),
    [
        ({"os": "windows"}, True),
        ({"os": "linux"}, False),
        ({"os": "windows", "sql_edition": "Standard", "sql_licence": "PAYG"}, False),
        ({"os": "windows", "name": "sql01"}, False),
        ({"os": "windows", "sql_edition": "Developer"}, True),
    ],
)
def test_the_category_of_licences(changes: dict[str, Any], counted: bool) -> None:
    """It holds Windows, but also SQL Server, Red Hat and SUSE, which the AWS price leaves out."""
    rows = [paid("servers", "web", VM, "500"), paid("servers", "web", LICENCES, "90")]
    plan = move(*rows, servers=[vm() | changes])
    assert only(plan).today == (D("590.00") if counted else D("500.00"))
    assert plan.totals[0].not_analysed == (D("0.00") if counted else D("90.00"))


def test_a_licence_alone_is_a_cost_of_the_server() -> None:
    plan = move(paid("servers", "web", LICENCES, "90"), servers=[vm(os="windows")])
    assert only(plan).today == D("90.00")


@pytest.mark.parametrize(
    ("amount", "compared"), [("0.01", True), ("0", False), ("-5", False), (None, False)]
)
def test_an_item_without_a_cost_is_not_compared(amount: str | None, compared: bool) -> None:
    rows = [paid("servers", "web", VM, amount)] if amount else []
    plan = move(*rows, servers=[vm()])
    assert only(plan).reasons == (() if compared else (Reason.NO_COST,))
    assert only(plan).aws_on_demand == D("146.00")
    check(plan)


def test_negative_amounts_stay_in_the_sums() -> None:
    plan = move(
        paid("servers", "web", VM, "100"),
        paid("servers", "old", VM, "-30"),
        paid(None, None, "Bandwidth", "-7.5"),
        servers=[vm(), vm("old")],
    )
    (total,) = plan.totals
    assert (total.total, total.compared) == (D("62.50"), D("100.00"))
    assert (total.not_compared, total.not_analysed) == (D("-30.00"), D("-7.50"))
    # A refund does not make the compared part larger than the whole.
    assert total.compared_share == 1
    # AWS costs more here, and the saving says so.
    assert plan.comparison.saving_on_demand == D("-46.00")
    check(plan)


def test_a_server_and_a_disk_with_the_same_id_have_their_own_cost() -> None:
    plan = move(
        paid("servers", "web", VM, "500"),
        paid("disks", "web", STORAGE, "30"),
        servers=[vm()],
        disks=[volume("web")],
    )
    assert [(item.kind, item.today) for item in plan.items] == [
        (Kind.SERVER, D("500.00")),
        (Kind.DISK, D("30.00")),
    ]


def test_a_logical_server_and_a_postgresql_server_with_the_same_name() -> None:
    plan = move(
        paid("databases", "sql/orders", SQL, "300"),
        paid("databases", "sql", POSTGRESQL, "200"),
        databases=[db(), flexible("sql")],
    )
    assert [(item.id, item.today) for item in plan.items] == [
        ("s1/rg/sql", D("200.00")),
        ("s1/rg/sql", D("300.00")),
    ]


# -- Currencies -------------------------------------------------------------------------------


def test_the_dollars_of_azure_are_used() -> None:
    plan = move(paid("servers", "web", VM, "42000", "500"), currency="INR", servers=[vm()])
    item = only(plan)
    assert (item.today, item.currency, item.today_usd) == (D("42000.00"), "INR", D("500.00"))
    assert plan.totals[0].currency == "INR" and plan.totals[0].total == D("42000.00")
    assert plan.comparison.saving_on_demand == D("354.00")


def test_the_share_is_added_over_the_currencies_in_dollars() -> None:
    def with_euros(amount: str, usd: str) -> AzureMovePlan:
        rupees = [paid("servers", "web", VM, "42000", "400")]
        euros = [paid("servers", "gpu", VM, amount, usd) | {"id": "s2/rg/gpu"}]
        return move(
            subscriptions=[
                subscription("s1", costs(rupees, "INR")),
                subscription("s2", costs(euros, "EUR")),
            ],
            servers=[vm(), vm(id="s2/rg/gpu", gpus=1)],
        )

    # 400 of 500 dollars. The amounts in rupees and euros would give another share.
    assert with_euros("99999", "100").comparison.no_saving is None
    plan = with_euros("1", "101")
    assert plan.comparison.no_saving is NoSaving.SHARE_TOO_SMALL
    assert [t.compared_share for t in plan.totals] == [D(0), D(1)]


def test_an_item_that_is_not_compared_needs_dollars_too() -> None:
    euros = no_dollars([paid("servers", "gpu", VM, "1") | {"id": "s2/rg/gpu"}])
    plan = move(
        subscriptions=[
            subscription("s1", costs([paid("servers", "web", VM, "500")])),
            subscription("s2", costs(euros, "EUR")),
        ],
        servers=[vm(), vm(id="s2/rg/gpu", gpus=1)],
    )
    assert plan.comparison.items == 1 and plan.comparison.no_saving is NoSaving.NO_USD


def test_each_subscription_has_its_own_month() -> None:
    """One without a cost has no month, whatever the order."""
    paying = subscription("s2", costs([paid("servers", "web", VM, "500") | {"id": "s2/rg/web"}]))
    plan = move(
        subscriptions=[subscription("s1", without_cost("no_data")), paying],
        servers=[vm(created_at=IN_NOVEMBER), vm(id="s2/rg/web", created_at=IN_NOVEMBER)],
    )
    assert [item.reasons for item in plan.items] == [(Reason.NO_COST,), (Reason.NEW,)]


def test_a_cost_of_zero_dollars_is_known() -> None:
    plan = move(
        paid("servers", "web", VM, "500"),
        paid("disks", "data", STORAGE, "0"),
        servers=[vm()],
        disks=[volume()],
    )
    assert plan.comparison.no_saving is None
    assert plan.comparison.saving_on_demand == D("354.00")


def test_the_part_of_the_cost_that_is_unsure() -> None:
    plan = move(
        paid("servers", "web", VM, "500"),
        paid("disks", "data", STORAGE, "10"),
        paid("servers", "gpu", VM, "50"),  # not compared
        servers=[vm(cpu=None), vm("gpu", gpus=1, cpu=None)],
        disks=[volume()],
    )
    assert plan.comparison.today_usd == D("510.00")
    assert plan.comparison.low_confidence_usd == D("500.00")
    sure = move(paid("disks", "data", STORAGE, "10"), disks=[volume()])
    assert sure.comparison.low_confidence_usd == D("0.00")


def test_without_dollars_there_is_no_saving() -> None:
    rows = no_dollars([paid("servers", "web", VM, "42000")])
    plan = move(*rows, currency="INR", servers=[vm()])
    found = plan.comparison
    assert only(plan).today_usd is found.today_usd is found.saving_on_demand is None
    assert found.saving_savings_plan is None and found.no_saving is NoSaving.NO_USD
    assert found.aws_on_demand == D("146.00") and plan.totals[0].compared == D("42000.00")
    check(plan)


def test_a_bill_in_dollars_needs_no_other_figure() -> None:
    plan = move(*no_dollars([paid("servers", "web", VM, "500")]), servers=[vm()])
    assert plan.comparison.saving_on_demand == D("354.00")


def in_two_currencies(dollars: bool) -> AzureMovePlan:
    rupees = [paid("servers", "web", VM, "42000", "500"), paid(None, None, "Bandwidth", "84", "1")]
    euros = [paid("servers", "web", VM, "400", "450") | {"id": "s2/rg/web"}]
    second = costs(euros if dollars else no_dollars(euros), "EUR")
    return move(
        subscriptions=[subscription("s1", costs(rupees, "INR")), subscription("s2", second)],
        servers=[vm(), vm(id="s2/rg/web")],
    )


def test_two_currencies_are_never_added() -> None:
    plan = in_two_currencies(dollars=True)
    assert [(t.currency, t.total, t.compared, t.not_analysed) for t in plan.totals] == [
        ("EUR", D("400.00"), D("400.00"), D("0.00")),
        ("INR", D("42084.00"), D("42000.00"), D("84.00")),
    ]
    # In dollars they can be: 950 - 2 x 146
    assert plan.comparison.saving_on_demand == D("658.00")
    check(plan)


def test_one_subscription_without_dollars_leaves_no_saving() -> None:
    plan = in_two_currencies(dollars=False)
    assert plan.comparison.no_saving is NoSaving.NO_USD
    assert plan.comparison.today_usd is None
    check(plan)


# -- The 80 percent rule ----------------------------------------------------------------------


@pytest.mark.parametrize(("other", "gap"), [("25", None), ("25.01", NoSaving.SHARE_TOO_SMALL)])
def test_a_saving_needs_80_percent_of_the_analysed_cost(other: str, gap: NoSaving | None) -> None:
    plan = move(
        paid("servers", "web", VM, "100"),
        paid("servers", "gpu", VM, other),
        paid(None, None, "Bandwidth", "9000"),  # not analysed, so not in the share
        servers=[vm(), vm("gpu", gpus=1)],
    )
    assert plan.comparison.no_saving is gap
    assert (plan.comparison.saving_on_demand is None) is (gap is not None)
    assert plan.comparison.aws_on_demand == D("146.00")
    assert plan.totals[0].compared_share == (D("0.8000") if gap is None else D("0.7999"))
    check(plan)


# -- The whole estate -------------------------------------------------------------------------


def test_an_empty_estate() -> None:
    plan = move()
    assert plan.items == plan.totals == plan.not_analysed == ()
    assert plan.aws_on_demand is plan.aws_savings_plan is None
    assert plan.comparison.no_saving is NoSaving.NOTHING_COMPARED
    assert plan.comparison.aws_on_demand is plan.comparison.today_usd is None
    assert plan.data.total_gb == 0 and plan.data.unknown_sizes == 0
    check(plan)


def test_a_subscription_without_a_cost() -> None:
    plan = move(
        subscriptions=[subscription("s1", without_cost("denied"), ("cost", "usage"))],
        servers=[vm()],
    )
    assert only(plan).reasons == (Reason.NO_COST,) and plan.totals == ()
    assert plan.aws_on_demand == D("146.00")
    assert plan.summary.unread == {"s1": ("cost", "usage")}
    assert plan.summary.without_cost == ("s1",)


def test_the_warnings_of_the_file_stay() -> None:
    plan = move(paid(None, None, VM, "5"), collected_at="2026-12-03T10:00:00Z")
    assert "month_not_final" in plan.summary.warnings["s1"]


def test_the_data_to_move() -> None:
    plan = move(
        disks=[volume(), volume("spare", state="unattached", size_gib=50)],
        databases=[
            flexible(nodes=3, storage_gib=10),
            pool(storage_gib=40),
            member("a", storage_gib=250),
            member("b", of="gone", storage_gib=7),
            flexible("unknown", storage_gib=None),
        ],
        storage_accounts=[
            account(blobs=blobs(Hot=1, Archive=2, P10=3)),
            account("unread", blobs=None),
        ],
    )
    data = plan.data
    assert (data.disks_gb, data.databases_gb, data.blobs_gb) == (D(150), D(77), D(6))
    assert (data.total_gb, data.unknown_sizes) == (D(233), 2)


def test_what_is_not_in_the_price_is_named() -> None:
    assert {"requests", "tools_and_downtime", "both_sides_at_the_same_time"} <= set(
        move().not_priced
    )


def set_clock(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now

    monkeypatch.setattr(price_snapshot, "datetime", Clock)


def test_a_test_price_is_never_customer_presentable(monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, NOW)
    assert move().customer_presentable
    fixture = JsonPricingProvider.from_path(FIXTURE)
    prices = parsed(document(fixture.region))
    plan = plan_azure_move(accept(valid()), prices, fixture, fixture.region)
    assert not plan.customer_presentable


def test_old_prices_are_not_customer_presentable(monkeypatch: pytest.MonkeyPatch) -> None:
    later = NOW + timedelta(days=30)
    old = services() | {"generated_at": "2026-12-01T00:00:00Z"}
    prices = parsed(old)
    set_clock(monkeypatch, later)
    assert SIZES.presentable and not prices.presentable
    assert not move(prices=prices).customer_presentable
    fresh = parsed(services(generated_at="2026-12-22T11:00:00Z"))
    set_clock(monkeypatch, NOW + timedelta(days=34, hours=18))
    assert fresh.presentable and not SIZES.presentable
    assert not move(prices=fresh).customer_presentable


def test_the_price_files_must_be_of_the_target() -> None:
    file = accept(valid())
    with pytest.raises(ValueError, match="target Region"):
        plan_azure_move(file, PRICES, SIZES, SINGAPORE)
    with pytest.raises(ValueError, match="target Region"):
        plan_azure_move(file, parsed(document(SINGAPORE)), SIZES, MUMBAI)


# -- Random estates and the committed prices --------------------------------------------------


def random_estate(seed: int, size: int) -> dict[str, Any]:
    """`size` servers, and the other lists in proportion."""
    pick = random.Random(seed)  # noqa: S311 - repeatable test data

    def maybe(value: Any) -> Any:
        return pick.choice((value, value, None))

    def figures() -> dict[str, Any] | None:
        average, p95, maximum = sorted(round(pick.uniform(0, 100), 2) for _ in range(3))
        hours = pick.choice((1, 100, 319, 320, 336))
        return maybe(usage(hours=hours, average=average, p95=p95, maximum=maximum))

    def named(name: str, number: int) -> dict[str, Any]:
        return {"id": f"s{number % 3 + 1}/rg/{name}{number}", "name": f"{name}{number}"}

    def machine() -> dict[str, Any]:
        size = pick.choice(((None, None), (1, 0.5), (2, 8), (16, 128), (64, 256), (900, 90_000)))
        return {
            "vcpus": size[0],
            "memory_gib": size[1],
            "architecture": pick.choice(("x64", "x64", "arm64", None)),
            "gpus": pick.choice((0, 0, 0, 1)),
            "os": pick.choice(("windows", "linux", "unknown")),
            "licence": pick.choice((None, "Windows_Server", "RHEL_BYOS")),
            "spot": pick.random() < 0.1,
        }

    created = (OLD, IN_NOVEMBER, "2026-12-20T00:00:00Z", None)
    servers = [
        server(
            **named("x", n),
            **machine(),
            state=pick.choice(("running", "running", "stopped", "deallocated", "other")),
            image=maybe("RedHat/RHEL/9"),
            sql_edition=None,
            sql_licence=None,
            created_at=pick.choice(created),
            cpu=figures(),
            memory=figures(),
        )
        for n in range(size)
    ]
    sets = [
        scale_set(**named("set", n), **machine(), count=pick.choice((0, 1, 10_000)))
        for n in range(size * 2 // 5)
    ]
    kinds = ("Standard_LRS", "StandardSSD_ZRS", "Premium_LRS", "PremiumV2_LRS", "UltraSSD_LRS")
    disks = [
        disk(
            **named("x", n),  # the same IDs as the servers
            type=pick.choice(kinds),
            size_gib=pick.choice((1, 4, 128, 32_767, 65_536, 1_000_000)),
            iops=maybe(pick.choice((0, 500, 20_000, 160_000, 400_000))),
            throughput_mibps=maybe(pick.choice((0, 100, 900, 4000, 10_000))),
            state=pick.choice(("attached", "unattached", "reserved")),
            attached_to=[],
            created_at=pick.choice(created),
        )
        for n in range(size * 4)
    ]
    databases = [random_database(pick, n, created) for n in range(size)]
    tiers = ("Hot", "Cool", "Cold", "Archive", "Premium", "Untiered", "P10", "Standard", "New")
    accounts = [
        storage_account(
            **named("store", n),
            sku=pick.choice(("Standard_LRS", "Standard_RAGZRS")),
            blobs=maybe(
                [
                    {"tier": tier, "size_bytes": pick.choice((0, 1, 10**12, 10**18))}
                    for tier in pick.sample(tiers, pick.randrange(4))
                ]
            ),
        )
        for n in range(size)
    ]
    return {
        "servers": servers,
        "scale_sets": sets,
        "disks": disks,
        "databases": databases,
        "storage_accounts": accounts,
    }


def random_database(pick: random.Random, n: int, created: tuple[str | None, ...]) -> dict[str, Any]:
    kind = pick.choice(("sql_database", "sql_database", "sql_pool", "sql_managed_instance"))
    kind = pick.choice((kind, "postgresql", "mysql"))
    key = n % 3 + 1
    on = f"s{key}/rg/logical{n % 40}" if kind in ("sql_database", "sql_pool") else f"s{key}/rg"
    row = {
        "id": f"{on}/{kind}{n}",
        "name": f"d{n}",
        "kind": kind,
        "state": pick.choice(("online", "ready", "stopped", None)),
        "tier": pick.choice(("Basic", "Premium", "GeneralPurpose", "Burstable", "DataWarehouse")),
        "capacity": pick.choice((0.5, 2, 5, 125, 1_000_000)),
        "capacity_unit": pick.choice(("vcores", "dtus")),
        "storage_gib": pick.choice((None, 0, 0.01, 32, 1_000_000)),
        "high_availability": pick.random() < 0.3,
        "created_at": pick.choice(created),
    }
    if kind in ("postgresql", "mysql"):
        row["memory_gib"] = pick.choice((None, 2, 64))
        row["nodes"] = pick.choice((1, 1, 3)) if kind == "postgresql" else 1
    if pick.random() < 0.2:
        row |= {"capacity": None, "capacity_unit": None}
        if kind == "sql_database":
            # Often a pool that is not in the file.
            row["pool_id"] = f"{on}/sql_pool{pick.randrange(200)}"
    return database(**row)


def random_costs(seed: int, lists: dict[str, Any], limit: int = 50_000) -> list[dict[str, Any]]:
    """Three subscriptions: rupees with dollars, euros without, and no cost at all."""
    pick = random.Random(seed)  # noqa: S311 - repeatable test data
    categories = (VM, LICENCES, STORAGE, SQL, INSTANCE, POSTGRESQL, MYSQL, "Bandwidth")
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for category in categories:
        for name, entries in lists.items():
            for entry in entries:
                if len(rows[entry["id"][:2]]) < limit - 10 and pick.random() < 0.7:
                    amount = f"{pick.uniform(-50, 5000):.10f}"
                    row = {"list": name, "id": entry["id"], "category": category}
                    rows[entry["id"][:2]].append(row | {"amount": amount, "usd": amount})
        rows["s1"].append(paid(None, None, category, "12.3456789"))
    return [
        subscription("s1", costs(rows["s1"], "INR")),
        subscription("s2", costs(no_dollars(rows["s2"]), "EUR")),
        subscription("s3", without_cost("no_data")),
    ]


@pytest.fixture(scope="module")
def committed() -> dict[str, Any]:
    folder = COMMITTED.parent
    return {
        "prices": load_service_prices(COMMITTED / f"{MUMBAI}.json"),
        "sizes": load_snapshot(folder / f"price_snapshots/{MUMBAI}.json"),
    }


@pytest.mark.parametrize("seed", range(25))
def test_a_random_estate_keeps_the_sums(seed: int, committed: dict[str, Any]) -> None:
    lists = random_estate(seed, 60)
    subscriptions = random_costs(seed, lists)
    used = committed if seed % 2 else {}
    plan = move(subscriptions=subscriptions, **lists, **used)
    check(plan)
    # Every resource is in exactly one item.
    listed = sorted((name, entry["id"]) for name, rows in lists.items() for entry in rows)
    assert sorted((str(i.kind), one) for i in plan.items for one in i.resources) == listed
    billed = [
        (s["cost"]["currency"], sum(D(row["amount"]) for row in s["cost"]["resources"]))
        for s in subscriptions[:2]
    ]
    assert [(t.currency, t.total) for t in plan.totals] == [
        (currency, amount.quantize(D("0.01"))) for currency, amount in sorted(billed)
    ]
    turned = {name: rows[::-1] for name, rows in lists.items()}
    again = move(subscriptions=subscriptions, **turned, **used)
    for one in fields(AzureMovePlan):
        assert getattr(plan, one.name) == getattr(again, one.name), one.name


@pytest.mark.benchmark
def test_the_largest_estate_takes_bounded_time(committed: dict[str, Any]) -> None:
    lists = random_estate(1, 5000)
    assert [len(rows) for rows in lists.values()] == [5000, 2000, 20_000, 5000, 5000]
    # As much cost as the 20 MiB of a file have room for.
    file = valid() | lists | {"subscriptions": random_costs(1, lists, 15_000)}
    inventory = accept(file)
    started = time.process_time()
    plan = plan_azure_move(inventory, committed["prices"], committed["sizes"], MUMBAI)
    seconds = time.process_time() - started
    print(f"largest estate: {seconds:.2f} s")
    assert len(plan.items) > 30_000
    assert seconds < 15
