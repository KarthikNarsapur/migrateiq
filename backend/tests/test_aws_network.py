"""Savings and the move for load balancers, NAT gateways, addresses, snapshots, EFS and transfer.

Hand-calculated, with made-up prices.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from aws_cost_helpers import (
    AFTER,
    BEFORE,
    DOCUMENT,
    NO_BILL,
    OTHER,
    REGION,
    bill,
    flat,
    inventory,
    line,
    price_file,
    server,
)
from migrateiq.core.aws_costs import Reason, compute_costs
from migrateiq.core.aws_inventory import (
    Address,
    AwsInventory,
    Cost,
    CostLine,
    FileSystem,
    LoadBalancer,
    NatGateway,
    RegionStatus,
    Snapshots,
    Traffic,
    UnusedSnapshot,
    resource_regions,
)
from migrateiq.core.aws_move import (
    EstimateGap,
    MoveChoices,
    MovePlan,
    Note,
    NotIncluded,
    Service,
    plan_move,
)
from migrateiq.core.aws_move import Reason as MoveReason
from migrateiq.core.aws_optimise import (
    Confidence,
    Kind,
    Optimisation,
    SkipReason,
    Suggestion,
    SuggestionNote,
    find_savings,
)

D = Decimal
TARGET = "eu-west-1"
GIB = 2**30
ELB = "Amazon Elastic Load Balancing"
VPC = "Amazon Virtual Private Cloud"
EFS = "Amazon Elastic File System"
UNITS = {
    "load_balancer": {
        "application_hour": flat("0.02"),
        "network_hour": flat("0.02"),
        "gateway_hour": flat("0.01"),
        "classic_hour": flat("0.03"),
        "application_lcu_hour": flat("0.008"),
        "network_lcu_hour": flat("0.006"),
        "gateway_lcu_hour": flat("0.004"),
        "classic_gb": flat("0.008"),
    },
    "nat_gateway": {"hour": flat("0.05"), "gb": flat("0.05")},
    "public_address": {"in_use_hour": flat("0.005"), "idle_hour": flat("0.005")},
    "file_system": {
        "standard_gb_month": flat("0.3"),
        "one_zone_gb_month": flat("0.16"),
        "ia_gb_month": flat("0.03"),
        "ia_elastic_gb_month": flat("0.015"),
        "provisioned_mibps_month": flat("6"),
    },
    "transfer": {"internet": flat("0.1"), "zones": flat("0.01"), TARGET: flat("0.08")},
}
DISK = DOCUMENT["units"]["disk"] | {"snapshot_gb_month": flat("0.05")}
PRICES = {
    REGION: price_file(
        document=DOCUMENT | {"units": DOCUMENT["units"] | UNITS | {"disk": DISK}},
    )
}


def balancer(name: str = "web", **changes: Any) -> LoadBalancer:
    base = LoadBalancer(name, "application", REGION, False, "active", BEFORE, Traffic(0, 0))
    return replace(base, **changes)


def gateway(number: int = 1, **changes: Any) -> NatGateway:
    base = NatGateway(
        f"nat-{number:017x}", REGION, False, False, "available", BEFORE, Traffic(336, 0)
    )
    return replace(base, **changes)


def address(number: int = 1, *, on: str | None = None, attached: bool = False) -> Address:
    return Address(f"eipalloc-{number:017x}", REGION, attached or on is not None, on)


def files(**changes: Any) -> FileSystem:
    base = FileSystem(
        "fs-000000000000001a",
        "shared",
        REGION,
        False,
        500 * GIB,
        0,
        0,
        "bursting",
        None,
        BEFORE,
    )
    return replace(base, **changes)


def used(service: str, usage: str, quantity: str, amount: str, region: str = REGION) -> CostLine:
    return line(usage, amount, quantity, service, region=region)


def account(cost: Cost, **parts: Any) -> AwsInventory:
    return replace(inventory(cost, **parts), version=3)


def run(cost: Cost, **parts: Any) -> Optimisation:
    found = account(cost, **parts)
    return find_savings(found, compute_costs(found, PRICES), PRICES)


def only(result: Optimisation) -> Suggestion:
    (one,) = result.suggestions
    return one


HOURS = used(ELB, "APS3-LoadBalancerUsage", "720", "14.4")
NAT = used(OTHER, "APS3-NatGateway-Hours", "720", "36")
IDLE_IP = used(VPC, "APS3-PublicIPv4:IdleAddress", "720", "3.6")


# -- Load balancers and NAT gateways ------------------------------------------------------------


def test_a_load_balancer_without_traffic_can_be_deleted() -> None:
    result = run(bill(HOURS), load_balancers=(balancer(),))
    one = only(result)
    assert (one.kind, one.resource.id, one.saving) == (Kind.IDLE_BALANCER, "web", D("14.40"))
    assert (one.in_total, one.confidence, one.notes) == (True, Confidence.MEDIUM, ())
    assert (result.today, result.saving) == (D("14.40"), D("14.40"))


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"traffic": Traffic(3, 1)}, None),
        ({"traffic": None}, SkipReason.TRAFFIC_HISTORY),
        ({"created_at": AFTER}, SkipReason.TRAFFIC_HISTORY),
        ({"state": "provisioning"}, None),
    ],
)
def test_a_load_balancer_that_may_be_in_use_stays(changes: Any, reason: Any) -> None:
    result = run(bill(HOURS), load_balancers=(balancer(**changes),))
    assert result.suggestions == ()
    assert [one.reason for one in result.skipped] == ([reason] if reason else [])


def test_a_load_balancer_that_is_open_to_the_internet_frees_its_addresses() -> None:
    one = only(run(bill(HOURS), load_balancers=(balancer(internet_facing=True),)))
    assert one.notes == (SuggestionNote.ADDRESSES_TOO,)


def test_a_classic_load_balancer_is_only_an_option() -> None:
    """AWS estimates its traffic."""
    cost = bill(used(ELB, "LoadBalancerUsage", "720", "21.6"))
    one = only(run(cost, load_balancers=(balancer(type="classic"),)))
    assert (one.in_total, one.confidence, one.saving) == (False, Confidence.LOW, D("21.60"))


def test_the_hours_of_the_bill_are_given_out_once() -> None:
    """Three that look unused, and hours of two: the third was made after the month."""
    cost = bill(used(ELB, "LoadBalancerUsage", "1440", "28.8"))
    result = run(cost, load_balancers=tuple(balancer(f"lb-{n}") for n in range(3)))
    assert [one.in_total for one in result.suggestions] == [True, True, False]
    assert result.saving == D("28.80")
    assert result.suggestions[2].notes == (SuggestionNote.LIST_PRICE,)


def test_the_saving_uses_the_price_the_customer_pays() -> None:
    cost = bill(used(ELB, "LoadBalancerUsage", "720", "7.2"))
    assert only(run(cost, load_balancers=(balancer(),))).saving == D("7.20")


def test_a_bill_in_another_unit_gives_no_saving_in_the_total() -> None:
    cost = bill(used(ELB, "LoadBalancerUsage", "1", "14.4"))
    one = only(run(cost, load_balancers=(balancer(),)))
    assert (one.in_total, one.saving) == (False, D("14.40"))
    assert one.notes == (SuggestionNote.OTHER_PRICE,)


def test_what_was_free_gets_no_suggestion() -> None:
    cost = bill(used(VPC, "PublicIPv4:IdleAddress", "720", "0"))
    assert run(cost, addresses=(address(),)).suggestions == ()


def test_a_discount_and_mixed_kinds_never_claim_too_much() -> None:
    """Two busy application load balancers and an idle gateway one, all 40% off."""
    kinds = (balancer("a", traffic=Traffic(9, 9)), balancer("b", traffic=Traffic(9, 9)))
    idle = balancer("c", type="gateway")
    cost = bill(used(ELB, "LoadBalancerUsage", "2160", "21.6"))
    one = only(run(cost, load_balancers=(*kinds, idle)))
    assert D(0) < one.saving <= D("4.32")


def test_random_accounts_never_save_more_than_what_they_pay() -> None:
    rng = random.Random(7)  # noqa: S311 - not for security
    list_price = {"application": "0.02", "network": "0.02", "gateway": "0.01", "classic": "0.03"}
    claimed = 0
    for _ in range(400):
        rate = D(rng.randint(50, 100)) / 100
        balancers = tuple(
            balancer(f"lb-{n}", type=rng.choice(list(list_price)), traffic=Traffic(0, busy))
            for n, busy in enumerate(rng.choices((0, 9), k=rng.randint(1, 6)))
        )
        gateways = tuple(
            gateway(n, traffic=Traffic(336, rng.choice((0, 9)))) for n in range(rng.randint(0, 3))
        )
        paid = {one.name: D(list_price[one.type]) * 720 * rate for one in balancers}
        paid |= {one.id: D("0.05") * 720 * rate for one in gateways}
        elb = sum((paid[one.name] for one in balancers), D(0))
        nat = sum((paid[one.id] for one in gateways), D(0))
        cost = bill(
            used(ELB, "LoadBalancerUsage", str(720 * len(balancers)), str(elb)),
            used(OTHER, "NatGateway-Hours", str(720 * len(gateways)), str(nat)),
        )
        result = run(cost, load_balancers=balancers, nat_gateways=gateways)
        for one in result.suggestions:
            if one.in_total:
                claimed += 1
                assert one.saving <= paid[one.resource.id or ""] + D("0.01")
    assert claimed > 400


def test_without_a_bill_it_is_an_option_at_the_list_price() -> None:
    one = only(run(NO_BILL, load_balancers=(balancer(),)))
    assert (one.in_total, one.saving) == (False, D("14.60"))  # 730 hours


def test_a_nat_gateway_without_traffic_can_be_deleted() -> None:
    one = only(run(bill(NAT), nat_gateways=(gateway(public=True),)))
    assert (one.kind, one.saving, one.in_total) == (Kind.IDLE_NAT, D("36.00"), True)
    assert one.notes == (SuggestionNote.ADDRESSES_TOO,)


@pytest.mark.parametrize(
    "traffic", [None, Traffic(0, 0), Traffic(167, 0), Traffic(10, 5), Traffic(336, 1)]
)
def test_a_nat_gateway_needs_a_week_of_data(traffic: Traffic | None) -> None:
    result = run(bill(NAT), nat_gateways=(gateway(traffic=traffic),))
    assert result.suggestions == ()
    known = traffic is not None and traffic.bytes > 0
    assert [one.reason for one in result.skipped] == ([] if known else [SkipReason.TRAFFIC_HISTORY])


def test_one_that_was_made_in_the_month_is_an_option() -> None:
    late = BEFORE.replace(month=11, day=20)
    one = only(run(bill(NAT), nat_gateways=(gateway(created_at=late),)))
    assert (one.in_total, one.notes) == (False, (SuggestionNote.LIST_PRICE,))


# -- Addresses ----------------------------------------------------------------------------------


def test_an_address_that_nothing_uses_can_be_released() -> None:
    one = only(run(bill(IDLE_IP), addresses=(address(),)))
    assert (one.kind, one.saving, one.in_total) == (Kind.FREE_ADDRESS, D("3.60"), True)
    assert one.confidence is Confidence.HIGH


def test_an_address_of_a_stopped_server_is_an_option_and_of_a_running_one_is_nothing() -> None:
    stopped, running = server(1, state="stopped"), server(2)
    result = run(
        bill(IDLE_IP),
        servers=(stopped, running),
        addresses=(address(1, on=stopped.id), address(2, on=running.id), address(3, attached=True)),
    )
    (one,) = [s for s in result.suggestions if s.resource.kind == "address"]
    assert (one.kind, one.in_total) == (Kind.STOPPED_ADDRESS, False)
    assert one.resource.id == address(1).id


def test_unattached_addresses_get_the_billed_hours_before_those_of_stopped_servers() -> None:
    stopped = server(1, state="stopped")
    result = run(
        bill(IDLE_IP), servers=(stopped,), addresses=(address(1, on=stopped.id), address(2))
    )
    assert result.saving == D("3.60")
    assert [s.resource.id for s in result.suggestions if s.in_total] == [address(2).id]


# -- Snapshots and files ------------------------------------------------------------------------


def snapshots(unused: int, gib: int) -> Snapshots:
    named = tuple(
        UnusedSnapshot(f"snap-{n:017x}", gib // unused, None, False, BEFORE) for n in range(unused)
    )
    return Snapshots(REGION, 40, unused, gib, named)


@pytest.mark.parametrize(("gib", "saving"), [(100, "5.00"), (9000, "20.00")])
def test_old_snapshots_have_a_limit_and_are_never_in_the_total(gib: int, saving: str) -> None:
    """The size of the disks times the price, and never more than all snapshots cost."""
    cost = bill(used(OTHER, "EBS:SnapshotUsage", "400", "20"))
    result = run(cost, snapshots=(snapshots(4, gib),))
    one = only(result)
    assert (one.kind, one.in_total, one.saving) == (Kind.OLD_SNAPSHOTS, False, D(saving))
    assert one.notes == (SuggestionNote.AT_MOST,)
    assert one.current.startswith("4 of 40, oldest: snap-")
    assert (one.today, result.saving) == (D("20.00"), D("0.00"))


def test_snapshots_without_a_cost_in_the_bill_get_no_figure() -> None:
    result = run(bill(HOURS), snapshots=(snapshots(4, 100),))
    assert result.suggestions == ()
    assert [one.reason for one in result.skipped] == [SkipReason.NO_COST]


def test_files_in_the_dearest_class_can_be_cheaper() -> None:
    cost = bill(used(EFS, "TimedStorage-ByteHrs", "500", "150"))
    one = only(run(cost, file_systems=(files(),)))
    assert (one.kind, one.in_total) == (Kind.COLD_FILES, False)
    assert (one.today, one.saving) == (D("150.00"), D("135.00"))
    one = only(run(cost, file_systems=(files(throughput_mode="elastic"),)))
    assert one.saving == D("142.50")


@pytest.mark.parametrize("changes", [{"infrequent_bytes": 1}, {"standard_bytes": GIB}])
def test_files_that_are_small_or_already_split_get_nothing(changes: Any) -> None:
    cost = bill(used(EFS, "TimedStorage-ByteHrs", "500", "150"))
    result = run(cost, file_systems=(files(**changes),))
    assert (result.suggestions, result.skipped) == ((), ())


# -- The bill -----------------------------------------------------------------------------------


def test_what_the_bill_says_about_these_services() -> None:
    cost = bill(
        HOURS,
        used(OTHER, "APS3-DataTransfer-Out-Bytes", "10", "1"),
        used(OTHER, "APS3-DataTransfer-Regional-Bytes", "200", "2"),
        used(OTHER, "APS3-EUW1-AWS-Out-Bytes", "50", "4"),
        used(ELB, "TS-LoadBalancerUsage", "720", "5"),
    )
    found = {one.reason: one.amount for one in compute_costs(account(cost), PRICES).unmatched}
    assert found == {
        Reason.ONLY_UNUSED: D("14.4"),
        Reason.TO_INTERNET: D(1),
        Reason.BETWEEN_ZONES: D(2),
        Reason.TO_REGIONS: D(4),
        Reason.OTHER_SERVICE: D(5),
    }
    old = replace(account(bill(HOURS)), version=2)
    assert compute_costs(old, PRICES).unmatched[0].reason is Reason.OTHER_SERVICE


# -- The move -----------------------------------------------------------------------------------


def target(**units: Any) -> Any:
    """Everything of these services costs twice as much there."""
    twice = {
        group: {item: [["0", format(D(price) * 2, "f")]] for item, ((_, price),) in items.items()}
        for group, items in (UNITS | {"disk": DISK}).items()
    }
    twice["transfer"].pop(TARGET)
    document = DOCUMENT | {"units": DOCUMENT["units"] | twice | units}
    return PRICES | {TARGET: price_file(TARGET, document=document)}


def move(cost: Cost, prices: Any = None, version: int = 3, **parts: Any) -> MovePlan:
    found = replace(account(cost, **parts), version=version)
    regions = (RegionStatus(REGION, ()), RegionStatus(TARGET, ()))
    to = MoveChoices(
        source_regions=(REGION,), target_region=TARGET, same_account=True, both_sides_days=0
    )
    return plan_move(replace(found, regions=regions), prices or target(), to)


def costs(plan: MovePlan) -> dict[Service, tuple[Decimal | None, Decimal | None]]:
    return {
        one.service: (
            one.real_today,
            one.estimated_target.amount if one.estimated_target else None,
        )
        for one in plan.services
    }


def test_every_service_has_a_cost_at_the_target() -> None:
    cost = bill(
        HOURS,
        NAT,
        IDLE_IP,
        used(OTHER, "EBS:SnapshotUsage", "400", "20"),
        used(EFS, "TimedStorage-ByteHrs", "500", "150"),
        used(OTHER, "DataTransfer-Out-Bytes", "100", "10"),
    )
    plan = move(cost, load_balancers=(balancer(),), file_systems=(files(),))
    assert costs(plan) == {
        Service.LOAD_BALANCERS: (D("14.40"), D("28.80")),
        Service.NAT_GATEWAYS: (D("36.00"), D("72.00")),
        Service.ADDRESSES: (D("3.60"), D("7.20")),
        Service.SNAPSHOTS: (D("20.00"), D("40.00")),
        Service.FILE_SYSTEMS: (D("150.00"), D("300.00")),
        Service.TRANSFER: (D("10.00"), D("20.00")),
    }
    assert plan.bill is not None
    assert plan.bill.not_analysed == ()
    (data,) = plan.data
    assert (data.file_systems_gb, data.total_gb, data.transfer_cost) == (500, 500, D("40.00"))
    needs = plan.gaps.not_priced_needs
    assert {NotIncluded.BACKUPS, NotIncluded.OTHER_NETWORK, NotIncluded.OTHER_TRANSFER} < set(needs)
    assert not {NotIncluded.SNAPSHOTS, NotIncluded.NETWORK, NotIncluded.TARGET_TRANSFER} & set(
        needs
    )


def test_an_older_file_has_only_their_cost() -> None:
    plan = move(bill(HOURS), version=2, servers=(server(),))
    assert plan.bill is not None
    assert [one.cost for one in plan.bill.not_analysed] == [D("14.40")]
    assert NotIncluded.NETWORK in plan.gaps.not_priced_needs
    assert plan.data[0].file_systems_gb is None


def test_the_dearest_kind_counts_when_the_bill_does_not_tell() -> None:
    capacity = bill(used(ELB, "LCUUsage", "1000", "7"))
    both = (balancer(), balancer("tcp", type="network"))
    plan = move(capacity, load_balancers=both)
    (item,) = plan.items
    assert (item.today, item.target, item.notes) == (D("8.00"), D("16.00"), (Note.DEAREST_KIND,))
    (item,) = move(capacity, load_balancers=both[1:]).items
    assert (item.today, item.target, item.notes) == (D("6.00"), D("12.00"), ())
    # A list that could not be read says nothing about the kinds.
    found = account(capacity, load_balancers=both[1:])
    unread = replace(found, regions=(RegionStatus(REGION, ("load_balancers",)),))
    choices = MoveChoices(
        source_regions=(REGION,), target_region=TARGET, same_account=True, both_sides_days=0
    )
    assert plan_move(unread, target(), choices).items[0].today == D("8.00")


def test_one_usage_in_another_unit_leaves_the_service_without_an_estimate() -> None:
    """Provisioned throughput in MiBps-hours would be 730 times too dear."""
    cost = bill(
        used(EFS, "TimedStorage-ByteHrs", "500", "150"),
        used(EFS, "ProvisionedTP-MiBpsHrs", "7300", "60"),
    )
    plan = move(cost, file_systems=(files(),))
    (row,) = plan.services
    assert (row.estimated_target, row.estimate_gap) == (None, EstimateGap.SIZE_UNKNOWN)
    assert [item.reasons for item in plan.items if item.today is None] == [
        (MoveReason.TODAY_NOT_PRICED,)
    ]


def test_usage_with_a_cost_and_no_quantity_is_not_hidden() -> None:
    cost = bill(HOURS, used(ELB, "LCUUsage", "0", "3"))
    plan = move(cost, load_balancers=(balancer(),))
    assert [item.today for item in plan.items] == [None, D("14.40")]
    assert plan.services[0].estimate_gap is EstimateGap.SIZE_UNKNOWN


def test_free_usage_has_no_part_in_the_ratio() -> None:
    cost = bill(
        used(OTHER, "DataTransfer-Out-Bytes", "90", "0"),
        used(OTHER, "DataTransfer-Regional-Bytes", "500", "5"),
    )
    plan = move(cost, addresses=(address(attached=True),))
    assert costs(plan) == {Service.TRANSFER: (D("5.00"), D("10.00"))}


def test_a_service_without_a_price_at_the_target_says_so() -> None:
    plan = move(bill(NAT), target(nat_gateway={}), nat_gateways=(gateway(),))
    (item,) = plan.items
    assert item.reasons == (MoveReason.TARGET_NOT_PRICED,)
    assert costs(plan) == {Service.NAT_GATEWAYS: (D("36.00"), None)}


def test_the_regions_with_only_these_services_count() -> None:
    assert resource_regions(account(NO_BILL, nat_gateways=(gateway(),))) == {REGION}
    assert resource_regions(account(NO_BILL, snapshots=(snapshots(1, 1),))) == {REGION}
    assert resource_regions(account(NO_BILL)) == set()


def test_no_traffic_needs_two_weeks_of_age() -> None:
    now = account(NO_BILL).collected_at
    for days, found in ((13, 0), (14, 1)):
        one = balancer(created_at=now - timedelta(days=days))
        assert len(run(NO_BILL, load_balancers=(one,)).suggestions) == found
