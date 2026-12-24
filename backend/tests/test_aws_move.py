"""Moving an AWS estate to another Region or account (docs/aws-move.md).

The two price files here are SYNTHETIC, with round numbers, so that every expected figure can be
checked by hand and a price refresh changes no test. The committed files are used for invariants.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import fields, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.aws_inventory import (
    Adjustment,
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
)
from migrateiq.core.aws_move import (
    MAX_BOTH_SIDES_DAYS,
    MAX_REAL_TO_LIST,
    MIN_PRICED_SHARE,
    MIN_REAL_TO_LIST,
    NOT_PRICED_NEEDS,
    SAME_REGION_NOT_PRICED,
    AffectedCommitment,
    Blocker,
    BlockerKind,
    BlockerNote,
    Estimate,
    EstimateGap,
    EstimateNote,
    MoveChoices,
    MoveItem,
    MovePlan,
    NoEstimate,
    Note,
    Reason,
    Service,
    ServiceTotal,
    TiedTo,
    TransferStatus,
    no_estimate,
    plan_move,
)
from migrateiq.core.price_snapshot import SCHEMA_VERSION, seal
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.service_prices import (
    DATABASE_COLUMNS,
    EC2_COLUMNS,
    S3_USAGE,
    Deployment,
    ServicePrices,
    load_service_prices,
    parse_service_prices,
)

COMMITTED = Path(__file__).resolve().parents[1] / "src/migrateiq/core/service_prices"
MUMBAI, SINGAPORE, LONDON = "ap-south-1", "ap-southeast-1", "eu-west-2"
NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
GIB = 2**30
D = Decimal

COMPUTE = "Amazon Elastic Compute Cloud - Compute"
EC2_OTHER = "EC2 - Other"
RDS = "Amazon Relational Database Service"
S3 = "Amazon Simple Storage Service"


# -- Price files ------------------------------------------------------------------------------


def _row(price: str, columns: tuple[str, ...]) -> str:
    return " ".join([price] + ["-"] * (len(columns) - 1))


def ec2_row(price: str) -> str:
    return _row(price, EC2_COLUMNS)


def db_row(price: str) -> str:
    return _row(price, DATABASE_COLUMNS)


def document(region: str, factor: int = 1, **changes: Any) -> dict[str, Any]:
    """Prices of `factor` times the round numbers below."""

    def usd(value: str) -> str:
        return format(D(value) * factor, "f")

    def flat(items: dict[str, str]) -> dict[str, list[list[str]]]:
        return {item: [["0", usd(price)]] for item, price in items.items()}

    ec2 = {
        "m5.large": {"RunInstances": "0.1", "RunInstances:0002": "0.2", "size": "2 8 x86_64 yes"},
        "m7i.large": {"RunInstances": "0.11", "size": "2 8 x86_64 yes"},
        "m7i.xlarge": {"RunInstances": "0.22", "size": "4 16 x86_64 yes"},
        "m7g.large": {"RunInstances": "0.08", "size": "2 8 arm64 yes"},
        "t3.large": {"RunInstances": "0.05", "size": "2 8 x86_64 yes"},
        "g5.xlarge": {"RunInstances": "1", "size": "4 16 x86_64 yes"},
    }
    databases = {
        "db.t3.medium": {
            "0002 single": "0.1",
            "0002 multi": "0.2",
            "0021 single": "0.12",
            "0021 io_optimized": "0.15",
            "size": "2 4 x86_64 yes",
        },
        "db.m5d.large": {
            "0002 cluster": "0.9",
            "0014 cluster": "0.9",
            "size": "2 8 x86_64 yes",
        },
        "db.m6i.large": {"0002 single": "0.3", "size": "2 8 x86_64 yes"},
    }
    body = {
        "schema_version": SCHEMA_VERSION,
        "source": "aws-price-list",
        "region": region,
        "currency": "USD",
        "generated_at": "2026-12-22T00:00:00Z",
        "price_list_version": "20261222000154",
        "offer_versions": dict.fromkeys(
            (
                "AmazonRDS",
                "AmazonS3",
                "AmazonS3GlacierDeepArchive",
                "AWSDataTransfer",
                "AWSELB",
                "AmazonEFS",
                "AmazonVPC",
                "SavingsPlans",
            ),
            "20261222000000",
        ),
        "columns": {"ec2": list(EC2_COLUMNS), "databases": list(DATABASE_COLUMNS)},
        "ec2": {
            name: {k: v if k == "size" else ec2_row(usd(v)) for k, v in rows.items()}
            for name, rows in ec2.items()
        },
        "databases": {
            name: {k: v if k == "size" else db_row(usd(v)) for k, v in rows.items()}
            for name, rows in databases.items()
        },
        "units": {
            "disk": flat(
                {
                    "gp2_gb_month": "0.1",
                    "gp3_gb_month": "0.08",
                    "gp3_iops_month": "0.005",
                    "gp3_mibps_month": "0.04",
                    "io1_gb_month": "0.125",
                    "io1_iops_month": "0.06",
                    "io2_gb_month": "0.125",
                    "standard_gb_month": "0.05",
                    "st1_gb_month": "0.045",
                }
            )
            | {
                "io2_iops_month": [
                    ["0", usd("0.06")],
                    ["32000", usd("0.04")],
                    ["64000", usd("0.03")],
                ]
            },
            "database": flat(
                {
                    "single gp2_gb_month": "0.1",
                    "single gp3_gb_month": "0.1",
                    "multi gp3_gb_month": "0.2",
                    "single io1_gb_month": "0.12",
                    "single io1_iops_month": "0.1",
                    "cluster io1_gb_month": "0.3",
                    "cluster io1_iops_month": "0.3",
                    "aurora storage_gb_month": "0.1",
                    "aurora io_optimized_storage_gb_month": "0.25",
                }
            ),
            "bucket": {
                "TimedStorage-ByteHrs": [["0", usd("0.03")], ["1000", usd("0.02")]],
                "TimedStorage-SIA-ByteHrs": [["0", usd("0.01")]],
                "TimedStorage-GlacierByteHrs": [["0", usd("0.004")]],
            },
            "transfer": {
                target: [["0", "0.09"], ["1000", "0.05"]]
                for target in REGION_NAMES
                if target != region
            },
            "load_balancer": {},
            "nat_gateway": {},
            "public_address": {},
            "file_system": {},
        },
        "coverage_gaps": [],
    }
    for path, value in changes.items():
        *groups, name = path.split("__")
        place: Any = body
        for group in groups:
            place = place[group]
        place[name] = value
    return body


def without(body: dict[str, Any], *path: str, gap: str | None = None) -> dict[str, Any]:
    """`body` without one entry, and with a gap that gives `gap` as the reason."""
    place = body
    for step in path[:-1]:
        place = place[step]
    del place[path[-1]]
    if gap:
        item = " ".join(path[1:] if path[0] == "units" else path)
        body["coverage_gaps"].append({"item": item, "reason": gap})
    return body


def parsed(body: dict[str, Any]) -> ServicePrices:
    return parse_service_prices(json.loads(json.dumps(seal(body))), now=NOW)


SOURCE = parsed(document(MUMBAI))
TARGET = parsed(document(SINGAPORE, 2))
PRICES = {MUMBAI: SOURCE, SINGAPORE: TARGET, LONDON: parsed(document(LONDON))}


# -- Inventory --------------------------------------------------------------------------------


def server(number: int = 1, **changes: Any) -> AwsServer:
    base = AwsServer(
        id=f"i-{number:017x}",
        name=None,
        region=MUMBAI,
        state="running",
        type="m5.large",
        platform="Linux/UNIX",
        operation="RunInstances",
        tenancy="default",
        lifecycle="on-demand",
        launched_at=NOW,
        cpu=None,
        memory=None,
    )
    return replace(base, **changes)


def disk(number: int = 1, **changes: Any) -> Disk:
    base = Disk(f"vol-{number:017x}", MUMBAI, "gp2", 100, 300, None, "in-use", ())
    return replace(base, **changes)


def database(name: str = "orders", **changes: Any) -> Database:
    base = Database(
        id=name,
        kind="instance",
        cluster_id=None,
        region=MUMBAI,
        engine="mysql",
        engine_version="8.0.40",
        status="available",
        class_name="db.t3.medium",
        multi_az=False,
        licence="general-public-license",
        storage_type="gp3",
        storage_gib=50.0,
        iops=3000,
        throughput_mibps=125,
        cpu=None,
    )
    return replace(base, **changes)


def cluster(name: str = "main", **changes: Any) -> Database:
    aurora = {
        "kind": "cluster",
        "engine": "aurora-postgresql",
        "class_name": None,
        "storage_type": "aurora",
        "storage_gib": 200.0,
        "iops": None,
        "throughput_mibps": None,
        "status": "available",
    }
    return database(name, **aurora | changes)


def member(name: str, of: str = "main", **changes: Any) -> Database:
    aurora = {
        "cluster_id": of,
        "engine": "aurora-postgresql",
        "storage_type": "aurora",
        "storage_gib": None,
        "iops": None,
        "throughput_mibps": None,
    }
    return database(name, **aurora | changes)


def bucket(name: str = "images", gb: int = 100, **changes: Any) -> Bucket:
    base = Bucket(name, MUMBAI, (BucketStorage("StandardStorage", gb * GIB),), 10)
    return replace(base, **changes)


def commitment(**changes: Any) -> Commitment:
    base = Commitment(
        kind="reserved_server",
        region=MUMBAI,
        description="m5.large",
        product="Linux/UNIX",
        count=2,
        hourly_commitment=None,
        payment="No Upfront",
        ends_at=datetime(2027, 6, 1, tzinfo=UTC),
    )
    return replace(base, **changes)


def line(service: str, usage: str, amount: str, region: str = MUMBAI, **changes: Any) -> CostLine:
    return replace(CostLine(region, service, usage, D(amount), D(amount), D(1)), **changes)


NO_BILL = Cost("denied", None, None, (), (), ())


def bill(*lines: CostLine, adjustments: tuple[Adjustment, ...] = ()) -> Cost:
    return Cost("available", "2026-11", "USD", lines, adjustments, ())


def inventory(**changes: Any) -> AwsInventory:
    base = AwsInventory(
        collector_version="1.0.0",
        label="Production",
        collected_at=NOW,
        regions=(
            RegionStatus(MUMBAI, ()),
            RegionStatus(LONDON, ()),
            RegionStatus(SINGAPORE, ()),
        ),
        servers=(),
        disks=(),
        databases=(),
        buckets=(),
        commitments=(),
        cost=NO_BILL,
    )
    return replace(base, **changes)


def choices(**changes: Any) -> MoveChoices:
    values = {
        "source_regions": (MUMBAI,),
        "target_region": SINGAPORE,
        "same_account": True,
        "both_sides_days": 0,
    }
    return MoveChoices(**values | changes)


def move(
    *, prices: dict[str, ServicePrices] | None = None, to: MoveChoices | None = None, **parts: Any
) -> MovePlan:
    return plan_move(inventory(**parts), prices or PRICES, to or choices())


def only(plan: MovePlan) -> MoveItem:
    (item,) = plan.items
    return item


def total(plan: MovePlan, service: Service, region: str = MUMBAI) -> ServiceTotal:
    (row,) = [r for r in plan.services if (r.service, r.region) == (service, region)]
    return row


def target_file(*path: str, gap: str | None = None) -> dict[str, ServicePrices]:
    return PRICES | {SINGAPORE: parsed(without(document(SINGAPORE, 2), *path, gap=gap))}


def amount(row: ServiceTotal) -> Decimal | None:
    return row.estimated_target.amount if row.estimated_target else None


OTHER_ACCOUNT = choices(target_region=MUMBAI, same_account=False)


# -- The choices ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "wrong",
    [
        {"source_regions": ()},
        {"source_regions": (MUMBAI, MUMBAI)},
        {"target_region": "mars-north-1"},
        {"target_region": MUMBAI},  # the same place in the same account is not a move
        {"both_sides_days": -1},
        {"both_sides_days": MAX_BOTH_SIDES_DAYS + 1},
        {"both_sides_days": True},
        {"both_sides_days": 1.5},
    ],
)
def test_choices_that_make_no_sense_are_refused(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="move"):
        choices(**wrong)


def test_a_source_region_must_be_in_the_file() -> None:
    with pytest.raises(ValueError, match="move"):
        move(to=choices(source_regions=("eu-west-1",)))


def test_the_price_files_must_be_there_and_be_of_their_region() -> None:
    with pytest.raises(ValueError, match="price"):
        move(prices={MUMBAI: SOURCE})
    with pytest.raises(ValueError, match="price"):
        move(prices={SINGAPORE: TARGET}, servers=(server(),))
    with pytest.raises(ValueError, match="price"):
        move(prices={MUMBAI: TARGET, SINGAPORE: TARGET}, servers=(server(),))
    # A source Region with nothing in it needs no prices.
    assert move(prices={SINGAPORE: TARGET}).items == ()


# -- 1. Monthly prices ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "today"),
    [
        ({}, "73.00"),  # 0.1 x 730
        ({"operation": "RunInstances:0002"}, "146.00"),
        ({"state": "pending"}, "73.00"),
    ],
)
def test_a_server_costs_its_hours(changes: dict[str, Any], today: str) -> None:
    item = only(move(servers=(server(**changes),)))
    assert (item.today, item.target) == (D(today), D(today) * 2)
    assert item.reasons == ()


@pytest.mark.parametrize("state", ["stopped", "stopping"])
def test_a_stopped_server_has_nothing_to_pay_but_can_still_be_blocked(state: str) -> None:
    prices = target_file("ec2", "m5.large")
    plan = move(prices=prices, servers=(server(state=state),))
    assert (only(plan).today, only(plan).target, only(plan).notes) == (0, 0, (Note.STOPPED,))
    assert [b.name for b in plan.blockers] == ["m5.large"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"lifecycle": "spot"}, Reason.SPOT),
        ({"lifecycle": "other"}, Reason.OTHER_LIFECYCLE),
        ({"tenancy": "dedicated"}, Reason.TENANCY),
        ({"tenancy": "host"}, Reason.TENANCY),
        ({"operation": "RunInstances:0006"}, Reason.TODAY_NOT_PRICED),  # with SQL Server
        ({"type": "never.heard"}, Reason.TODAY_NOT_PRICED),
    ],
)
def test_a_server_we_cannot_price_says_why_and_is_not_zero(
    changes: dict[str, Any], reason: Reason
) -> None:
    plan = move(servers=(server(**changes),))
    item = only(plan)
    assert item.today is None and item.target is None
    assert reason in item.reasons
    assert plan.blockers == ()  # not knowing a type is not the same as the target not selling it
    assert total(plan, Service.SERVERS).not_compared == 1


@pytest.mark.parametrize(
    ("changes", "today"),
    [
        ({}, "10.00"),  # gp2: 100 x 0.1
        ({"type": "gp3", "iops": 3000, "throughput_mibps": 125}, "8.00"),
        # 8 + 1,000 x 0.005 + 100 x 0.04
        ({"type": "gp3", "iops": 4000, "throughput_mibps": 225}, "17.00"),
        ({"type": "io1", "iops": 1000}, "72.50"),  # 12.5 + 60
        # 12.5 + 32,000 x 0.06 + 32,000 x 0.04 + 6,000 x 0.03
        ({"type": "io2", "iops": 70_000}, "3392.50"),
        ({"type": "st1", "size_gib": 500}, "22.50"),
        ({"state": "available", "attached_to": ()}, "10.00"),
    ],
)
def test_a_disk_costs_its_size_and_its_paid_performance(
    changes: dict[str, Any], today: str
) -> None:
    item = only(move(disks=(disk(**changes),)))
    assert (item.today, item.target) == (D(today), D(today) * 2)


@pytest.mark.parametrize("kind", ["gp3", "io1", "io2"])
def test_a_disk_without_its_performance_is_not_priced(kind: str) -> None:
    item = only(move(disks=(disk(type=kind, iops=None),)))
    assert (item.today, item.target, item.reasons) == (None, None, (Reason.SIZE_UNKNOWN,))


def test_a_magnetic_disk_says_that_its_requests_are_left_out() -> None:
    item = only(move(disks=(disk(type="standard"),)))
    assert (item.today, item.notes) == (D("5.00"), (Note.REQUESTS_NOT_INCLUDED,))


def test_a_deleted_disk_costs_nothing_and_has_no_data() -> None:
    plan = move(disks=(disk(state="deleting"), disk(2, state="deleted")))
    assert [(i.today, i.notes) for i in plan.items] == [(0, (Note.DELETED,))] * 2
    assert plan.data[0].total_gb == 0


@pytest.mark.parametrize(
    ("changes", "today", "notes"),
    [
        ({}, "78.00", ()),  # 73 + 50 x 0.1
        ({"multi_az": True}, "156.00", ()),  # 146 + 50 x 0.2
        ({"status": "stopped"}, "5.00", (Note.STOPPED,)),
        ({"status": "deleting"}, "0", (Note.DELETED,)),
        ({"storage_type": "io1", "iops": 1000}, "179.00", ()),  # 73 + 6 + 100
        ({"iops": 12_000}, "78.00", (Note.PERFORMANCE_NOT_INCLUDED,)),
        ({"throughput_mibps": 500}, "78.00", (Note.PERFORMANCE_NOT_INCLUDED,)),
    ],
)
def test_a_database_costs_its_hours_and_its_storage(
    changes: dict[str, Any], today: str, notes: tuple[Note, ...]
) -> None:
    item = only(move(databases=(database(**changes),)))
    assert (item.today, item.target, item.notes) == (D(today), D(today) * 2, notes)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"engine": "custom-oracle-ee"}, Reason.TODAY_NOT_PRICED),
        ({"class_name": "db.never.heard"}, Reason.TODAY_NOT_PRICED),
        ({"storage_gib": None}, Reason.SIZE_UNKNOWN),
        ({"storage_type": None}, Reason.SIZE_UNKNOWN),
        ({"storage_type": "io1", "iops": None}, Reason.SIZE_UNKNOWN),
        ({"storage_type": "future"}, Reason.TODAY_NOT_PRICED),
    ],
)
def test_a_database_with_an_unpriced_part_has_no_price(
    changes: dict[str, Any], reason: Reason
) -> None:
    item = only(move(databases=(database(**changes),)))
    assert item.today is None and item.target is None and reason in item.reasons


def by_id(plan: MovePlan) -> dict[tuple[str, bool], MoveItem]:
    return {(item.id, item.cluster): item for item in plan.items}


def test_aurora_has_servers_on_the_instances_and_storage_on_the_cluster() -> None:
    found = by_id(move(databases=(cluster(), member("a"), member("b"))))
    assert found["a", False].today == found["b", False].today == D("87.60")  # 0.12 x 730
    assert found["main", True].today == D("20.00")  # 200 x 0.1
    assert found["main", True].notes == (Note.REQUESTS_NOT_INCLUDED,)


def test_aurora_io_optimized_has_its_own_prices_and_no_request_charge() -> None:
    io = "aurora-iopt1"
    # Older files can say it on the cluster only.
    rows = (cluster(storage_type=io), member("a", storage_type=io), member("b"))
    found = by_id(move(databases=rows))
    assert found["a", False].today == found["b", False].today == D("109.50")  # 0.15 x 730
    assert (found["main", True].today, found["main", True].notes) == (D("50.00"), ())


def test_an_aurora_instance_can_say_it_is_io_optimized_itself() -> None:
    found = by_id(move(databases=(cluster(), member("a", storage_type="aurora-iopt1"))))
    assert found["a", False].today == D("109.50")
    # Two instances without a cluster have nothing to do with each other.
    alone = member("a", cluster_id=None, storage_type="aurora-iopt1")
    found = by_id(move(databases=(alone, member("b", cluster_id=None))))
    assert (found["a", False].today, found["b", False].today) == (D("109.50"), D("87.60"))


@pytest.mark.parametrize("of", ["gone", None])
def test_an_aurora_instance_without_its_cluster_says_so(of: str | None) -> None:
    plan = move(databases=(member("a", cluster_id=of),))
    assert (only(plan).today, only(plan).notes) == (D("87.60"), (Note.CLUSTER_NOT_IN_FILE,))
    assert plan.data[0].unknown_sizes == 1


def test_aurora_serverless_hours_are_not_guessed() -> None:
    plan = move(databases=(cluster(), member("a", class_name="db.serverless")))
    item = by_id(plan)["a", False]
    assert (item.today, item.target, item.reasons) == (None, None, (Reason.SERVERLESS,))
    assert plan.blockers == ()


def multi_az_cluster(**changes: Any) -> tuple[Database, ...]:
    shared = {
        "engine": "mysql",
        "class_name": "db.m5d.large",
        "storage_type": "io1",
        "storage_gib": 100.0,
        "iops": 1000,
    }
    whole = cluster("trio", multi_az=True, **shared | changes)
    return (whole, *(member(f"trio-{n}", "trio", **shared) for n in range(3)))


def test_a_multi_az_cluster_is_priced_once_for_its_three_servers() -> None:
    plan = move(databases=multi_az_cluster())
    found = by_id(plan)
    assert found["trio", True].today == D("987.00")  # 657 + 30 + 300
    for number in range(3):
        one = found[f"trio-{number}", False]
        assert (one.today, one.notes) == (0, (Note.PRICED_WITH_CLUSTER,))
    assert plan.data[0].databases_gb == 100


def test_a_multi_az_cluster_without_a_class_is_not_priced_as_storage_only() -> None:
    plan = move(databases=multi_az_cluster(class_name=None)[:1])
    assert (only(plan).today, only(plan).reasons) == (None, (Reason.SIZE_UNKNOWN,))


def test_a_server_of_a_cluster_that_is_not_in_the_file_is_not_priced() -> None:
    plan = move(databases=multi_az_cluster()[1:])
    assert {i.reasons for i in plan.items} == {(Reason.CLUSTER_NOT_IN_FILE,)}
    assert plan.data[0].databases_gb == 100  # once, although three servers report it


def test_buckets_share_the_tiers_of_their_region() -> None:
    # Together 2,000 GB: 1,000 x 0.03 + 1,000 x 0.02 = 50, in proportion to the size.
    plan = move(buckets=(bucket("a", 500), bucket("b", 1500)))
    assert [i.today for i in plan.items] == [D("12.50"), D("37.50")]
    assert total(plan, Service.BUCKETS).list_today == D("50.00")


def test_overheads_count_in_the_tiers_of_the_class_they_are_charged_at() -> None:
    storage = (
        BucketStorage("StandardStorage", 1000 * GIB),
        BucketStorage("GlacierS3ObjectOverhead", 100 * GIB),
        BucketStorage("GlacierStorage", 1000 * GIB),
    )
    plan = move(buckets=(bucket(storage=storage),))
    assert only(plan).today == D("36.00")  # 30 + 100 x 0.02 + 4
    assert plan.data[0].buckets_gb == 2000  # an overhead is not data that moves


def test_buckets_of_two_regions_share_the_tiers_at_the_target() -> None:
    plan = move(
        buckets=(bucket("a", 1000), bucket("b", 1000, region=LONDON)),
        to=choices(source_regions=(MUMBAI, LONDON)),
    )
    assert plan.list_today == D("60.00")  # 2 x 30
    assert plan.list_target == D("100.00")  # 2 x (30 + 20)


@pytest.mark.parametrize(
    ("changes", "today", "reasons", "notes"),
    [
        ({"storage": (), "objects": 0}, D(0), (), (Note.EMPTY,)),
        ({"storage": (), "objects": None}, None, (Reason.NOT_MEASURED,), ()),
        ({"storage": (), "objects": 5}, None, (Reason.SIZE_UNKNOWN,), ()),
        (
            {"storage": (BucketStorage("FutureStorage", GIB),)},
            None,
            (Reason.TODAY_NOT_PRICED, Reason.TARGET_NOT_PRICED),
            (),
        ),
        ({"storage": (BucketStorage("FutureStorage", 0),)}, D(0), (), (Note.EMPTY,)),
    ],
)
def test_awkward_buckets(changes: dict[str, Any], today: Any, reasons: Any, notes: Any) -> None:
    item = only(move(buckets=(bucket(**changes),)))
    assert (item.today, item.reasons, item.notes) == (today, reasons, notes)


def test_only_the_chosen_regions_move() -> None:
    plan = move(servers=(server(), server(2, region=LONDON)))
    assert [i.region for i in plan.items] == [MUMBAI]


def test_totals_compare_only_what_has_both_prices() -> None:
    prices = target_file("ec2", "m7i.large")
    plan = move(prices=prices, servers=(server(), server(2, type="m7i.large")))
    row = total(plan, Service.SERVERS)
    assert (row.list_today, row.list_target) == (D("73.00"), D("146.00"))
    assert (row.compared, row.not_compared) == (1, 1)
    assert (plan.list_today, plan.list_target) == (D("73.00"), D("146.00"))


def test_money_is_rounded_once_at_the_end() -> None:
    # 1 GiB of st1 is 0.045 a month: three lines of 0.05, and a total of 0.135.
    plan = move(disks=tuple(disk(n, type="st1", size_gib=1) for n in range(3)))
    assert [i.today for i in plan.items] == [D("0.05")] * 3
    assert plan.list_today == D("0.14")


# -- 1b. The real bill ------------------------------------------------------------------------

BILL = bill(
    line(COMPUTE, "APS3-BoxUsage:m5.large", "50"),
    line(COMPUTE, "APS3-SpotUsage:m5.large", "7"),
    line(COMPUTE, "APS3-DataTransfer-Out-Bytes", "3"),
    line(EC2_OTHER, "APS3-EBS:VolumeUsage.gp2", "8"),
    line(EC2_OTHER, "APS3-NatGateway-Hours", "30"),
    line(EC2_OTHER, "APS3-EBS:SnapshotUsage", "2"),
    line(RDS, "APS3-InstanceUsage:db.t3.medium", "40"),
    line(RDS, "APS3-RDS:GP3-Storage", "4"),
    line(RDS, "APS3-RDS:ChargedBackupUsage", "1"),
    line(S3, "APS3-TimedStorage-ByteHrs", "2.5"),
    line(S3, "APS3-Requests-Tier1", "0.5"),
    line("AWS Lambda", "APS3-Lambda-GB-Second", "11"),
    line("AmazonCloudWatch", "EUW2-CW:Alarm", "6", LONDON),
    line("Amazon Route 53", "HostedZone", "1.5", "global"),
    line("Tax thing", "x", "0.25", "NoRegion"),
    adjustments=(Adjustment("Credit", D(-20)), Adjustment("Credit", D(-5))),
)
ESTATE: dict[str, Any] = {
    "servers": (server(),),
    "disks": (disk(),),
    "databases": (database(),),
    "buckets": (bucket(),),
}


def test_the_real_cost_is_carried_over_by_the_ratio_of_list_prices() -> None:
    plan = move(**ESTATE, cost=BILL)
    rows = {r.service: r for r in plan.services}
    assert {s: (r.real_today, amount(r)) for s, r in rows.items()} == {
        Service.SERVERS: (D("50.00"), D("100.00")),
        Service.DISKS: (D("8.00"), D("16.00")),
        Service.DATABASES: (D("44.00"), D("88.00")),
        Service.BUCKETS: (D("2.50"), D("5.00")),
    }
    assert {r.priced_share for r in rows.values()} == {D(1)}


def test_a_cost_without_move_pricing_is_named_and_never_dropped() -> None:
    plan = move(**ESTATE, cost=BILL)
    assert plan.bill is not None
    assert [(r.region, r.service, r.cost) for r in plan.bill.not_analysed] == [
        (MUMBAI, EC2_OTHER, D("32.00")),
        (MUMBAI, "AWS Lambda", D("11.00")),
        (MUMBAI, COMPUTE, D("10.00")),
        ("global", "Amazon Route 53", D("1.50")),
        (MUMBAI, RDS, D("1.00")),
        (MUMBAI, S3, D("0.50")),
        ("NoRegion", "Tax thing", D("0.25")),
    ]
    assert plan.bill.staying == D("6.00")
    analysed = sum(r.real_today for r in plan.services)
    rest = sum(r.cost for r in plan.bill.not_analysed)
    assert analysed + rest + plan.bill.staying == plan.bill.total == D("166.75")
    assert plan.bill.adjustments == {"Credit": D("-25.00")}  # apart: never inside a total


def test_the_net_cost_is_used_only_when_every_line_has_one() -> None:
    net = line(COMPUTE, "BoxUsage:m5.large", "50", net_amortized=D(40))
    gross = line(EC2_OTHER, "EBS:VolumeUsage.gp2", "10", net_amortized=None)
    plan = move(**ESTATE, cost=bill(net))
    assert plan.bill is not None and plan.bill.after_discounts
    assert total(plan, Service.SERVERS).real_today == D("40.00")
    plan = move(**ESTATE, cost=bill(net, gross))
    assert plan.bill is not None and not plan.bill.after_discounts
    assert total(plan, Service.SERVERS).real_today == D("50.00")


def unpriced_servers(count: int) -> tuple[AwsServer, ...]:
    return tuple(server(100 + n, operation="RunInstances:0006") for n in range(count))


def test_too_small_a_priced_share_gives_no_estimate() -> None:
    assert D("0.8") == MIN_PRICED_SHARE
    cost = bill(line(COMPUTE, "BoxUsage:m5.large", "250"))
    priced = tuple(server(n) for n in range(4))
    row = total(move(servers=priced + unpriced_servers(1), cost=cost), Service.SERVERS)
    assert (row.priced_share, amount(row)) == (D("0.8"), D("500.00"))
    row = total(move(servers=priced + unpriced_servers(2), cost=cost), Service.SERVERS)
    assert row.estimated_target is None and row.estimate_gap is EstimateGap.SHARE_TOO_SMALL
    assert row.real_today == D("250.00")


def test_the_share_is_measured_by_size_and_not_by_number() -> None:
    # Nine servers of 2 vCPU with a price, and one of 4 vCPU without: 18 of 22.
    small = tuple(server(n) for n in range(9))
    cost = bill(line(COMPUTE, "BoxUsage:m5.large", "700"))
    large = server(99, type="m7i.xlarge", operation="RunInstances:0006")
    row = total(move(servers=(*small, large), cost=cost), Service.SERVERS)
    assert (row.priced_share, row.estimate_gap) == (D("0.8182"), None)
    two = (*small, large, replace(large, id=server(98).id))
    row = total(move(servers=two, cost=cost), Service.SERVERS)
    assert (row.priced_share, row.estimate_gap) == (D("0.6923"), EstimateGap.SHARE_TOO_SMALL)


def test_the_share_of_databases_counts_every_server_and_the_storage() -> None:
    cost = bill(line(RDS, "InstanceUsage:db.t3.medium", "300"))
    priced = tuple(database(f"p{n}") for n in range(4))  # 8 vCPU, 200 GB

    def share(**changes: Any) -> Decimal | None:
        other = database("other", engine="custom", **changes)
        plan = move(databases=(*priced, other), cost=cost)
        return total(plan, Service.DATABASES).priced_share

    assert share(storage_gib=1.0) == D("0.8")  # 8 of 10
    assert share(storage_gib=1.0, multi_az=True) == D("0.6667")  # 8 of 12
    assert share(storage_gib=200.0) == D("0.5")  # 200 of 400 GB
    trio = {"kind": "cluster", "storage_gib": 1.0, "storage_type": "io1", "iops": 1}
    assert share(**trio) == D("0.5714")  # 8 of 14


@pytest.mark.parametrize(
    ("service", "parts"),
    [
        (Service.SERVERS, {"servers": (server(), server(2, type="never.heard"))}),
        (Service.DATABASES, {"databases": (database(), database("b", class_name="db.no.no"))}),
        (Service.DATABASES, {"databases": (database(), database("b", storage_gib=None))}),
        (Service.DATABASES, {"databases": (database(), member("a", "gone"))}),
        (Service.DATABASES, {"databases": (database(), member("a", "gone", engine="mysql"))}),
        (Service.BUCKETS, {"buckets": (bucket(), bucket("b", storage=(), objects=5))}),
    ],
)
def test_something_of_unknown_size_stops_the_estimate(
    service: Service, parts: dict[str, Any]
) -> None:
    row = total(move(**parts, cost=BILL), service)
    assert (row.estimated_target, row.estimate_gap) == (None, EstimateGap.SIZE_UNKNOWN)


def test_a_bucket_that_was_not_measured_is_counted_and_in_no_figure() -> None:
    new = [bucket(f"new-{n}", storage=(), objects=None) for n in range(2)]
    empty = bucket("empty", storage=(), objects=0)
    plan = move(buckets=(bucket(), empty, *new), cost=BILL)
    row = total(plan, Service.BUCKETS)
    assert plan.gaps.buckets_not_measured == plan.data[0].unknown_sizes == 2
    assert (row.compared, row.not_compared) == (2, 2)
    assert (row.list_today, row.priced_share, row.estimate_gap) == (D("3.00"), D(1), None)


PLAN = commitment(
    kind="savings_plan", region=None, description="Compute", count=None, hourly_commitment=D(1)
)


@pytest.mark.parametrize(
    ("real", "found", "warned"),
    [
        ("65.69", (), True),
        ("65.70", (), False),  # 73 x 0.9
        ("65.69", (commitment(region=LONDON),), True),
        ("65.69", (commitment(kind="reserved_database"),), True),
        # This one explains it, and follows the servers to the other Region.
        ("65.69", (PLAN,), False),
        # Half off: 0.01 USD an hour explains 7.30 of the 73.00.
        ("58.40", (replace(PLAN, hourly_commitment=D("0.01")),), False),
        ("58.39", (replace(PLAN, hourly_commitment=D("0.01")),), True),
        # The only server is covered in full, so half of the price at most.
        ("29.20", (commitment(count=1),), False),
        ("29.19", (commitment(count=9),), True),
        ("47.45", (commitment(description="m5.medium", count=1),), False),
        ("47.44", (commitment(description="m5.medium", count=1),), True),
        ("65.69", (commitment(description="r5.large"),), True),
    ],
)
def test_a_discount_that_the_file_does_not_explain_is_a_warning(
    real: str, found: tuple[Commitment, ...], warned: bool
) -> None:
    cost = bill(line(COMPUTE, "BoxUsage:m5.large", real))
    row = total(move(servers=(server(),), cost=cost, commitments=found), Service.SERVERS)
    assert row.estimated_target is not None
    unknown = EstimateNote.UNKNOWN_DISCOUNT_MAY_NOT_MOVE in row.estimated_target.notes
    assert unknown is warned


def test_a_reservation_explains_the_discount_of_a_database_too() -> None:
    cost = bill(line(RDS, "InstanceUsage:db.t3.medium", "50"))
    for count in (0, 1):
        found = (commitment(kind="reserved_database", description="db.t3.medium"),) * count
        plan = move(databases=ESTATE["databases"], cost=cost, commitments=found)
        estimate = total(plan, Service.DATABASES).estimated_target
        assert estimate is not None
        assert (EstimateNote.UNKNOWN_DISCOUNT_MAY_NOT_MOVE in estimate.notes) is (count == 0)


def test_an_unexplained_discount_is_for_servers_and_databases_only() -> None:
    plan = move(**ESTATE, cost=BILL)
    notes = {r.service: r.estimated_target.notes for r in plan.services if r.estimated_target}
    unknown = (EstimateNote.UNKNOWN_DISCOUNT_MAY_NOT_MOVE,)
    assert notes == {
        Service.SERVERS: unknown,
        Service.DATABASES: unknown,
        Service.DISKS: (),
        Service.BUCKETS: (),
    }


@pytest.mark.parametrize(
    ("real", "gap"),
    [
        ("14.59", EstimateGap.BILL_FAR_FROM_LIST),
        ("14.60", None),  # 73 x 0.2
        ("91.25", None),  # 73 x 1.25
        ("91.26", EstimateGap.BILL_FAR_FROM_LIST),
    ],
)
def test_a_bill_far_from_the_list_prices_gives_no_estimate(
    real: str, gap: EstimateGap | None
) -> None:
    assert (D("0.2"), D("1.25")) == (MIN_REAL_TO_LIST, MAX_REAL_TO_LIST)
    cost = bill(line(COMPUTE, "BoxUsage:m5.large", real))
    row = total(move(servers=(server(),), cost=cost), Service.SERVERS)
    assert (row.estimate_gap, row.estimated_target is None) == (gap, gap is not None)


def plan_of(description: str) -> Commitment:
    return commitment(
        kind="savings_plan", region=None, description=description, hourly_commitment=D(1)
    )


@pytest.mark.parametrize(
    ("found", "same_account", "warned"),
    [
        (commitment(), True, {Service.SERVERS}),
        (commitment(region=LONDON), True, set()),
        (commitment(kind="reserved_database"), True, {Service.DATABASES}),
        (plan_of("EC2Instance"), True, {Service.SERVERS}),
        (plan_of("Compute"), True, set()),  # it follows the servers
        (plan_of("Compute"), False, {Service.SERVERS}),
        (plan_of("Database"), False, {Service.DATABASES}),
        (plan_of("SageMaker"), False, set()),
        (plan_of("Future"), False, {Service.SERVERS, Service.DATABASES}),
    ],
)
def test_an_estimate_carries_the_warning_about_a_discount_that_stays_behind(
    found: Commitment, same_account: bool, warned: set[Service]
) -> None:
    to = choices(same_account=same_account)
    full = bill(
        line(COMPUTE, "BoxUsage:m5.large", "73"),
        line(EC2_OTHER, "EBS:VolumeUsage.gp2", "10"),
        line(RDS, "InstanceUsage:db.t3.medium", "78"),
        line(S3, "TimedStorage-ByteHrs", "3"),
    )
    plan = move(**ESTATE, cost=full, commitments=(found,), to=to)
    note = (EstimateNote.DISCOUNT_MAY_NOT_MOVE,)
    notes = {r.service: r.estimated_target.notes for r in plan.services if r.estimated_target}
    assert notes == {service: note if service in warned else () for service in list(Service)[:4]}


def test_an_estimate_says_when_the_commitments_were_not_read() -> None:
    plan = move(**ESTATE, cost=BILL, regions=(RegionStatus(MUMBAI, ("commitments",)),))
    unread = (EstimateNote.COMMITMENTS_UNREAD, EstimateNote.UNKNOWN_DISCOUNT_MAY_NOT_MOVE)
    assert total(plan, Service.SERVERS).estimated_target == Estimate(D("100.00"), unread)
    assert total(plan, Service.DATABASES).estimated_target == Estimate(D("88.00"), unread)
    assert total(plan, Service.DISKS).estimated_target == Estimate(D("16.00"), ())


@pytest.mark.parametrize(
    ("service", "usage", "analysed"),
    [
        *(
            (RDS, usage, True)
            for usage in (
                "InstanceUsage:db.t3.medium",
                "InstanceUsageIOOptimized:db.r6g.large",
                "Multi-AZUsage:db.t3.medium",
                "MirrorUsage:db.m5.large",
                "Multi-AZClusterUsage:db.m5d.large",
                "RDS:GP2-Storage",
                "RDS:Multi-AZ-GP3-Storage",
                "RDS:Mirror-PIOPS-Storage",
                "RDS:Multi-AZCluster-PIOPS",
                "RDS:PIOPS-Storage-IO2",
                "RDS:IO2-PIOPS",
                "RDS:StorageUsage",
                "Aurora:StorageUsage",
                "Aurora:IO-OptimizedStorageUsage",
            )
        ),
        (RDS, "RDS:GP3-PIOPS", False),
        (RDS, "RDS:GP3-Throughput", False),
        (RDS, "Aurora:StorageIOUsage", False),
        (RDS, "Aurora:ServerlessV2Usage", False),
        (RDS, "UnusedBox:db.t3.medium", False),
        (EC2_OTHER, "EBS:VolumeUsage", True),
        (EC2_OTHER, "EBS:VolumeP-IOPS.io2.tier2", True),
        (EC2_OTHER, "EBS:VolumeP-Throughput.gp3", True),
        (EC2_OTHER, "EBS:VolumeIOUsage", False),
        (COMPUTE, "BoxUsage", True),
        (COMPUTE, "UnusedBox:m5.large", False),
        ("Amazon S3 Glacier Deep Archive", "TimedStorage-GDA-ByteHrs", True),
        (S3, "TimedStorage-Future", False),
    ],
)
@pytest.mark.parametrize("prefix", ["", "APS3-", "EU-"])
def test_which_usage_the_items_stand_for(
    prefix: str, service: str, usage: str, analysed: bool
) -> None:
    plan = move(cost=bill(line(service, prefix + usage, "5")))
    assert plan.bill is not None
    assert (len(plan.services), len(plan.bill.not_analysed)) == ((1, 0) if analysed else (0, 1))


def test_the_share_also_counts_money_and_not_only_servers() -> None:
    # Nine small servers have both prices, and one that costs more than all of them has not.
    prices = target_file("ec2", "g5.xlarge")
    servers = tuple(server(n) for n in range(9)) + (server(99, type="g5.xlarge"),)
    cost = bill(line(COMPUTE, "BoxUsage:m5.large", "50"))
    row = total(move(prices=prices, servers=servers, cost=cost), Service.SERVERS)
    assert row.priced_share == D("0.4737")  # 0.9 / 1.9
    assert row.estimate_gap is EstimateGap.SHARE_TOO_SMALL


def test_what_is_billed_apart_does_not_lower_the_share() -> None:
    servers = (server(), server(2, lifecycle="spot"), server(3, tenancy="host"))
    row = total(move(servers=servers, cost=BILL), Service.SERVERS)
    assert (row.priced_share, amount(row)) == (D(1), D("100.00"))


@pytest.mark.parametrize(
    ("parts", "gap"),
    [
        ({"servers": (server(),), "cost": NO_BILL}, EstimateGap.NO_BILL),
        (
            {"servers": (server(),), "cost": bill(line("AWS Lambda", "x", "1"))},
            EstimateGap.NO_REAL_COST,
        ),
        ({"cost": BILL}, EstimateGap.NOTHING_TO_COMPARE),
        ({"servers": (server(state="stopped"),), "cost": BILL}, EstimateGap.STOPPED),
        (
            {"servers": (server(state="stopped"), server(2, lifecycle="spot")), "cost": BILL},
            EstimateGap.NOTHING_TO_COMPARE,
        ),
        (
            {"servers": (server(state="shutting-down"),), "cost": BILL},
            EstimateGap.NOTHING_TO_COMPARE,
        ),
        (
            {
                "servers": (server(),),
                "cost": BILL,
                "regions": (RegionStatus(MUMBAI, ("servers",)),),
            },
            EstimateGap.PART_UNREAD,
        ),
    ],
)
def test_no_estimate_without_a_sound_base(parts: dict[str, Any], gap: EstimateGap) -> None:
    row = total(move(**parts), Service.SERVERS)
    assert (row.estimated_target, row.estimate_gap) == (None, gap)


@pytest.mark.parametrize(
    ("servers", "disks", "reason"),
    [
        ("80", "20", None),  # exactly the share that is needed
        ("79", "21", NoEstimate.SHARE_TOO_SMALL),
        ("80", "-20", None),  # a line below zero does not count
        ("0", "0", NoEstimate.NO_REAL_COST),
        ("0", "20", NoEstimate.SHARE_TOO_SMALL),
    ],
)
def test_the_whole_move_needs_an_estimate_for_most_of_the_real_cost(
    servers: str, disks: str, reason: NoEstimate | None
) -> None:
    """The bill has disks that are gone, so they have no estimate."""
    cost = bill(
        line(COMPUTE, "APS3-BoxUsage:m5.large", servers),
        line(EC2_OTHER, "APS3-EBS:VolumeUsage.gp2", disks),
    )
    plan = move(servers=(server(),), cost=cost)
    assert no_estimate(plan) is reason
    assert no_estimate(move(servers=(server(),))) is NoEstimate.NO_BILL


def test_a_bucket_without_its_region_stops_the_estimate_for_buckets() -> None:
    plan = move(**ESTATE | {"buckets": (bucket(), bucket("lost", region=None))}, cost=BILL)
    assert total(plan, Service.BUCKETS).estimate_gap is EstimateGap.PART_UNREAD
    assert total(plan, Service.DISKS).estimate_gap is None


# -- 2. Blockers ------------------------------------------------------------------------------


def blocker(**changes: Any) -> Blocker:
    base = Blocker(BlockerKind.SERVER_TYPE, MUMBAI, "m5.large", "RunInstances", ("i",), None, ())
    return replace(base, **changes)


def test_a_type_the_target_does_not_list_is_a_blocker_with_the_closest_alternative() -> None:
    plan = move(prices=target_file("ec2", "m5.large"), servers=(server(2), server(1)))
    # Not t3.large (cheaper, but burstable), m7g.large (another architecture) or m7i.xlarge.
    assert plan.blockers == (
        blocker(resources=(server(1).id, server(2).id), alternative="m7i.large"),
    )
    assert {i.reasons for i in plan.items} == {(Reason.NOT_OFFERED,)}
    assert {(i.today, i.target) for i in plan.items} == {(D("73.00"), None)}


@pytest.mark.parametrize(
    ("kind", "size", "alternative"),
    [
        ("t2.large", "2 8 x86_64 yes", "t3.large"),
        ("m5.xlarge", "4 16 x86_64 yes", "m7i.xlarge"),  # never g5.xlarge
        ("m5.2xlarge", "8 32 x86_64 yes", None),  # nothing is as large
        ("m5d.large", "2 8 x86_64 yes", None),  # its local disk would be lost
        ("m5.metal", "2 8 x86_64 yes", None),
        ("p5.xlarge", "2 8 x86_64 yes", None),  # its accelerator would be lost
        ("m1.large", "2 8 x86_64 no", None),  # an old family with a local disk
        ("r3.large", "2 8 x86_64 yes", None),
        ("m6g.large", "2 8 arm64 yes", "m7g.large"),
        ("m6g.large", "2 8 - yes", None),
        ("m6g.large", "2 - arm64 yes", None),
        ("m6g.large", "- 8 arm64 yes", None),
    ],
)
def test_an_alternative_is_never_smaller_or_of_another_kind(
    kind: str, size: str, alternative: str | None
) -> None:
    body = document(MUMBAI)
    body["ec2"][kind] = {"RunInstances": ec2_row("0.1"), "size": size}
    plan = move(prices=PRICES | {MUMBAI: parsed(body)}, servers=(server(type=kind),))
    assert [(b.name, b.alternative) for b in plan.blockers] == [(kind, alternative)]


@pytest.mark.parametrize(
    ("other", "size", "chosen"),
    [
        ("m6i.large", "2 8 x86_64 yes", True),
        ("m6i.large", "2 8 x86_64 -", True),
        ("m6i.large", "2 8 x86_64 no", False),  # AWS calls it a previous generation
        ("m4.large", "2 8 x86_64 yes", False),  # AWS does not, but it is
        ("m7i-flex.large", "2 8 x86_64 yes", False),
        ("m6i.metal", "2 8 x86_64 yes", False),
        ("m6i.large", "2 7 x86_64 yes", False),
        ("m6i.large", "1 8 x86_64 yes", False),
    ],
)
def test_which_types_can_be_an_alternative(other: str, size: str, chosen: bool) -> None:
    body = without(document(SINGAPORE), "ec2", "m5.large")
    body["ec2"][other] = {"RunInstances": ec2_row("0.01"), "size": size}  # the cheapest
    plan = move(prices=PRICES | {SINGAPORE: parsed(body)}, servers=(server(),))
    assert plan.blockers[0].alternative == (other if chosen else "m7i.large")


def test_the_alternative_is_sold_with_the_same_operating_system() -> None:
    windows = server(operation="RunInstances:0002")
    (found,) = move(prices=target_file("ec2", "m5.large"), servers=(windows,)).blockers
    assert found.alternative is None  # the file has Windows prices for m5.large only
    # An image we do not price can still be blocked by its type, without an alternative.
    sql = server(operation="RunInstances:0006")
    (found,) = move(prices=target_file("ec2", "m5.large"), servers=(sql,)).blockers
    assert (found.name, found.alternative) == ("m5.large", None)


@pytest.mark.parametrize(
    ("path", "gap"),
    [
        (("ec2", "m5.large", "RunInstances"), "no single on-demand price"),
        (("ec2", "m5.large"), "no single on-demand price"),
    ],
)
def test_a_type_with_a_price_problem_is_unpriced_and_not_blocked(
    path: tuple[str, ...], gap: str
) -> None:
    plan = move(prices=target_file(*path, gap=gap), servers=(server(),))
    assert plan.blockers == ()
    assert only(plan).reasons == (Reason.TARGET_NOT_PRICED,)


def test_missing_reserved_prices_do_not_hide_a_blocker() -> None:
    prices = target_file("ec2", "m5.large", "RunInstances", gap="some rows lack: reserved 1")
    assert len(move(prices=prices, servers=(server(),)).blockers) == 1


def test_a_database_class_is_blocked_for_its_engine_and_deployment() -> None:
    prices = target_file("databases", "db.t3.medium", "0002 single")
    plan = move(prices=prices, databases=(database(), database("two", multi_az=True)))
    assert plan.blockers == (
        blocker(
            kind=BlockerKind.DATABASE_CLASS,
            name="db.t3.medium",
            detail="mysql, single",
            resources=("orders",),
            alternative="db.m6i.large",
            notes=(BlockerNote.ENGINE_VERSION_NOT_CHECKED,),
        ),
    )


def test_a_blocker_without_an_alternative_has_no_note() -> None:
    prices = target_file("databases", "db.t3.medium", "0002 multi")
    plan = move(prices=prices, databases=(database(multi_az=True),))
    assert [(b.alternative, b.notes) for b in plan.blockers] == [(None, ())]


def sql_server(**changes: Any) -> Database:
    return database("sql", **{"engine": "sqlserver-se", "licence": "license-included"} | changes)


@pytest.mark.parametrize("whole_class", [True, False])
def test_a_licence_billed_apart_does_not_hide_the_blocker_of_another_engine(
    whole_class: bool,
) -> None:
    body = document(SINGAPORE, 2)
    without(body, "databases", "db.t3.medium", *(() if whole_class else ("0002 single",)))
    gap = {"item": "databases db.t3.medium 0012", "reason": "licence is billed separately"}
    body["coverage_gaps"].append(gap)
    prices = PRICES | {SINGAPORE: parsed(body)}
    plan = move(prices=prices, databases=(database(), sql_server()))
    assert [(b.name, b.resources) for b in plan.blockers] == [("db.t3.medium", ("orders",))]
    # Another edition without a price today: the class is sold there, so nothing is proved.
    plan = move(prices=prices, databases=(sql_server(engine="sqlserver-ee"),))
    assert plan.blockers == ()


def test_sql_server_mirrors_have_their_own_storage_price() -> None:
    label = "mirror gp3_gb_month"
    source = document(MUMBAI)
    source["units"]["database"][label] = [["0", "0.2"]]
    source["databases"]["db.t3.medium"]["0012 multi"] = db_row("0.5")
    target = document(SINGAPORE)
    target["databases"]["db.t3.medium"]["0012 multi"] = db_row("0.5")
    target["coverage_gaps"].append({"item": f"database {label}", "reason": "not in price list"})
    prices = PRICES | {MUMBAI: parsed(source), SINGAPORE: parsed(target)}
    plan = move(prices=prices, databases=(sql_server(multi_az=True),))
    assert only(plan).today == D("375.00")  # 365 + 50 x 0.2
    assert [b.kind for b in plan.blockers] == [BlockerKind.DATABASE_STORAGE]


def test_a_database_class_whose_licence_is_billed_apart_is_not_blocked() -> None:
    prices = target_file("databases", "db.t3.medium", gap="licence is billed separately")
    plan = move(prices=prices, databases=(database(),))
    assert (plan.blockers, only(plan).reasons) == ((), (Reason.TARGET_NOT_PRICED,))


@pytest.mark.parametrize(
    ("path", "parts", "kind", "name"),
    [
        (
            ("units", "disk", "st1_gb_month"),
            {"disks": (disk(type="st1"),)},
            BlockerKind.DISK_TYPE,
            "st1",
        ),
        (
            ("units", "database", "single gp3_gb_month"),
            {"databases": (database(),)},
            BlockerKind.DATABASE_STORAGE,
            "gp3",
        ),
        (
            ("units", "bucket", "TimedStorage-SIA-ByteHrs"),
            {"buckets": (bucket(storage=(BucketStorage("StandardIAStorage", GIB),)),)},
            BlockerKind.STORAGE_CLASS,
            "StandardIAStorage",
        ),
    ],
)
def test_storage_the_target_does_not_list_is_told_apart_from_a_missing_price(
    path: tuple[str, ...], parts: dict[str, Any], kind: BlockerKind, name: str
) -> None:
    plan = move(prices=target_file(*path, gap="not in price list"), **parts)
    assert [(b.kind, b.name, b.alternative) for b in plan.blockers] == [(kind, name, None)]
    assert only(plan).reasons == (Reason.NOT_OFFERED,)
    plan = move(prices=target_file(*path, gap="no single price"), **parts)
    assert (plan.blockers, only(plan).reasons) == ((), (Reason.TARGET_NOT_PRICED,))


# -- 3. Data and one-time cost ----------------------------------------------------------------


def test_the_data_to_move_and_its_cost_by_source_region() -> None:
    plan = move(
        disks=(disk(size_gib=1200),),
        databases=(database(), cluster(), member("a"), database("big", multi_az=True)),
        buckets=(bucket(gb=300), bucket("far", 10, region=LONDON)),
        to=choices(source_regions=(MUMBAI, LONDON)),
    )
    mumbai, london = plan.data
    assert (mumbai.disks_gb, mumbai.databases_gb, mumbai.buckets_gb) == (1200, 300, 300)
    assert mumbai.total_gb == 1800
    assert mumbai.transfer_cost == D("130.00")  # 1,000 x 0.09 + 800 x 0.05
    # Each Region has its own tiers.
    assert (london.total_gb, london.transfer_cost) == (10, D("0.90"))
    assert plan.transfer_total == D("130.90")
    assert mumbai.unknown_sizes == 0


def test_data_of_unknown_size_is_counted() -> None:
    plan = move(
        databases=(
            cluster(storage_gib=None),
            member("a"),
            member("lost", "elsewhere"),
            member("lost-2", "elsewhere"),
            database(storage_gib=None),
        ),
        buckets=(bucket(storage=(), objects=None),),
    )
    assert plan.data[0].unknown_sizes == 4  # two clusters, one database, one bucket
    assert plan.data[0].total_gb == 0
    assert plan.data[0].transfer_cost is None  # unknown, so not free


def test_a_cluster_without_its_size_uses_the_largest_of_its_servers() -> None:
    plan = move(databases=multi_az_cluster(storage_gib=None))
    assert (plan.data[0].databases_gb, plan.data[0].unknown_sizes) == (100, 0)


def test_a_transfer_that_aws_does_not_price_is_not_free() -> None:
    body = without(document(MUMBAI), "units", "transfer", SINGAPORE, gap="not in price list")
    plan = move(prices=PRICES | {MUMBAI: parsed(body)}, disks=(disk(),))
    assert (plan.data[0].transfer_cost, plan.transfer_total) == (None, None)
    assert plan.data[0].transfer_status is TransferStatus.NOT_PRICED


def test_another_account_in_the_same_region() -> None:
    plan = move(**ESTATE, cost=BILL, to=OTHER_ACCOUNT)
    assert plan.list_today == plan.list_target
    assert plan.blockers == ()
    assert plan.data[0].total_gb == 250
    assert (plan.data[0].transfer_cost, plan.transfer_total) == (None, None)
    assert plan.data[0].transfer_status is TransferStatus.SAME_REGION
    assert plan.gaps.same_region_not_priced
    assert move(**ESTATE).gaps.same_region_not_priced == ()


def test_running_both_sides_costs_the_target_for_those_days() -> None:
    # 146 a month at the target. A month is 730 hours, so 73 days are 2.4 months.
    plan = move(servers=(server(),), to=choices(both_sides_days=73))
    assert (plan.both_sides.cost, plan.both_sides.not_priced) == (D("350.40"), 0)
    assert move(servers=(server(),)).both_sides.cost == 0


def test_running_both_sides_says_what_it_leaves_out() -> None:
    days = choices(both_sides_days=73)
    plan = move(servers=(server(), server(2, lifecycle="spot")), to=days)
    assert (plan.both_sides.cost, plan.both_sides.not_priced) == (D("350.40"), 1)
    plan = move(servers=(server(2, lifecycle="spot"),), to=days)
    assert (plan.both_sides.cost, plan.both_sides.not_priced) == (None, 1)


# -- 4. Commitments ---------------------------------------------------------------------------


def affected(to: MoveChoices, *found: Commitment) -> list[tuple[str, tuple[TiedTo, ...]]]:
    plan = move(commitments=found, to=to)
    assert all(isinstance(one, AffectedCommitment) for one in plan.commitments)
    return [(one.commitment.description, one.tied_to) for one in plan.commitments]


COMMITMENTS = (
    commitment(),
    commitment(kind="reserved_database", description="db.t3.medium", ends_at=None),
    commitment(description="stays", region=LONDON),
    commitment(
        kind="savings_plan",
        region=None,
        description="Compute",
        hourly_commitment=D("0.5"),
        ends_at=datetime(2027, 1, 1, tzinfo=UTC),
    ),
    commitment(
        kind="savings_plan",
        description="EC2Instance",
        hourly_commitment=D("0.5"),
        ends_at=datetime(2027, 2, 1, tzinfo=UTC),
    ),
)


def test_commitments_tied_to_the_region_in_order_of_their_end() -> None:
    tied = (TiedTo.REGION,)
    assert affected(choices(), *COMMITMENTS) == [
        ("EC2Instance", tied),
        ("m5.large", tied),
        ("db.t3.medium", tied),
    ]


def test_commitments_stay_with_the_account() -> None:
    account = (TiedTo.ACCOUNT,)
    assert affected(OTHER_ACCOUNT, *COMMITMENTS) == [
        ("Compute", account),
        ("EC2Instance", account),
        ("m5.large", account),
        ("db.t3.medium", account),
    ]
    both = affected(choices(same_account=False), commitment())
    assert both == [("m5.large", (TiedTo.REGION, TiedTo.ACCOUNT))]


def test_a_regional_plan_without_its_region_is_still_named() -> None:
    plan = commitment(
        kind="savings_plan", region=None, description="EC2Instance", hourly_commitment=D(1)
    )
    assert affected(choices(), plan) == [("EC2Instance", (TiedTo.REGION,))]


# -- 5. Gaps ----------------------------------------------------------------------------------


def test_the_gaps_are_named() -> None:
    plan = move(
        regions=(RegionStatus(MUMBAI, ("disks", "cpu")), RegionStatus(LONDON, ("servers",))),
        buckets=(bucket("z", region=None), bucket("a", region=None)),
    )
    # London does not move, so what is unread there says nothing about this move.
    assert plan.gaps.unread == {MUMBAI: ("cpu", "disks")}
    assert plan.gaps.buckets_without_region == ("a", "z")
    assert plan.gaps.bill_status == "denied"
    assert plan.bill is None
    assert plan.gaps.not_priced_needs == NOT_PRICED_NEEDS
    assert [str(one) for one in (*NOT_PRICED_NEEDS, *SAME_REGION_NOT_PRICED)] == [
        "snapshots_and_images",
        "network_components",
        "data_transfer_at_the_target",
        "requests",
        "encryption_keys",
        "changes_during_the_move",
        "tools_and_downtime",
        "licences",
        "transfer_between_zones",
        "object_copy_requests",
        "shared_snapshots",
        "encryption_again",
    ]
    assert plan.items == () and plan.data[0].total_gb == 0


def test_an_empty_estate_has_no_figures_to_misread() -> None:
    plan = move()
    assert (plan.items, plan.blockers, plan.services, plan.commitments) == ((), (), (), ())
    assert plan.transfer_total == 0
    assert plan.customer_presentable


# -- Invariants, with the committed prices ----------------------------------------------------


def committed(region: str) -> ServicePrices:
    path = COMMITTED / f"{region}.json"
    generated = json.loads(path.read_text())["generated_at"]
    return load_service_prices(path, now=datetime.fromisoformat(generated))


@pytest.fixture(scope="module")
def real_prices() -> dict[str, ServicePrices]:
    return {region: committed(region) for region in (MUMBAI, SINGAPORE, LONDON, "me-central-1")}


def estate(seed: int, prices: ServicePrices, size: int) -> dict[str, Any]:
    pick = random.Random(seed)  # noqa: S311 - repeatable test data
    types = sorted(prices.ec2_types()) + ["never.heard"]
    classes = sorted(prices.database_classes()) + ["db.serverless"]
    regions = (MUMBAI, LONDON)
    engines = ("mysql", "postgres", "sqlserver-se", "aurora-mysql", "custom")
    return {
        "servers": tuple(
            server(
                n,
                region=pick.choice(regions),
                type=pick.choice(types),
                operation=pick.choice(("RunInstances", "RunInstances:0002", "odd")),
                state=pick.choice(("running", "running", "stopped")),
                lifecycle=pick.choice(("on-demand", "on-demand", "spot")),
            )
            for n in range(size)
        ),
        "disks": tuple(
            disk(
                n,
                region=pick.choice(regions),
                type=pick.choice(("gp2", "gp3", "io1", "io2", "st1", "sc1", "standard")),
                size_gib=pick.randint(1, 4000),
                iops=pick.choice((None, 3000, 9000, 70_000)),
                throughput_mibps=pick.choice((None, 125, 500)),
            )
            for n in range(size * 4)
        ),
        "databases": tuple(
            database(
                f"db-{n}",
                region=pick.choice(regions),
                engine=pick.choice(engines),
                class_name=pick.choice(classes),
                licence=f"licence-{n}",
                multi_az=pick.random() < 0.3,
                cluster_id=pick.choice((None, None, "c-1")),
                storage_type=pick.choice(("gp2", "gp3", "io1", "standard", None)),
            )
            for n in range(size * 2 // 5)
        ),
        "buckets": tuple(
            bucket(
                f"b-{n}",
                pick.randint(0, 90_000),
                region=pick.choice((*regions, None)),
                storage=(
                    BucketStorage(pick.choice(sorted(S3_USAGE)), pick.randint(0, 10**15)),
                    BucketStorage("StandardStorage", pick.randint(0, 10**15)),
                ),
            )
            for n in range(size * 2)
        ),
    }


BOTH = (MUMBAI, LONDON)


def test_a_real_class_that_only_sql_server_has_at_the_target_is_a_blocker() -> None:
    name, osaka = "db.m7i.12xlarge", "ap-northeast-3"
    prices = {MUMBAI: committed(MUMBAI), osaka: committed(osaka)}
    if prices[osaka].database_on_demand(name, "mysql", None, Deployment.SINGLE_AZ):
        pytest.skip("AWS sells it there now")
    plan = move(
        prices=prices, databases=(database(class_name=name),), to=choices(target_region=osaka)
    )
    assert only(plan).reasons == (Reason.NOT_OFFERED,)
    assert [b.name for b in plan.blockers] == [name]


@pytest.mark.parametrize("target", [SINGAPORE, "me-central-1"])
def test_every_item_has_two_prices_or_a_reason(
    real_prices: dict[str, ServicePrices], target: str
) -> None:
    parts = estate(1, real_prices[MUMBAI], 400)
    plan = move(prices=real_prices, to=choices(source_regions=BOTH, target_region=target), **parts)
    known = [b for b in parts["buckets"] if b.region]
    assert len(plan.items) == sum(map(len, parts.values())) - len(parts["buckets"]) + len(known)
    for item in plan.items:
        assert (item.today is None or item.target is None) == bool(item.reasons), item
        assert item.today is None or item.today >= 0
    blocked = {(b.region, one) for b in plan.blockers for one in b.resources}
    not_offered = {(i.region, i.id) for i in plan.items if Reason.NOT_OFFERED in i.reasons}
    assert not_offered and not_offered <= blocked
    prices = real_prices
    for found in plan.blockers:
        if found.alternative and found.kind is BlockerKind.SERVER_TYPE:
            old = prices[found.region].ec2_size(found.name)
            new = prices[target].ec2_size(found.alternative)
            assert old and new and new.architecture is old.architecture
            assert new.vcpu >= old.vcpu and new.memory_gib >= old.memory_gib


def test_the_order_of_the_file_changes_nothing(real_prices: dict[str, ServicePrices]) -> None:
    parts = estate(2, real_prices[MUMBAI], 100)
    to = choices(source_regions=BOTH, both_sides_days=30)
    first = move(prices=real_prices, to=to, **parts, cost=BILL)
    turned = {name: tuple(reversed(rows)) for name, rows in parts.items()}
    cost = replace(BILL, lines=BILL.lines[::-1])
    second = move(
        prices=real_prices, to=replace(to, source_regions=BOTH[::-1]), **turned, cost=cost
    )
    for field in fields(MovePlan):
        assert getattr(first, field.name) == getattr(second, field.name), field.name


def test_the_same_region_never_blocks_and_costs_the_same(
    real_prices: dict[str, ServicePrices],
) -> None:
    parts = estate(3, real_prices[MUMBAI], 200)
    plan = move(prices=real_prices, to=OTHER_ACCOUNT, **parts)
    assert plan.blockers == ()
    assert all(item.today == item.target for item in plan.items)


def test_the_largest_amounts_that_a_file_allows_do_not_overflow() -> None:
    storage = tuple(BucketStorage(name, 10**18) for name in sorted(S3_USAGE) * 2)
    lines = [line(S3, "TimedStorage-ByteHrs", "999999999999.9999999999")] * 20_000
    plan = move(
        disks=(disk(type="io2", size_gib=10**6, iops=10**7),),
        buckets=tuple(bucket(f"b{n}", storage=storage) for n in range(200)),
        cost=bill(*lines),
        to=choices(both_sides_days=MAX_BOTH_SIDES_DAYS),
    )
    assert plan.bill is not None and plan.bill.total == D("20000000000000000.00")


@pytest.mark.benchmark
def test_the_largest_file_takes_bounded_time(real_prices: dict[str, ServicePrices]) -> None:
    parts = estate(4, real_prices[MUMBAI], 5000)
    assert len(parts["disks"]) == 20_000 and len(parts["databases"]) == 2_000
    start = time.perf_counter()
    move(prices=real_prices, to=choices(source_regions=BOTH), **parts)
    assert time.perf_counter() - start < 15
