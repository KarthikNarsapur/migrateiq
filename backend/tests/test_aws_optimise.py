"""Suggestions for wave 1. Hand-calculated, with the made-up prices of aws_cost_helpers.py."""

from __future__ import annotations

import random
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from aws_cost_helpers import (
    AFTER,
    BEFORE,
    DOCUMENT,
    EC2,
    GIB,
    NO_BILL,
    ON_DEMAND,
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
    price_file,
    server,
    server_bill,
)
from migrateiq.core.aws_costs import Basis, Limit, Reason, compute_costs
from migrateiq.core.aws_inventory import (
    Adjustment,
    AwsInventory,
    BucketStorage,
    Cost,
    CostLine,
    RegionStatus,
    ServerPayment,
)
from migrateiq.core.aws_optimise import (
    Confidence,
    Kind,
    NoPlan,
    Optimisation,
    SkipReason,
    Suggestion,
    SuggestionNote,
    find_savings,
)
from migrateiq.core.service_prices import ServicePrices

D = Decimal
IDLE = cpu(p95=30, average=5, maximum=45)
BUSY = cpu(p95=90)
HALF = cpu(hours=168)
TODAY = inventory().collected_at - timedelta(hours=3)
RED_HAT = "RunInstances:0010"


def check(result: Optimisation) -> None:
    """What must hold for every input."""
    main = [s for s in result.suggestions if s.in_total]
    assert sum((s.saving for s in main), D(0)) >= result.saving >= 0
    assert result.saving <= max(result.today, D(0))
    for one in result.suggestions:
        assert one.today - one.new == one.saving > 0
        assert one.notes == tuple(note for note in SuggestionNote if note in one.notes)
        assert one.new >= 0
        assert one.saving == one.saving.quantize(D("0.01"))
        assert not (one.in_total and one.kind in (Kind.GRAVITON, Kind.COLD_STORAGE, Kind.STOPPED))
    resources = [s.resource for s in main]
    assert len(resources) == len(set(resources)), "a resource is counted twice"


def run(inventory: AwsInventory, prices: Any = PRICES) -> Optimisation:
    result = find_savings(inventory, compute_costs(inventory, prices), prices)
    check(result)
    return result


def optimise(cost: Cost = NO_BILL, **parts: Any) -> Optimisation:
    return run(inventory(cost, **parts))


def pick(result: Optimisation, kind: Kind) -> list[Suggestion]:
    return [one for one in result.suggestions if one.kind is kind]


def one_server(kind: str = "m5.xlarge", rate: str = "0.2", **changes: Any) -> Optimisation:
    """One server that ran the whole of November, paid on demand."""
    operation = changes.get("operation", "RunInstances")
    hours = paid(f"BoxUsage:{kind}", D(rate) * 720, 720, operation=operation)
    return optimise(server_bill(kind, hours), servers=(server(1, kind, **changes),))


# -- Servers ------------------------------------------------------------------------------------


def test_an_idle_server_gets_fewer_vcpus_and_keeps_its_memory() -> None:
    # 30 % of 4 vCPUs at a target of 70 % needs 1.71. r5.large has 2 and the same 16 GiB.
    [found] = pick(one_server(cpu=IDLE), Kind.SMALLER)
    assert (found.current, found.proposed) == ("m5.xlarge", "r5.large")
    assert (found.today, found.new, found.saving) == (D(144), D("93.60"), D("50.40"))
    assert found.confidence is Confidence.MEDIUM
    assert found.in_total


def test_the_memory_is_reduced_only_when_it_was_measured() -> None:
    # 40 % of 16 GiB at a target of 80 % needs 8 GiB.
    memory = cpu(p95=35, average=30, maximum=40)
    [found] = pick(one_server(cpu=IDLE, memory=memory), Kind.SMALLER)
    assert (found.proposed, found.saving) == ("m5.large", D(72))
    [found] = pick(one_server(cpu=IDLE, memory=replace(memory, maximum=41)), Kind.SMALLER)
    assert found.proposed == "r5.large"


@pytest.mark.parametrize(
    "usage", [None, replace(IDLE, hours=167), replace(IDLE, p95=36), BUSY], ids=str
)
def test_no_smaller_size_without_enough_history_or_room(usage: Any) -> None:
    result = one_server(cpu=usage)
    assert pick(result, Kind.SMALLER) == []
    short = usage is None or usage.hours < 168
    assert (SkipReason.CPU_HISTORY in [s.reason for s in result.skipped]) is short


def test_a_peak_that_does_not_fit_makes_it_an_option_with_a_note() -> None:
    result = one_server(cpu=cpu(p95=10, average=6, maximum=100))  # a nightly job
    [found] = pick(result, Kind.SMALLER)
    assert (found.proposed, found.in_total) == ("r5.large", False)
    assert found.notes == (SuggestionNote.PEAK, SuggestionNote.MEMORY_KEPT)
    assert found.confidence is Confidence.LOW
    # 0.14 * 0.8 an hour, on today's type: 115.20 - 80.64.
    assert result.saving == D("34.56")


def test_the_same_generation_is_not_newer() -> None:
    result = one_server("m5.xlarge", "0.2", cpu=BUSY)
    assert pick(result, Kind.NEWER) == []


@pytest.mark.parametrize(("p95", "allowed"), [(None, False), (36, False), (35, True)])
def test_a_full_core_is_not_replaced_by_a_thread_unless_half_is_enough(
    p95: int | None, allowed: bool
) -> None:
    prices = {REGION: price_file(m8i="0.1")}
    usage = None if p95 is None else cpu(p95=p95, average=5, maximum=40)
    hours = paid("BoxUsage:m7a.xlarge", "158.40", 720)
    estate = inventory(
        server_bill("m7a.xlarge", hours), servers=(server(1, "m7a.xlarge", cpu=usage),)
    )
    found = [s for s in run(estate, prices).suggestions if s.proposed == "m8i.xlarge"]
    assert all(SuggestionNote.HALF_CORES in one.notes for one in found)
    assert bool(found) is allowed


def test_a_newer_generation_needs_no_history_but_not_an_old_or_slower_type() -> None:
    # c4, m6i (marked as old here) and m7i-flex are far cheaper in the price list.
    # 0.2 against 0.21 is less than 5 %.
    assert pick(one_server("m4.xlarge", "0.21", cpu=None), Kind.NEWER) == []
    result = one_server("t2.medium", "0.05", cpu=cpu(average=20))
    [found] = pick(result, Kind.NEWER)
    assert (found.proposed, found.saving) == ("t3.medium", D("7.20"))


@pytest.mark.parametrize("usage", [None, cpu(average=21)])
def test_a_burstable_type_is_not_suggested_when_cpu_credits_could_cost_more(usage: Any) -> None:
    assert pick(one_server("t2.medium", "0.05", cpu=usage), Kind.NEWER) == []


def test_a_server_that_is_not_burstable_never_becomes_burstable() -> None:
    result = one_server("m5.large", "0.1", cpu=IDLE)
    assert not [s for s in result.suggestions if s.proposed.startswith("t")]


def test_graviton_is_an_option_outside_the_total() -> None:
    result = one_server(cpu=IDLE)
    [found] = pick(result, Kind.GRAVITON)
    assert (found.proposed, found.saving) == ("r6g.large", D(72))
    assert not found.in_total
    plan = pick(result, Kind.SAVINGS_PLAN)[0]
    assert result.saving == D("50.40") + plan.saving


def test_the_saving_follows_the_price_the_customer_pays() -> None:
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "144", 720, net="72"),
        payments=(paid("BoxUsage:m5.xlarge", "144", 720),),
    )
    [found] = pick(optimise(cost, servers=(server(cpu=IDLE),)), Kind.SMALLER)
    assert (found.today, found.saving) == (D(72), D("25.20"))  # half of 50.40


@pytest.mark.parametrize(
    ("kind", "changes", "reason"),
    [
        ("m5d.xlarge", {}, SkipReason.SPECIAL_HARDWARE),
        ("m5.xlarge", {"operation": "RunInstances:0006"}, SkipReason.NO_PRICE),
        ("x9.large", {}, SkipReason.NO_PRICE),
        ("m5.xlarge", {"tenancy": "dedicated"}, SkipReason.TENANCY),
        ("m5.xlarge", {"lifecycle": "spot"}, SkipReason.SPOT),
        ("m5.xlarge", {"lifecycle": "other"}, SkipReason.OTHER_LIFECYCLE),
        ("m5.xlarge", {"launched_at": AFTER, "type": "m5.large"}, SkipReason.NO_COST),
    ],
)
def test_what_is_not_analysed_is_named(kind: str, changes: Any, reason: SkipReason) -> None:
    result = one_server(kind, **{"cpu": IDLE, **changes})
    assert reason in [s.reason for s in result.skipped]
    assert not [s for s in result.suggestions if s.resource.kind == "server"]


def test_a_stopped_server_has_only_its_disks() -> None:
    stopped = server(state="stopped", cpu=None)
    cost = bill(line("EBS:VolumeUsage.gp3", "24", 300, OTHER))
    shared = (stopped.id, server(2).id)
    result = optimise(
        cost,
        servers=(stopped, server(2, state="stopped"), server(3)),
        disks=(
            disk(1, "gp3", iops=3000, throughput_mibps=125),
            disk(2, "gp3", iops=3000, throughput_mibps=125, attached_to=shared),
            disk(3, "gp3", iops=3000, throughput_mibps=125, attached_to=(server(3).id,)),
        ),
    )
    [found] = pick(result, Kind.STOPPED)
    assert (found.resource.id, found.saving, found.in_total) == (stopped.id, D(16), False)
    assert result.saving == 0


# -- Commitments --------------------------------------------------------------------------------


def test_hours_paid_by_a_commitment_are_not_a_saving() -> None:
    kind = "BoxUsage:m5.xlarge"
    for purchase in (PLANS, RESERVED, "Convertible Reserved Instances"):
        cost = server_bill("m5.xlarge", paid(kind, "100", 720, purchase))
        result = optimise(cost, servers=(server(cpu=IDLE),))
        assert result.suggestions == ()
        assert [s.reason for s in result.skipped] == [SkipReason.COMMITMENT]


def test_a_compute_plan_follows_the_server_and_a_reservation_does_not() -> None:
    kind = "BoxUsage:m5.xlarge"
    fleet = (server(1, cpu=IDLE), server(2, cpu=IDLE))
    # One of two servers is on demand: 144. The plan pays for the other.
    cost = server_bill("m5.xlarge", paid(kind, "144", 720), paid(kind, "100.80", 720, PLANS))
    plan = commitment(hourly_commitment=D("0.14"))
    found = pick(optimise(cost, servers=fleet, commitments=(plan,)), Kind.SMALLER)
    # On demand falls by 35 %: 72 * 0.35 for each.
    assert [s.saving for s in found] == [D("25.20")] * 2
    # With a reservation, or a plan that is not visible, both would pay on demand for r5.large:
    # 187.20 against 144.
    for purchase in (RESERVED, PLANS):
        cost = server_bill("m5.xlarge", paid(kind, "144", 720), paid(kind, "100", 720, purchase))
        assert pick(optimise(cost, servers=fleet), Kind.SMALLER) == []


def test_savings_plan_on_what_remains_after_right_sizing() -> None:
    result = one_server(cpu=IDLE)
    # r5.large: 93.60 on demand. The plan rate is 0.09, and 80 % of it is 0.072 an hour.
    one, three = sorted(pick(result, Kind.SAVINGS_PLAN), key=lambda s: not s.in_total)
    assert "1 year, no upfront, 0.072 USD per hour" in one.proposed
    assert (one.today, one.new, one.saving) == (D("74.88"), D("51.84"), D("23.04"))
    # 3 years: 0.06, so 0.048 an hour.
    assert (three.today, three.new, three.in_total) == (D("74.88"), D("34.56"), False)
    assert result.saving == D("50.40") + D("23.04")


def test_a_plan_that_costs_more_than_on_demand_is_never_suggested() -> None:
    assert pick(one_server("c5.large", "0.1", operation=RED_HAT), Kind.SAVINGS_PLAN) == []


def test_a_plan_is_not_suggested_when_the_customer_already_pays_less() -> None:
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "144", 720, net="100"),
        payments=(paid("BoxUsage:m5.xlarge", "144", 720),),
    )
    # The 1-year rate of 0.14 is 100.80 a month.
    [found] = pick(optimise(cost, servers=(server(cpu=BUSY),)), Kind.SAVINGS_PLAN)
    assert found.proposed.startswith("Compute Savings Plan, 3 years")


def test_a_plan_counts_only_servers_that_ran_the_whole_month() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "72", 360))
    late = server(launched_at=BEFORE.replace(month=11, day=16), cpu=BUSY)
    assert pick(optimise(cost, servers=(late,)), Kind.SAVINGS_PLAN) == []


def test_a_savings_plan_that_is_not_used_up_keeps_servers_out_of_the_total() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "288", 1440))
    fleet = (server(1, cpu=IDLE), server(2, cpu=BUSY))
    plan = commitment(hourly_commitment=D("0.1"))
    result = optimise(cost, servers=fleet, commitments=(plan,))
    assert result.saving == 0
    [found] = pick(result, Kind.SMALLER)
    assert (found.saving, found.in_total) == (D("50.40"), False)
    assert found.notes == (SuggestionNote.MEMORY_KEPT, SuggestionNote.UNUSED_PLAN)
    assert pick(result, Kind.SAVINGS_PLAN) == []


def plan_of(result: Optimisation) -> list[Suggestion]:
    return [one for one in pick(result, Kind.SAVINGS_PLAN) if one.in_total]


def test_part_time_servers_do_not_lower_the_plan_of_the_others() -> None:
    fleet = (server(1), server(2, launched_at=AFTER))
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "204", 1020))
    result = optimise(cost, servers=fleet)
    # The same as for the first server alone: 80 % of 0.14 an hour, and of 144 a month.
    [found] = plan_of(result)
    assert "0.112 USD per hour" in found.proposed
    assert (found.today, found.saving) == (D("115.20"), D("34.56"))
    assert result.no_plan is None


def test_a_part_time_server_that_takes_the_plan_with_a_lower_saving_is_counted() -> None:
    # r5.large comes first (0.09 / 0.13), and with 30 % off it replaces only 1.01 USD for each
    # USD of the plan.
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "144", 720),
        line("APS3-BoxUsage:r5.large", "46.80", 360, net="32.76"),
        payments=(
            paid("BoxUsage:m5.xlarge", "144", 720),
            paid("BoxUsage:r5.large", "46.80", 360),
        ),
    )
    result = optimise(cost, servers=(server(1), server(2, "r5.large", launched_at=TODAY, cpu=HALF)))
    [found] = plan_of(result)
    # 0.112 an hour, 32.40 USD of it a month on r5.large: 48.24 / 0.14 * 0.2 + 32.76.
    assert found.today == D("101.67")


def test_no_plan_where_a_reservation_covers_unknown_hours() -> None:
    """m5.large runs in office hours and takes the reservation then, m5.xlarge at night."""
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "129.60", 720),
        line("APS3-BoxUsage:m5.large", "18", 300),
        payments=(
            paid("BoxUsage:m5.xlarge", "30", 150),
            paid("BoxUsage:m5.xlarge", "68.40", 570, RESERVED),
            paid("BoxUsage:m5.large", "18", 300, RESERVED),
        ),
    )
    owned = commitment(
        "reserved_server", region=REGION, description="m5.xlarge", count=1, hourly_commitment=None
    )
    fleet = (server(1), server(2, "m5.large", launched_at=AFTER))
    result = optimise(cost, servers=fleet, commitments=(owned,))
    assert plan_of(result) == []
    assert result.no_plan is NoPlan.HOURS_UNKNOWN


def test_a_plan_that_a_deleted_server_used_at_night_is_not_used_up() -> None:
    """The bill has 300 hours of a server that runs by day, and 720 of a deleted one."""
    cost = bill(
        line("APS3-BoxUsage:m4.xlarge", "151.20", 720),
        line("APS3-BoxUsage:m5.xlarge", "186", 1020),
        payments=(
            paid("BoxUsage:m4.xlarge", "151.20", 720),
            paid("BoxUsage:m5.xlarge", "144", 720),
            paid("BoxUsage:m5.xlarge", "42", 300, PLANS),
        ),
    )
    owned = commitment(hourly_commitment=D(42) / 720)
    fleet = (
        server(1, "m4.xlarge", cpu=BUSY),
        server(2, launched_at=AFTER, cpu=cpu(hours=140)),
    )
    result = optimise(cost, servers=fleet, commitments=(owned,))
    assert (plan_of(result), result.no_plan) == ([], NoPlan.PLAN_NOT_USED_UP)
    assert result.saving == 0


def test_the_reason_why_there_is_no_plan() -> None:
    assert one_server().no_plan is None
    assert one_server("c5.large", "0.1", operation=RED_HAT).no_plan is NoPlan.NO_SAVING
    assert one_server(rate="0.14").no_plan is NoPlan.NO_SAVING
    assert optimise().no_plan is NoPlan.NO_SERVERS
    late = server(launched_at=BEFORE.replace(month=11, day=16))
    half = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "72", 360))
    assert optimise(half, servers=(late,)).no_plan is NoPlan.NONE_ALL_MONTH
    again = server(launched_at=AFTER, cpu=cpu())
    bill_of_it = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720))
    assert optimise(bill_of_it, servers=(again,)).no_plan is None
    full = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720))
    plan = commitment(hourly_commitment=D("0.1"))
    unused = optimise(full, servers=(server(),), commitments=(plan,))
    assert unused.no_plan is NoPlan.PLAN_NOT_USED_UP
    unread = (RegionStatus(REGION, ("commitments",)),)
    assert optimise(full, servers=(server(),), regions=unread).no_plan is NoPlan.COMMITMENTS_UNREAD


def test_part_time_servers_of_one_type_count_only_when_all_change_alike() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "120", 600))
    for second, in_total in ((IDLE, True), (BUSY, False)):
        fleet = (
            server(1, cpu=IDLE, launched_at=AFTER),
            server(2, cpu=second, launched_at=AFTER),
        )
        result = optimise(cost, servers=fleet)
        assert {one.in_total for one in pick(result, Kind.SMALLER)} == {in_total}
        noted = [SuggestionNote.HOURS_SHARED in s.notes for s in pick(result, Kind.SMALLER)]
        assert set(noted) == {not in_total}
        assert Limit.HOURS_SHARED in result.limits
    assert Limit.HOURS_SHARED not in optimise(cost, servers=fleet[:1]).limits


def test_a_change_is_an_option_when_nobody_knows_how_long_it_ran() -> None:
    cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720))
    prices = {REGION: price_file(m8i="0.15")}
    cases = (
        (AFTER, None, False),
        (AFTER, cpu(hours=100), True),
        (BEFORE, None, True),  # it ran since before the month
    )
    for launched, usage, in_total in cases:
        estate = inventory(cost, servers=(server(launched_at=launched, cpu=usage),))
        result = find_savings(estate, compute_costs(estate, prices), prices)
        [found] = pick(result, Kind.NEWER)
        assert found.in_total is in_total
        assert found.notes == (() if in_total else (SuggestionNote.HOURS_UNCLEAR,))
        assert (SkipReason.HOURS_UNCLEAR in [s.reason for s in result.skipped]) is not in_total
        assert (result.saving > 0) is in_total


def test_a_database_without_cpu_data_or_with_part_of_the_hours_gets_no_reservation() -> None:
    cost = db_bill("db.r5.large", "180")
    for usage, kinds in ((None, 0), (cpu(hours=168), 0), (cpu(), 2)):
        result = optimise(cost, databases=(database(kind="db.r5.large", cpu=usage),))
        assert len(pick(result, Kind.RESERVATION)) == kinds


def test_without_a_bill_only_machines_that_always_run_get_a_commitment() -> None:
    office = cpu(hours=100)
    fleet = [server(n, launched_at=AFTER, cpu=office) for n in range(2, 11)]
    assert optimise(servers=tuple(fleet)).no_plan is NoPlan.NONE_ALL_MONTH
    result = optimise(servers=(server(1), *fleet))
    # Only the first: 80 % of 0.2 and of 0.14 an hour, for 730 hours.
    assert [(s.saving, s.in_total) for s in plan_of(result)] == [(D("35.04"), True)]
    for usage, reason in (
        (office, SkipReason.NOT_ALWAYS_ON),
        (None, SkipReason.HOURS_UNCLEAR),
    ):
        result = optimise(databases=(database(kind="db.r5.large", cpu=usage),))
        assert pick(result, Kind.RESERVATION) == []
        assert reason in [one.reason for one in result.skipped]
        assert result.saving == 0


def test_a_new_server_with_a_discount_may_use_the_plan_first() -> None:
    """Linux has 30 % off, Windows nothing. On Linux the plan saves 0.1 of 7.1 parts only."""
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "288", 720),
        line("APS3-BoxUsage:m5.large", "36", 360, net="25.20"),
        payments=(
            paid("BoxUsage:m5.xlarge", "288", 720, operation=WINDOWS),
            paid("BoxUsage:m5.large", "36", 360),
        ),
    )
    windows = server(1, operation=WINDOWS)
    middle = server(2, "m5.large", launched_at=BEFORE.replace(month=11, day=16))
    # 80 % of 0.34 is 0.272 an hour, or 195.84 a month. m5.large runs all the time now and uses
    # 0.07 an hour of it, 50.40, on which nothing is saved. The rest replaces 0.4 / 0.34.
    [found] = plan_of(optimise(cost, servers=(windows, middle)))
    assert found.today == D("221.50")
    # A new server without a cost is taken to have the same discount: 0.14 an hour more.
    new = server(3, launched_at=AFTER)
    result = optimise(cost, servers=(windows, middle, new))
    [found] = plan_of(result)
    assert found.today == D("203.71")
    assert Limit.UNBILLED_SERVERS in result.limits
    # Without another Linux server its price is not known.
    alone = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "288", 720, operation=WINDOWS))
    result = optimise(alone, servers=(windows, new))
    assert (plan_of(result), result.no_plan) == ([], NoPlan.UNBILLED_SERVERS)
    option = max(pick(result, Kind.SAVINGS_PLAN), key=lambda one: "1 year" in one.proposed)
    assert option.notes == (SuggestionNote.UNBILLED_SERVERS,)


def test_a_server_that_a_new_reservation_covers_in_part_may_use_the_plan_first() -> None:
    """The reservation was bought after the month and is for a small part of m5.4xlarge. The plan
    then goes to the rest of it, on which Linux with 40 % off saves nothing."""
    windows = tuple(server(number, "t3.medium", operation=WINDOWS) for number in range(3, 43))
    big = tuple(server(number, "m5.4xlarge") for number in (1, 2))

    def estate(linux_net: str, how: str, count: int = 3) -> Optimisation:
        owned = commitment(
            "reserved_server",
            region=REGION,
            description="m5.large",
            count=count,
            hourly_commitment=None,
        )
        cost = bill(
            line("APS3-BoxUsage:m5.4xlarge", "1152", 1440, net=linux_net),
            line("APS3-BoxUsage:t3.medium", "1728", 28800),
            payments=(
                paid("BoxUsage:m5.4xlarge", "1152", 1440, how),
                paid("BoxUsage:t3.medium", "1728", 28800, operation=WINDOWS),
            ),
        )
        return optimise(cost, servers=(*big, *windows), commitments=(owned,))

    result = estate("691.20", ON_DEMAND)
    assert (plan_of(result), result.no_plan) == ([], NoPlan.NO_SAVING)
    assert SkipReason.COMMITMENT in [one.reason for one in result.skipped]
    # At list price it saves more there than on Windows.
    result = estate("1152", ON_DEMAND)
    assert (len(plan_of(result)), result.no_plan) == (1, None)
    # With no hour on demand in the bill, nobody knows what it would cost.
    result = estate("1152", RESERVED, count=20)
    assert (plan_of(result), result.no_plan) == ([], NoPlan.COVERED_SERVERS)
    option = max(pick(result, Kind.SAVINGS_PLAN), key=lambda one: "1 year" in one.proposed)
    assert option.notes == (SuggestionNote.COVERED_SERVERS,)


@pytest.mark.parametrize("windows_net", ["259.20", "172.80"])
def test_a_server_that_gives_up_a_plan_counts_nothing_for_it(windows_net: str) -> None:
    """The plan pays for a tenth of t2.medium, and saves less on t3.medium. Linux has 10 % off."""
    cost = bill(
        line("APS3-BoxUsage:t2.medium", "34.92", 720, net="31.68"),
        line("APS3-BoxUsage:m5.xlarge", "288", 720, net=windows_net),
        payments=(
            paid("BoxUsage:t2.medium", "32.40", 648),
            paid("BoxUsage:t2.medium", "2.52", 72, PLANS),
            paid("BoxUsage:m5.xlarge", "288", 720, operation=WINDOWS),
        ),
    )
    fleet = (server(1, "t2.medium", cpu=IDLE), server(2, operation=WINDOWS, cpu=BUSY))
    owned = commitment(hourly_commitment=D("0.0035"))
    result = optimise(cost, servers=fleet, commitments=(owned,))
    [found] = [one for one in result.suggestions if one.proposed == "t3.medium"]
    # 29.16 now, and 25.92 when all of its hours are on demand.
    assert (found.in_total, found.saving) == (True, D("3.24"))


@pytest.mark.parametrize(
    ("m4_net", "t3_net", "in_total"),
    [("120.8304", "28.80", False), ("150.768", "28.80", True), ("120.8304", "23.04", True)],
)
def test_a_change_that_takes_a_plan_from_a_server_where_it_is_worth_more_is_an_option(
    m4_net: str, t3_net: str, in_total: bool
) -> None:
    """The plan pays for m5.4xlarge, and then for a hundredth of m4.xlarge. It saves more on the
    newer type, so AWS uses it there first. That costs money if only m4 has 20 % off."""
    cost = bill(
        line("APS3-BoxUsage:m5.4xlarge", "406.80", 720),
        line("APS3-BoxUsage:m4.xlarge", "150.768", 720, net=m4_net),
        line("APS3-BoxUsage:t3.medium", "28.80", 720, net=t3_net),
        payments=(
            paid("BoxUsage:m5.4xlarge", "406.80", 720, PLANS),
            paid("BoxUsage:m4.xlarge", "149.688", 712.8),
            paid("BoxUsage:m4.xlarge", "1.08", 7.2, PLANS),
            paid("BoxUsage:t3.medium", "28.80", 720),
        ),
    )
    fleet = (
        server(1, "m5.4xlarge", cpu=BUSY),
        server(2, "m4.xlarge", cpu=IDLE),
        server(3, "t3.medium", cpu=BUSY),
    )
    owned = commitment(hourly_commitment=D("0.5665"))
    result = optimise(cost, servers=fleet, commitments=(owned,))
    found = [one for one in result.suggestions if one.resource.id == fleet[1].id]
    assert any(one.in_total for one in found) is in_total
    assert any(SuggestionNote.PLAN_MOVES in one.notes for one in found) is not in_total


def test_a_discount_that_is_larger_than_the_linux_cost_does_not_hide_the_plan() -> None:
    """The line has both systems, so all of its discount can be the one of Linux."""
    cost = bill(
        line("APS3-BoxUsage:m5.xlarge", "1584", 4320, net="1425.60"),
        line("APS3-BoxUsage:m5.large", "216", 2160, net="194.40"),
        payments=(
            paid("BoxUsage:m5.xlarge", "144", 720),
            paid("BoxUsage:m5.xlarge", "1440", 3600, operation=WINDOWS),
            paid("BoxUsage:m5.large", "216", 2160),
        ),
    )
    fleet = [server(1), *(server(n, operation=WINDOWS) for n in range(2, 7))]
    fleet += [server(n, "m5.large") for n in range(7, 10)]
    [found] = plan_of(optimise(cost, servers=tuple(fleet)))
    assert found.saving > 80


def test_a_new_database_does_not_take_the_advice_from_the_others() -> None:
    cost = bill(line("InstanceUsage:db.r5.large", "900", 3600, RDS))
    for count in (5, 6):
        fleet = tuple(database(f"d{n}", "db.r5.large", cpu=BUSY) for n in range(count))
        assert optimise(cost, databases=fleet).saving == D(144)


def test_why_a_class_of_databases_gets_no_reservation() -> None:
    for kind, amount, reason in (
        ("db.m5.xlarge", "288", SkipReason.NO_RESERVATION),
        ("db.r5.xlarge", "648", SkipReason.RESERVATION_NOT_CHEAPER),
    ):
        result = optimise(db_bill(kind, amount), databases=(database(kind=kind, cpu=BUSY),))
        [found] = [one for one in result.skipped if one.resource.kind == "database_class"]
        assert found.reason is reason
    # One made in the middle of the month has not run for a whole one.
    half = bill(line("InstanceUsage:db.r5.large", "90", 360, RDS))
    result = optimise(half, databases=(database(kind="db.r5.large", cpu=BUSY),))
    assert [one.reason for one in result.skipped] == [SkipReason.NOT_ALWAYS_ON]


def test_a_bucket_without_a_price_for_colder_storage_is_named() -> None:
    document = {
        **DOCUMENT,
        "units": {**DOCUMENT["units"], "bucket": dict(DOCUMENT["units"]["bucket"])},
    }
    del document["units"]["bucket"]["TimedStorage-SIA-ByteHrs"]
    cost = bill(line("TimedStorage-ByteHrs", "25", 1000, S3))
    result = run(inventory(cost, buckets=(bucket(),)), {REGION: price_file(document=document)})
    assert [one.reason for one in result.skipped] == [SkipReason.NO_PRICE]


def test_the_codes_that_the_api_shows() -> None:
    """They are stored in results, so a change of one needs a change of the contract."""
    assert [str(note) for note in SuggestionNote] == [
        "too_small_for_the_highest_peak",
        "memory_not_reduced",
        "half_core_vcpus",
        "needs_todays_discount",
        "hours_not_known",
        "hours_shared",
        "existing_plan_may_already_pay",
        "an_existing_plan_may_move_to_another_server",
        "instead_of_1_year",
        "a_new_server_may_use_the_plan",
        "a_server_with_a_commitment_may_use_the_plan",
        "at_list_price_because_the_bill_has_no_full_month",
        "its_public_addresses_are_freed_too",
        "at_most",
        "aws_only_estimates_its_traffic",
        "at_list_price_because_the_bill_has_an_unexpected_price",
    ]


def test_a_saving_that_needs_the_same_discount_is_not_in_the_total() -> None:
    """r5.large has a list price of 0.13. The customer pays 0.12 or 0.14 for m5.xlarge."""
    for net, in_total in (("86.40", False), ("100.80", True)):
        cost = bill(
            line("APS3-BoxUsage:m5.xlarge", "144", 720, net=net),
            payments=(paid("BoxUsage:m5.xlarge", "144", 720),),
        )
        result = optimise(cost, servers=(server(cpu=IDLE),))
        [found] = pick(result, Kind.SMALLER)
        assert found.in_total is in_total
        assert (SuggestionNote.NEEDS_DISCOUNT in found.notes) is not in_total
        assert Limit.SAME_DISCOUNT in result.limits
        assert (result.saving > 0) is in_total


def test_what_the_reader_must_be_told_about_a_bill() -> None:
    always = {Limit.MONTHLY_TOTALS, Limit.NEW_FOR_OLD, Limit.SAME_DISCOUNT}
    assert always <= set(one_server().limits)
    assert not always & set(optimise(servers=(server(),)).limits)
    # 1.4 % of this plan is unused.
    for hourly, told in (("0.142", True), ("0.14", False)):
        cost = server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "100.80", 720, PLANS))
        plan = commitment(hourly_commitment=D(hourly))
        result = optimise(cost, servers=(server(),), commitments=(plan,))
        assert (Limit.PLAN_NEARLY_USED in result.limits) is told


def test_unread_commitments_mean_no_advice_on_commitments() -> None:
    estate = inventory(
        server_bill("m5.xlarge", paid("BoxUsage:m5.xlarge", "144", 720)),
        servers=(server(cpu=BUSY),),
        regions=(RegionStatus(REGION, ()), RegionStatus("us-east-1", ("commitments",))),
    )
    result = run(estate)
    assert pick(result, Kind.SAVINGS_PLAN) == []
    assert Limit.COMMITMENTS_UNREAD in result.limits


def test_a_database_reservation_after_right_sizing() -> None:
    result = optimise(db_bill("db.m5.xlarge", "288"), databases=(database(cpu=IDLE),))
    # db.r5.large: 0.25 * 720 on demand, 0.2 * 720 reserved.
    one, three = pick(result, Kind.RESERVATION)
    assert (one.today, one.new, one.in_total) == (D(180), D(144), True)
    assert one.proposed == "1 Reserved Instance, 1 year, no upfront"
    # 1,800 upfront is 50 a month, and 0.1 * 720.
    assert (three.today, three.new, three.in_total) == (D(180), D(122), False)
    assert (one.upfront, str(three.upfront)) == (None, "1800.00")
    assert (one.notes, three.notes) == ((), (SuggestionNote.THREE_YEARS,))
    assert result.saving == D(108) + D(36)


def test_a_database_reservation_leaves_a_fifth_out() -> None:
    cost = bill(line("InstanceUsage:db.r5.large", "900", 3600, RDS))
    fleet = tuple(database(f"d{n}", "db.r5.large", cpu=BUSY) for n in range(5))
    one, _ = pick(optimise(cost, databases=fleet), Kind.RESERVATION)
    assert one.proposed.startswith("4 Reserved Instances")
    assert one.saving == D(144)


def test_no_database_reservation_that_costs_more() -> None:
    result = optimise(
        db_bill("db.r5.xlarge", "648"), databases=(database(kind="db.r5.xlarge", cpu=BUSY),)
    )
    assert pick(result, Kind.RESERVATION) == []
    cost = bill(line("InstanceUsage:db.r5.large", "180", 720, RDS, net="140"))
    result = optimise(cost, databases=(database(kind="db.r5.large", cpu=BUSY),))
    assert [s.in_total for s in pick(result, Kind.RESERVATION)] == [False]


# -- Disks --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "iops", "proposed", "new"),
    [
        # 100 * 0.08 + 3 * 0.04: gp2 reaches 128 MiB/s, gp3 includes 125.
        (100, 300, "gp3, 3000 IOPS, 128 MiB/s", "8.12"),
        # 2,000 * 0.08 + 3,000 * 0.005 + 125 * 0.04
        (2000, 6000, "gp3, 6000 IOPS, 250 MiB/s", "180"),
        # 10,000 * 0.08 + 13,000 * 0.005 + 125 * 0.04
        (10_000, None, "gp3, 16000 IOPS, 250 MiB/s", "870"),
    ],
)
def test_gp3_gets_the_same_iops_and_throughput(
    size: int, iops: int | None, proposed: str, new: str
) -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", D(size) / 10, size, OTHER))
    [found] = optimise(cost, disks=(disk(size=size, iops=iops),)).suggestions
    assert (found.proposed, found.new) == (proposed, D(new))
    assert (found.confidence, found.in_total) == (Confidence.HIGH, True)


def test_gp3_is_not_suggested_where_it_costs_more() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "0.2", 2, OTHER))  # 0.16 + 0.12 is more than 0.2
    assert optimise(cost, disks=(disk(size=2),)).suggestions == ()


def test_an_unattached_volume_has_one_suggestion() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "10", 100, OTHER))
    [found] = optimise(cost, disks=(disk(state="available", attached_to=()),)).suggestions
    assert (found.kind, found.saving, found.new) == (Kind.UNATTACHED, D(10), D(0))


def test_a_disk_without_a_full_month_in_the_bill_is_an_option_at_list_price() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "9", 200, OTHER))  # less than half of the list price
    late = TODAY - timedelta(days=3)
    stopped = server(state="stopped", cpu=None)
    result = optimise(
        cost,
        servers=(stopped,),
        disks=(
            disk(1, created_at=BEFORE),
            disk(2, created_at=late),
            disk(3, created_at=late, state="available", attached_to=()),
        ),
    )
    [spare] = pick(result, Kind.UNATTACHED)
    [kept] = pick(result, Kind.STOPPED)
    old, new = sorted(pick(result, Kind.GP3), key=lambda one: one.resource.id or "")
    assert (spare.today, spare.in_total, spare.notes) == (
        D(10),
        False,
        (SuggestionNote.LIST_PRICE,),
    )
    assert (new.today, new.in_total, new.notes) == (D(10), False, (SuggestionNote.LIST_PRICE,))
    assert (old.today, old.in_total, old.notes) == (D("4.50"), True, ())
    # One of its two disks is at list price.
    assert (kept.today, kept.notes) == (D("14.50"), (SuggestionNote.LIST_PRICE,))
    assert result.saving == old.saving


def test_a_disk_made_just_after_the_month_began_keeps_its_real_cost() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "69.998", "999.977", OTHER))
    made = datetime(2026, 11, 1, 0, 1, tzinfo=UTC)
    result = optimise(cost, disks=(disk(size=1000, created_at=made),))
    [found] = pick(result, Kind.GP3)
    assert (found.today, found.in_total, found.notes) == (D("69.99"), True, ())
    assert result.saving == found.saving > 0


def test_a_volume_that_is_going_away_has_none() -> None:
    cost = bill(line("EBS:VolumeUsage.gp2", "10", 100, OTHER))
    assert optimise(cost, disks=(disk(state="deleting"),)).suggestions == ()


# -- Databases and buckets ----------------------------------------------------------------------


def db_bill(kind: str, amount: str, usage: str = "InstanceUsage") -> Cost:
    return bill(line(f"APS3-{usage}:{kind}", amount, 720, RDS))


def test_databases_keep_their_memory_because_its_use_is_not_known() -> None:
    result = optimise(db_bill("db.m4.xlarge", "360"), databases=(database(kind="db.m4.xlarge"),))
    [found] = pick(result, Kind.NEWER)
    assert (found.proposed, found.saving) == ("db.m5.xlarge", D(72))
    assert pick(result, Kind.SAVINGS_PLAN) == []
    result = optimise(
        db_bill("db.m5.xlarge", "576", "Multi-AZUsage"),
        databases=(database(cpu=IDLE, multi_az=True),),
    )
    [found] = pick(result, Kind.SMALLER)
    assert (found.proposed, found.saving) == ("db.r5.large", D(216))
    [option] = pick(result, Kind.GRAVITON)
    assert (option.proposed, option.saving, option.in_total) == ("db.r6g.large", D(288), False)


def test_a_stopped_database_and_a_reserved_one_get_no_suggestion() -> None:
    cost = db_bill("db.m5.xlarge", "288")
    assert optimise(cost, databases=(database(status="stopped"),)).suggestions == ()
    reserved = commitment(
        "reserved_database", region=REGION, description="db.m5.xlarge", hourly_commitment=None
    )
    result = optimise(cost, databases=(database(cpu=IDLE),), commitments=(reserved,))
    assert result.suggestions == ()
    assert [s.reason for s in result.skipped] == [SkipReason.COMMITMENT]


def test_cheaper_s3_storage_is_an_option_outside_the_total() -> None:
    cost = bill(line("TimedStorage-ByteHrs", "25", 1000, S3))
    result = optimise(cost, buckets=(bucket(),))
    [found] = result.suggestions
    # 0.0125 against the last tier, 0.02.
    assert (found.saving, found.in_total, result.saving) == (D("9.37"), False, D(0))


@pytest.mark.parametrize(
    "changes",
    [
        {"objects": None},
        {"objects": 10_000_000},  # about 100 KiB each
        {"storage": (BucketStorage("StandardStorage", 99 * GIB),)},
        {"storage": (BucketStorage("GlacierStorage", 1000 * GIB),)},
    ],
)
def test_no_s3_option_when_it_may_not_pay(changes: Any) -> None:
    cost = bill(line("TimedStorage-ByteHrs", "25", 1000, S3))
    assert optimise(cost, buckets=(bucket(**changes),)).suggestions == ()


# -- The whole ----------------------------------------------------------------------------------


def test_credits_do_not_hide_a_saving() -> None:
    cost = bill(
        line("EBS:VolumeUsage.gp2", "10", 100, OTHER),
        adjustments=(Adjustment("Credit", D(-10)),),
    )
    result = optimise(cost, disks=(disk(),))
    assert (result.today, result.credits, result.saving) == (D(10), D(-10), D("1.88"))


def test_the_saving_is_never_above_a_bill_with_negative_lines() -> None:
    cost = bill(
        line("EBS:VolumeUsage.gp2", "10", 100, OTHER), line("Correction", "-9.50", 1, "Other")
    )
    result = optimise(cost, disks=(disk(state="available", attached_to=()),))
    assert (result.today, result.saving) == (D("0.50"), D("0.50"))


def test_list_prices_lower_the_confidence() -> None:
    result = optimise(servers=(server(cpu=IDLE),), disks=(disk(),))
    assert result.basis is Basis.LIST
    assert result.today == D(156)  # 0.2 * 730 + 10
    assert pick(result, Kind.SMALLER)[0].confidence is Confidence.LOW
    assert pick(result, Kind.GP3)[0].confidence is Confidence.MEDIUM


def test_unread_regions_and_other_services_are_named() -> None:
    unread = RegionStatus("us-east-1", ("servers",))
    result = optimise(
        bill(line("Requests", "5", 1, "Amazon Simple Queue Service")),
        regions=(RegionStatus(REGION, ()), unread),
    )
    assert result.unread == (unread,)
    assert [(u.reason, u.amount) for u in result.unmatched] == [(Reason.OTHER_SERVICE, D(5))]


def test_an_empty_account() -> None:
    result = optimise()
    assert (result.today, result.saving, result.suggestions) == (D(0), D(0), ())


def test_only_fresh_verified_prices_may_be_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    assert optimise().customer_presentable
    assert not run(inventory(), {}).customer_presentable
    monkeypatch.setattr(ServicePrices, "presentable", False)
    assert not optimise().customer_presentable


def random_estate(seed: int) -> AwsInventory:
    pick_one = random.Random(seed)  # noqa: S311
    kinds = ("t2.medium", "m4.xlarge", "m5.xlarge", "m5.large", "m5d.xlarge", "m6g.xlarge", "x.y")
    operations = ("RunInstances", WINDOWS)
    servers = tuple(
        server(
            number,
            pick_one.choice(kinds),
            operation=pick_one.choice(operations),
            state=pick_one.choice(("running", "running", "stopped")),
            lifecycle=pick_one.choice(("on-demand", "on-demand", "spot")),
            launched_at=pick_one.choice((BEFORE, AFTER, AFTER - timedelta(days=25))),
            cpu=pick_one.choice((None, IDLE, BUSY)),
        )
        for number in range(1, 40)
    )
    disks = tuple(
        disk(
            number,
            pick_one.choice(("gp2", "gp3", "io1")),
            pick_one.randint(1, 5000),
            iops=pick_one.choice((None, 3000, 9000)),
            throughput_mibps=pick_one.choice((None, 125, 300)),
            state=pick_one.choice(("available", "in-use")),
            attached_to=pick_one.choice(((), (servers[number % 39].id,))),
            created_at=(None, BEFORE, AFTER, BEFORE.replace(month=11, day=16))[number % 4],
        )
        for number in range(1, 60)
    )
    lines: list[CostLine] = []
    payments: list[ServerPayment] = []

    def money(high: int) -> Decimal:
        return D(pick_one.randint(-high // 20, high)) / 7

    for kind in kinds:
        for usage in ("BoxUsage", "SpotUsage"):
            amount = money(20_000)
            lines.append(line(f"APS3-{usage}:{kind}", amount, money(90_000), net=amount * D("0.9")))
            payments += [
                paid(f"{usage}:{kind}", money(9_000), money(40_000), purchase, operation)
                for purchase in (ON_DEMAND, PLANS, RESERVED)
                for operation in operations
                if pick_one.random() < 0.6
            ]
    for usage in ("VolumeUsage.gp2", "VolumeUsage.gp3", "VolumeP-IOPS.gp3", "VolumeUsage.piops"):
        lines.append(line(f"EBS:{usage}", money(30_000), money(900_000), OTHER))
    lines.append(line("APS3-InstanceUsage:db.m4.xlarge", money(9000), money(9000), RDS))
    return inventory(
        bill(*lines, payments=tuple(payments)) if seed % 5 else NO_BILL,
        servers=servers,
        disks=disks,
        databases=(database(kind="db.m4.xlarge"), database("b", "db.m4.xlarge", engine="postgres")),
        commitments=pick_one.choice(((), (commitment(hourly_commitment=D("0.3")),))),
    )


@pytest.mark.parametrize("seed", range(150))
def test_the_rules_hold_for_random_accounts(seed: int) -> None:
    estate = random_estate(seed)
    costs = compute_costs(estate, PRICES)
    if costs.bill is not None:
        rest = sum((u.amount for u in costs.unmatched), D(0))
        assert abs(costs.matched + rest - costs.bill) < D("1e-9")
        billed = sum((max(c.net_amortized or D(0), D(0)) for c in estate.cost.lines), D(0))
        assert costs.matched <= billed
    result = run(estate)
    by_resource: dict[Any, Decimal] = {}
    for one in result.suggestions:
        if one.in_total and one.resource.kind != "account":
            by_resource[one.resource] = by_resource.get(one.resource, D(0)) + one.saving
    for one, cost in zip(estate.disks, costs.disks, strict=True):
        saved = sum(v for r, v in by_resource.items() if (r.kind, r.id) == ("disk", one.id))
        assert saved <= (cost or 0) + D("1e-6")
    # A plan covers only what the other suggestions leave.
    on_demand = sum((s.on_demand for s in costs.servers if s), D(0))
    changed = sum((v for r, v in by_resource.items() if r.kind == "server"), D(0))
    for plan in pick(result, Kind.SAVINGS_PLAN):
        assert plan.today <= on_demand - changed + 1
    # The order of the lists changes nothing.
    turned = replace(
        estate,
        servers=estate.servers[::-1],
        disks=estate.disks[::-1],
        cost=replace(estate.cost, lines=estate.cost.lines[::-1]),
    )
    assert run(turned).suggestions == result.suggestions


@pytest.mark.benchmark
def test_the_largest_account_is_quick() -> None:
    kinds = ("t2.medium", "m4.xlarge", "m5.xlarge", "m5.large")
    payments = tuple(paid(f"BoxUsage:{k}", "100000", 900_000) for k in kinds)
    estate = inventory(
        bill(
            *(line(f"APS3-BoxUsage:{k}", "100000", 900_000, EC2) for k in kinds),
            line("EBS:VolumeUsage.gp2", "200000", 2_000_000, OTHER),
            line("InstanceUsage:db.m5.xlarge", "576000", 1_440_000, RDS),
            line("TimedStorage-ByteHrs", "250000", 10_000_000, S3),
            payments=payments,
        ),
        servers=tuple(server(n, kinds[n % 4], cpu=IDLE) for n in range(5_000)),
        disks=tuple(disk(n) for n in range(20_000)),
        databases=tuple(database(f"d{n}", cpu=IDLE) for n in range(2_000)),
        buckets=tuple(bucket(f"b{n}") for n in range(10_000)),
        commitments=tuple(
            commitment("reserved_database", region=REGION, description=f"db.r{n}.large")
            for n in range(2_000)
        ),
    )
    started = time.perf_counter()
    result = run(estate)
    assert time.perf_counter() - started < 20
    assert len(result.suggestions) > 25_000
