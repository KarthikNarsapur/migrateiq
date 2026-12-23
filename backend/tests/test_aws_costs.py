"""How the bill is split over resources. Hand-calculated; made-up prices and names."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from aws_cost_helpers import (
    AFTER,
    BEFORE,
    EC2,
    MONTH,
    NO_BILL,
    OTHER,
    PLANS,
    PRICES,
    RDS,
    REGION,
    RESERVED,
    S3,
    WINDOWS,
    bill,
    bucket,
    commitment,
    cpu,
    database,
    disk,
    inventory,
    line,
    paid,
    server,
    server_bill,
)
from migrateiq.core.aws_costs import AwsCosts, Basis, Limit, Reason, compute_costs
from migrateiq.core.aws_inventory import (
    Adjustment,
    Cost,
    Disk,
    RegionStatus,
)
from migrateiq.core.service_prices import (
    ServicePrices,
)

D = Decimal
NOW = inventory().collected_at


def costs(cost: Cost = NO_BILL, prices: Mapping[str, ServicePrices] = PRICES, **parts: Any) -> Any:
    result = compute_costs(inventory(cost, **parts), prices)
    assert_adds_up(result)
    return result


def assert_adds_up(result: AwsCosts) -> None:
    if result.bill is not None:
        assert result.matched + sum(u.amount for u in result.unmatched) == result.bill


def left(result: AwsCosts) -> dict[Reason, Decimal]:
    found: dict[Reason, Decimal] = {}
    for one in result.unmatched:
        found[one.reason] = found.get(one.reason, D(0)) + one.amount
    return found


# -- Servers ------------------------------------------------------------------------------------


def test_two_equal_servers_share_their_line() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "288", 1440))
    result = costs(cost, servers=(server(1), server(2)))
    assert result.basis is Basis.BILL
    assert [s.total for s in result.servers] == [D(144), D(144)]
    assert all(s.steady and s.on_demand == 144 and s.hours == MONTH for s in result.servers)
    assert result.unmatched == ()


def test_the_hours_of_a_deleted_server_stay_unmatched() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "300", 1500))
    result = costs(cost, servers=(server(),))
    assert result.servers[0].total == D(144)
    assert left(result) == {Reason.NO_RESOURCE: D(156)}


def test_a_line_is_split_by_operating_system_and_payment() -> None:
    kind = "BoxUsage:m5.xlarge"
    cost = server_bill(
        "m5.xlarge",
        paid(kind, "72", 360),
        paid(kind, "36", 360, PLANS),
        paid(kind, "270", 720, operation=WINDOWS),
    )
    linux, windows = costs(cost, servers=(server(1), server(2, operation=WINDOWS))).servers
    assert (linux.total, linux.on_demand) == (D(108), D(72))
    assert (linux.on_demand_share, linux.plan_share) == (D("0.5"), D("0.5"))
    assert (windows.total, windows.on_demand) == (D(270), D(270))


def test_a_server_started_in_the_month_gets_its_sure_hours_first() -> None:
    middle = datetime(2026, 11, 16, tzinfo=UTC)  # 360 hours are sure
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "234", 1170))
    old, new = costs(cost, servers=(server(1), server(2, launched_at=middle))).servers
    # 720 + 360 are sure. The 90 hours left can be from before the second one's last start, or of a
    # deleted server. CPU data are of the last two weeks, so they do not tell.
    assert (old.hours, new.hours) == (D(720), D(360))
    assert (old.total, new.total) == (D(144), D(72))
    assert old.steady and not new.steady


def test_a_server_started_after_the_month_has_no_cost_when_nothing_is_left() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720))
    result = costs(cost, servers=(server(1), server(2, launched_at=AFTER)))
    assert result.servers[0].total == D(144)
    assert result.servers[1] is None


def test_a_part_time_server_gets_the_hours_that_its_cpu_data_show() -> None:
    """The bill also has a deleted server that ran all month."""
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "204", 1020))
    day = server(1, launched_at=AFTER, cpu=cpu(hours=140))  # 10 of 24 hours
    result = costs(cost, servers=(day,))
    [one] = result.servers
    assert (one.hours, one.total, one.hours_unclear) == (D(300), D(60), False)
    assert [(u.reason, u.amount) for u in result.unmatched] == [(Reason.NO_RESOURCE, D(144))]
    # Without CPU data it gets what the others leave, at most a full month, with a warning.
    one, other = costs(cost, servers=(day, server(2, launched_at=AFTER, cpu=None))).servers
    assert (one.hours, other.hours) == (D(300), D(720))
    assert (one.hours_unclear, other.hours_unclear) == (False, True)
    # Never more than the bill has.
    less = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "20", 100))
    assert costs(less, servers=(day,)).servers[0].total == D(20)
    # One or two hours without data are not a server that was off.
    full = server(1, launched_at=AFTER, cpu=cpu(hours=334))
    assert costs(cost, servers=(full,)).servers[0].hours == D(720)


def test_a_part_time_database_gets_the_hours_that_its_cpu_data_show() -> None:
    cost = bill(line("InstanceUsage:db.m5.xlarge", "432", 1080, RDS))
    result = costs(cost, databases=(database(cpu=cpu(hours=168)),))
    found = result.databases[0].compute
    assert (found.hours, found.total, found.steady) == (D(360), D(144), False)
    assert not found.hours_unclear
    assert sum(u.amount for u in result.unmatched) == D(288)
    assert costs(cost, databases=(database(cpu=None),)).databases[0].compute.hours_unclear
    # Two that always run and too few hours for both: one is new. Each gets less than it costs.
    both = [one.compute for one in costs(cost, databases=(database(), database("b"))).databases]
    assert [(one.hours, one.steady, one.hours_unclear) for one in both] == [
        (D(540), True, False)
    ] * 2
    # Of two engines, the new one can have another discount.
    cost = bill(line("InstanceUsage:db.m5.xlarge", "468", 1080, RDS))
    both = costs(cost, databases=(database(), database("b", engine="postgres"))).databases
    assert all(one.compute.hours_unclear and not one.compute.steady for one in both)


def test_a_database_cluster_has_the_cpu_data_of_its_instances() -> None:
    cost = bill(line("Multi-AZClusterUsage:db.m5.xlarge", "432", 720, RDS))
    cluster = replace(database("all", cpu=None), kind="cluster")
    member = database("one", cluster_id="all", cpu=cpu(hours=336))
    found = costs(cost, databases=(cluster, member)).databases[0].compute
    assert not found.hours_unclear


def test_spot_and_dedicated_servers_have_their_own_lines() -> None:
    cost = bill(
        line("APS3-SpotUsage:m5.xlarge", "50", 720),
        line("APS3-DedicatedUsage:m5.xlarge", "170", 720),
        payments=(
            paid("SpotUsage:m5.xlarge", "50", 720, "Spot Instances"),
            paid("DedicatedUsage:m5.xlarge", "170", 720),
        ),
    )
    spot, dedicated, plain = costs(
        cost,
        servers=(server(1, lifecycle="spot"), server(2, tenancy="dedicated"), server(3)),
    ).servers
    assert (spot.total, spot.on_demand) == (D(50), D(0))
    assert dedicated.total == D(170)
    assert plain is None


def test_what_the_customer_pays_after_discounts_counts() -> None:
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "144", 720, net="129.60"),
        payments=(paid("BoxUsage:m5.xlarge", "144", 720),),
    )
    result = costs(cost, servers=(server(),))
    assert result.bill == D("129.60")
    assert result.servers[0].on_demand == D("129.60")


def test_one_missing_net_amount_means_none_is_used_and_it_is_said() -> None:
    first = line("APS3-BoxUsage:m5.xlarge", "144", 720, net="100")
    cost = bill(
        first,
        replace(first, usage_type="APS3-Other", net_amortized=None),
        payments=(paid("BoxUsage:m5.xlarge", "144", 720),),
        adjustments=(Adjustment("Enterprise Discount Program Discount", D(-9)),),
    )
    result = costs(cost, servers=(server(),))
    assert result.bill == D(288)
    assert Limit.DISCOUNTS_MISSING in result.limits


def test_a_restated_month_never_gives_more_than_the_line() -> None:
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "100", 720),
        payments=(paid("BoxUsage:m5.xlarge", "144", 720),),
    )
    result = costs(cost, servers=(server(),))
    assert result.servers[0].total == D(100)
    assert Limit.BILL_RESTATED in result.limits


def test_without_the_payment_list_one_operating_system_at_list_price_is_on_demand() -> None:
    at_list = bill(line("APS3-BoxUsage:m5.xlarge", "144", 720))
    result = costs(at_list, servers=(server(),))
    assert result.servers[0].on_demand == D(144)
    assert Limit.PAYMENTS_MISSING in result.limits
    below = bill(line("APS3-BoxUsage:m5.xlarge", "100", 720))
    found = costs(below, servers=(server(),)).servers[0]
    assert (found.total, found.on_demand) == (D(100), D(0))


def test_without_the_payment_list_two_operating_systems_cannot_be_split() -> None:
    cost = bill(line("APS3-BoxUsage:m5.xlarge", "400", 1440))
    result = costs(cost, servers=(server(1), server(2, operation=WINDOWS)))
    assert result.servers == (None, None)
    assert left(result) == {Reason.CANNOT_SPLIT: D(400)}


def test_an_unknown_way_of_paying_is_never_on_demand() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720, "Something New"))
    found = costs(cost, servers=(server(),)).servers[0]
    assert (found.total, found.on_demand, found.on_demand_share) == (D(144), D(0), D(0))


# -- Commitments --------------------------------------------------------------------------------


def test_a_reservation_that_the_bill_does_not_show_stops_the_saving() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720))
    new = commitment(
        "reserved_server", region=REGION, description="m5.large", count=1, hourly_commitment=None
    )
    found = costs(cost, servers=(server(),), commitments=(new,)).servers[0]
    assert (found.total, found.on_demand) == (D(144), D(0))


def test_a_reservation_that_the_bill_shows_leaves_the_rest_on_demand() -> None:
    kind = "BoxUsage:m5.xlarge"
    cost = server_bill("m5.xlarge", paid(kind, "144", 720), paid(kind, "90", 720, RESERVED))
    used = commitment(
        "reserved_server", region=REGION, description="m5.xlarge", count=1, hourly_commitment=None
    )
    found = costs(cost, servers=(server(1), server(2)), commitments=(used,)).servers
    assert [s.on_demand for s in found] == [D(72), D(72)]


def test_the_unused_part_of_a_savings_plan_is_known() -> None:
    usage = "BoxUsage:m5.xlarge"
    cost = server_bill("m5.xlarge", paid(usage, "144", 720), paid(usage, "72", 720, PLANS))
    fleet = (server(1), server(2))
    for hourly, unused in (("0.1", 0), ("0.102", 0), ("0.15", 36)):
        plan = commitment(hourly_commitment=D(hourly))
        assert costs(cost, servers=fleet, commitments=(plan,)).unused_plans == unused
    # One server is gone, so the plan now pays for the other. The type of the plan is not known.
    gone = costs(cost, servers=(server(1),)).servers[0]
    assert (gone.total, gone.on_demand) == (D(72), D(0))


@pytest.mark.parametrize(("plan", "flexible"), [("Compute", True), ("EC2Instance", False)])
def test_only_compute_plans_follow_a_server_to_another_type(plan: str, flexible: bool) -> None:
    assert costs(commitments=(commitment(description=plan),)).flexible_plans is flexible


# -- Disks, databases and buckets ---------------------------------------------------------------


def test_disks_share_by_size_and_a_deleted_one_stays_unmatched() -> None:
    cost = bill(line("APS3-EBS:VolumeUsage.gp2", "50", 500, OTHER))
    result = costs(cost, disks=(disk(1, size=100), disk(2, size=300)))
    assert result.disks == (D(10), D(30))
    assert left(result) == {Reason.NO_RESOURCE: D(10)}


def test_disks_larger_than_what_was_billed_never_exceed_the_bill() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "10", 100, OTHER))
    assert costs(cost, disks=(disk(1), disk(2), disk(3))).matched <= 10


def test_gp3_extras_go_to_the_disk_that_has_them() -> None:
    cost = bill(
        line("APS3-EBS:VolumeUsage.gp3", "16", 200, OTHER),
        line("APS3-EBS:VolumeP-IOPS.gp3", "5", 1000, OTHER),
        # 128 MiB/s more than included, billed as 0.125 GiB/s.
        line("APS3-EBS:VolumeP-Throughput.gp3", "5.12", "0.125", OTHER),
    )
    plain = disk(1, "gp3", iops=3000, throughput_mibps=125)
    fast = disk(2, "gp3", iops=4000, throughput_mibps=253)
    assert costs(cost, disks=(plain, fast)).disks == (D(8), D("18.12"))


MIDDLE = datetime(2026, 11, 16, tzinfo=UTC)


def test_a_disk_gets_only_the_part_of_the_month_since_it_was_made() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "30", 300, OTHER))
    old, new, later = (
        disk(n, created_at=at)
        for n, at in enumerate((BEFORE, MIDDLE, datetime(2026, 12, 1, tzinfo=UTC)))
    )
    result = costs(cost, disks=(old, new, later))
    assert result.disks == (D(10), D(5), None)
    assert result.disks_new == (False, True, True)
    assert Limit.NEW_STORAGE in result.limits
    assert [(u.reason, u.amount) for u in result.unmatched] == [(Reason.NO_RESOURCE, D(15))]
    assert Limit.NEW_STORAGE not in costs(cost, disks=(old,)).limits
    # Without a bill there is no month to compare with.
    listed = costs(disks=(later,))
    assert (listed.disks, listed.disks_new) == ((D(10),), (False,))


@pytest.mark.parametrize(
    ("created", "new"),
    [
        (datetime(2026, 11, 1, 0, 1, tzinfo=UTC), False),
        (datetime(2026, 11, 7, tzinfo=UTC), False),  # exactly 80 % of the month
        (datetime(2026, 11, 7, 1, tzinfo=UTC), True),
    ],
)
def test_most_of_the_month_counts_as_a_full_month(created: datetime, new: bool) -> None:
    share = (datetime(2026, 12, 1, tzinfo=UTC) - created) / timedelta(days=30)
    usage = D(str(share)) * 1000
    cost = bill(
        line("EBS:VolumeUsage.gp2", usage * D("0.07"), usage, OTHER),
        line("InstanceUsage:db.m5.xlarge", "288", 720, RDS),
    )
    only_disk = costs(cost, disks=(disk(size=1000, created_at=created),))
    assert only_disk.disks[0] == pytest.approx(usage * D("0.07"))  # as billed, not scaled up
    assert only_disk.disks_new == (new,)
    only_database = costs(cost, databases=(database(created_at=created),))
    for result in (only_disk, only_database):
        assert (Limit.NEW_STORAGE in result.limits) is new


@pytest.mark.parametrize(("billed", "new"), [(160, False), (159, True)])
def test_a_bill_with_far_too_little_of_a_disk_type_is_not_todays_cost(
    billed: int, new: bool
) -> None:
    """A file without dates. One disk may be new, or have grown: nobody knows which."""
    cost = bill(line("EBS:VolumeUsage.gp2", D(billed) / 10, billed, OTHER))
    assert costs(cost, disks=(disk(1), disk(2))).disks_new == (new, new)


def test_a_database_gets_only_the_part_of_the_month_since_it_was_made() -> None:
    cost = bill(line("InstanceUsage:db.m5.xlarge", "576", 1440, RDS))
    late = datetime(2026, 12, 2, tzinfo=UTC)
    result = costs(
        cost,
        databases=(database(), database("b", created_at=MIDDLE), database("c", created_at=late)),
    )
    old, new, later = (one.compute for one in result.databases)
    assert later is None
    assert (old.hours, new.hours, new.total) == (D(720), D(360), D(144))
    assert old.steady and new.steady  # it never stopped since then
    assert Limit.NEW_STORAGE in result.limits


def test_a_server_whose_disks_are_all_newer_than_the_month_was_not_in_it() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720))
    one = server(1, launched_at=AFTER)

    def total(*disks: Disk) -> Decimal | None:
        [found] = costs(cost, servers=(one,), disks=disks).servers
        return found and found.total

    assert total(disk(1, created_at=AFTER)) is None
    assert total(disk(1, created_at=AFTER), disk(2, created_at=BEFORE)) == D(144)
    assert total(disk(1, created_at=AFTER), disk(2)) == D(144)  # one without a date
    assert total() == D(144)


def test_databases_of_different_engines_share_by_list_price() -> None:
    cost = bill(line("APS3-InstanceUsage:db.m5.xlarge", "648", 1440, RDS))
    mysql, postgres = costs(
        cost, databases=(database(), database("other", engine="postgres"))
    ).databases
    assert (mysql.compute.total, postgres.compute.total) == (D(288), D(360))
    assert mysql.compute.on_demand == D(288)


def test_a_database_paid_below_list_price_may_have_a_commitment() -> None:
    cost = bill(line("APS3-InstanceUsage:db.m5.xlarge", "200", 720, RDS))
    found = costs(cost, databases=(database(),)).databases[0].compute
    assert (found.total, found.on_demand) == (D(200), D(0))


def test_a_new_database_reservation_or_plan_stops_the_saving() -> None:
    cost = bill(line("APS3-InstanceUsage:db.m5.xlarge", "288", 720, RDS))
    reserved = commitment(
        "reserved_database", region=REGION, description="db.m5.large", hourly_commitment=None
    )
    for one in (reserved, commitment(description="Database")):
        found = costs(cost, databases=(database(),), commitments=(one,)).databases[0].compute
        assert (found.total, found.on_demand) == (D(288), D(0))


def test_a_multi_az_cluster_is_counted_once() -> None:
    cost = bill(
        line("APS3-Multi-AZClusterUsage:db.m5.xlarge", "900", 720, RDS),
        line("APS3-RDS:Multi-AZCluster-GP3-Storage", "39", 100, RDS),
    )
    cluster = replace(database("all", cpu=None), kind="cluster")
    member = database("one", cluster_id="all")
    whole, part = costs(cost, databases=(cluster, member)).databases
    assert (whole.compute.total, whole.storage) == (D(900), D(39))
    assert (part.compute, part.storage) == (None, None)


def test_aurora_storage_belongs_to_the_cluster() -> None:
    cost = bill(line("APS3-Aurora:StorageUsage", "11", 100, RDS))
    aurora = {"engine": "aurora-mysql", "storage_type": "aurora"}
    cluster = replace(database("c", None, **aurora), kind="cluster")
    member = database("m", cluster_id="c", **{**aurora, "storage_gib": None})
    found = costs(cost, databases=(cluster, member)).databases
    assert [d.storage for d in found] == [D(11), None]


def test_buckets_share_by_size() -> None:
    cost = bill(line("APS3-TimedStorage-ByteHrs", "80", 4000, S3))
    result = costs(cost, buckets=(bucket(gib=1000), bucket("b", 3000), bucket("c", region=None)))
    assert result.buckets == ((D(20),), (D(60),), (None,))


# -- Names that match nothing -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "usage_type", "reason"),
    [
        ("Amazon Elastic MapReduce", "APS3-BoxUsage:m5.xlarge", Reason.OTHER_SERVICE),
        ("Amazon EC2 Container Registry (ECR)", "APS3-TimedStorage-ByteHrs", Reason.OTHER_SERVICE),
        ("Savings Plans for AWS Compute usage", "ComputeSP:1yrNoUpfront", Reason.COMMITMENT_FEE),
        (EC2, "APS3-HeavyUsage:m5.xlarge", Reason.COMMITMENT_FEE),
        (EC2, "APS3-BoxUsage", Reason.UNKNOWN_USAGE),
        (EC2, "USW2-LAX1-BoxUsage:m5.xlarge", Reason.UNKNOWN_USAGE),
        (OTHER, "APS3-EBS:SnapshotUsage", Reason.UNKNOWN_USAGE),
        (OTHER, "aps3-EBS:VolumeUsage.gp2", Reason.UNKNOWN_USAGE),
        (S3, "APS3-Requests-Tier1", Reason.UNKNOWN_USAGE),
        (EC2, "APS3-BoxUsage:t2.medium", Reason.NO_RESOURCE),
    ],
)
def test_what_is_not_known_is_counted_and_never_guessed(
    service: str, usage_type: str, reason: Reason
) -> None:
    result = costs(
        bill(line(usage_type, "10", 720, service)),
        servers=(server(),),
        disks=(disk(),),
        buckets=(bucket(),),
    )
    assert left(result) == {reason: D(10)}
    assert result.matched == 0


def test_a_cost_in_another_region_does_not_match() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "10", 100, OTHER, region="us-east-1"))
    assert costs(cost, disks=(disk(),)).disks == (None,)


@pytest.mark.parametrize(("amount", "usage"), [("-10", "100"), ("10", "0"), ("10", "-5")])
def test_awkward_lines_stay_unmatched(amount: str, usage: str) -> None:
    cost = bill(
        line("EBS:VolumeUsage.gp2", amount, usage, OTHER),
        line("BoxUsage:m5.xlarge", amount, usage),
        line("InstanceUsage:db.m5.xlarge", amount, usage, RDS),
    )
    result = costs(cost, servers=(server(),), disks=(disk(),), databases=(database(),))
    assert result.matched == 0


def test_a_free_line_is_a_cost_of_zero() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "0", 100, OTHER))
    assert costs(cost, disks=(disk(),)).disks == (D(0),)


def test_credits_are_kept_apart() -> None:
    cost = bill(
        line("EBS:VolumeUsage.gp2", "10", 100, OTHER),
        adjustments=(Adjustment("Credit", D(-10)), Adjustment("Tax", D(2))),
    )
    result = costs(cost, disks=(disk(),))
    assert (result.bill, result.credits, result.matched) == (D(10), D(-10), D(10))


# -- List prices --------------------------------------------------------------------------------


def test_without_a_bill_list_prices_are_used_and_marked() -> None:
    result = costs(
        servers=(server(), server(2, state="stopped"), server(3, "x9.large")),
        disks=(disk(), disk(2, "gp3", iops=4000, throughput_mibps=225), disk(3, "io1", iops=100)),
        databases=(database(),),
        buckets=(bucket(gib=500), bucket("b", 1500)),
    )
    assert result.basis is Basis.LIST
    assert Limit.LIST_PRICES in result.limits
    assert result.bill is None
    assert [s and s.total for s in result.servers] == [D(146), None, None]  # 0.2 * 730
    # 100 * 0.1; 100 * 0.08 + 1000 * 0.005 + 100 * 0.04; io1 without a price for its IOPS.
    assert result.disks == (D(10), D(17), None)
    assert result.databases[0].compute.total == D(292)
    assert result.databases[0].storage == D(13)
    # 2,000 GiB: 1,000 at 0.025 and 1,000 at 0.02, shared by size.
    assert result.buckets == ((D("11.25"),), (D("33.75"),))


@pytest.mark.parametrize(
    ("launched", "hours", "share"),
    [
        (BEFORE, 336, D(1)),
        # On for longer than the CPU data go back, so gaps in them do not matter.
        (BEFORE, 168, D(1)),
        (BEFORE, None, D(1)),
        (NOW - timedelta(hours=336), None, D(1)),
        (NOW - timedelta(hours=335), None, None),
        # 12 days before the file. Other CPU hours than that: it was off for some time.
        (AFTER, 288, D(1)),
        (AFTER, 168, D("0.5")),
        (AFTER, 336, D(1)),
        (AFTER, 300, D(300) / 336),
        # Started this morning. 140 hours are office hours.
        (NOW - timedelta(hours=3), 140, D(140) / 336),
        # New for less than a week: nobody knows yet.
        (NOW - timedelta(hours=100), 100, None),
    ],
)
def test_without_a_bill_the_cpu_data_show_how_much_a_server_runs(
    launched: datetime, hours: int | None, share: Decimal | None
) -> None:
    usage = None if hours is None else cpu(hours=hours)
    [found] = costs(servers=(server(launched_at=launched, cpu=usage),)).servers
    assert found.hours == D(730) * (1 if share is None else share)
    assert found.total == found.hours / 5
    assert (found.steady, found.hours_unclear) == (share == 1, share is None)


def test_a_fleet_that_was_started_again_after_the_month_still_ran_all_of_it() -> None:
    def steady(hours: int, cpu_hours: int = 336) -> list[bool]:
        again = NOW - timedelta(days=7)
        fleet = tuple(server(n, launched_at=again, cpu=cpu(hours=cpu_hours)) for n in range(3))
        cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", D(hours) / 5, hours))
        return [one is not None and one.steady for one in costs(cost, servers=fleet).servers]

    assert steady(2160) == [True] * 3
    assert steady(1440) == [False] * 3  # not enough hours for all of the month
    assert steady(2160, cpu_hours=140) == [False] * 3


def test_a_discount_of_a_deleted_system_is_not_the_one_of_a_new_server() -> None:
    """Without the list of payments. The hours cost twice the Linux price, so they are Windows."""
    cost = bill(line("APS3-BoxUsage:m5.xlarge", "288", 720))
    for launched, open_part in ((BEFORE, D(144)), (AFTER, D(0))):
        [found] = costs(cost, servers=(server(launched_at=launched, cpu=cpu()),)).servers
        assert found.on_demand == open_part


def test_without_a_bill_the_cpu_data_show_how_much_a_database_runs() -> None:
    databases = (database("a"), database("b", cpu=cpu(hours=168)), database("c", cpu=None))
    found = [one.compute for one in costs(databases=databases).databases]
    assert [one.total for one in found] == [D(292), D(146), D(292)]
    assert [one.steady for one in found] == [True, False, False]
    assert [one.hours_unclear for one in found] == [False, False, True]


@pytest.mark.parametrize(
    "parts",
    [
        {"commitments": (commitment(),)},
        {
            "commitments": (
                commitment(
                    "reserved_server",
                    region=REGION,
                    description="m5.large",
                    hourly_commitment=None,
                ),
            )
        },
        {"regions": (RegionStatus(REGION, ("commitments",)),)},
    ],
)
def test_without_a_bill_a_possible_commitment_stops_the_saving(parts: Any) -> None:
    found = costs(servers=(server(),), **parts).servers[0]
    assert (found.total, found.on_demand) == (D(146), D(0))


def test_a_region_without_prices_is_not_priced() -> None:
    result = costs(prices={}, servers=(server(),), disks=(disk(),), databases=(database(),))
    assert (result.servers, result.disks) == ((None,), (None,))
    assert (result.databases[0].compute, result.databases[0].storage) == (None, None)


def test_prices_of_another_region_are_refused() -> None:
    with pytest.raises(ValueError, match="Region"):
        compute_costs(inventory(), {"us-east-1": PRICES[REGION]})


# -- Never more than what is surely paid ---------------------------------------------------------


def test_a_discount_may_belong_to_the_on_demand_hours_alone() -> None:
    kind = "BoxUsage:m5.xlarge"
    # On demand 1,440 less 30 % is 1,008. The reservations have no discount.
    cost = bill(
        line(f"APS3-{kind}", "2304", 14_400, net="1872"),
        payments=(paid(kind, "1440", 7200), paid(kind, "864", 7200, RESERVED)),
    )
    found = costs(cost, servers=tuple(server(n) for n in range(20))).servers
    assert sum(s.on_demand for s in found) == D(1008)
    assert sum(s.total for s in found) == D(1872)


def test_a_dearer_system_that_is_gone_does_not_raise_the_price_of_the_others() -> None:
    cost = bill(line("APS3-BoxUsage:m5.xlarge", "432", 1440))  # Linux 144 and Windows 288
    result = costs(cost, servers=(server(),))
    assert (result.servers[0].total, result.servers[0].on_demand) == (D(144), D(144))
    # With a discount nobody knows whose it is.
    cost = bill(line("APS3-BoxUsage:m5.xlarge", "432", 1440, net="400"))
    assert costs(cost, servers=(server(),)).servers[0].on_demand == 0


def test_a_dearer_engine_that_is_gone_does_not_raise_the_price_of_the_others() -> None:
    cost = bill(line("APS3-InstanceUsage:db.m5.xlarge", "1288", 1440, RDS))  # 288 and 1,000
    result = costs(cost, databases=(database(),))
    found = result.databases[0].compute
    assert (found.total, found.on_demand) == (D(288), D(288))
    assert left(result) == {Reason.NO_RESOURCE: D(1000)}
    # A discount of 100 may all belong to it.
    cost = bill(line("APS3-InstanceUsage:db.m5.xlarge", "1288", 1440, RDS, net="1188"))
    found = costs(cost, databases=(database(),)).databases[0].compute
    assert D("187.99") < found.on_demand <= 188 < found.total


@pytest.mark.parametrize(
    ("kind", "count", "free"),
    [("m5.4xlarge", 1, True), ("m5.4xlarge", 2, False), ("m5.metal", 1, False)],
)
def test_reservations_count_by_size(kind: str, count: int, free: bool) -> None:
    # Four m5.xlarge use one m5.4xlarge up. Four more servers are on demand.
    usage = "BoxUsage:m5.xlarge"
    cost = server_bill("m5.xlarge", paid(usage, "576", 2880), paid(usage, "300", 2880, RESERVED))
    one = commitment(
        "reserved_server", region=REGION, description=kind, count=count, hourly_commitment=None
    )
    found = costs(cost, servers=tuple(server(n) for n in range(8)), commitments=(one,)).servers
    assert sum(s.on_demand for s in found) == (576 if free else 0)


def test_a_commitment_of_a_server_that_is_gone_pays_for_the_others() -> None:
    usage = "BoxUsage:m5.xlarge"
    cost = server_bill("m5.xlarge", paid(usage, "144", 720), paid(usage, "90", 720, RESERVED))
    found = costs(cost, servers=(server(),)).servers[0]
    assert (found.total, found.on_demand) == (D(90), D(0))


def test_an_unused_plan_for_an_unknown_family_stops_every_saving_in_its_region() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "28800", 144_000))
    fleet = tuple(server(n) for n in range(200))
    plan = commitment(description="EC2Instance", region=REGION, hourly_commitment=D("0.05"))
    assert not any(s.on_demand for s in costs(cost, servers=fleet, commitments=(plan,)).servers)
    elsewhere = replace(plan, region="us-east-1")
    assert all(
        s.on_demand for s in costs(cost, servers=fleet, commitments=(elsewhere,)).servers[1:]
    )
