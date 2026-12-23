"""The claimed saving is never above the real one.

Each random account starts from what is really true: what every server and database is, how it was
paid for, which discount applies and which commitments exist. A small copy of AWS's billing rules
makes last month's bill from it, hour by hour, and the cost of a month before and after the
suggestions. The calculation sees only the inventory and the bill.
"""

from __future__ import annotations

import random
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from aws_cost_helpers import (
    BEFORE,
    MONTH,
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
    commitment,
    cpu,
    database,
    disk,
    inventory,
    line,
    paid,
    server,
)
from migrateiq.core.aws_costs import compute_costs
from migrateiq.core.aws_inventory import AwsInventory, Commitment, Usage
from migrateiq.core.aws_optimise import Kind, find_savings
from migrateiq.core.service_prices import Deployment, Payment, Plan

D = Decimal
ZERO = D(0)
P = PRICES[REGION]
LINUX = "RunInstances"
UNITS = {"medium": 1, "large": 2, "xlarge": 4, "4xlarge": 16}
RESERVED_RATE = D("0.6")  # of the on-demand price

# The hours of the day a server runs. The bill has only the sum of a month.
RUNS = {"always": range(24), "office": range(8, 18), "night": range(6), "half": range(12)}
MIDDLE = BEFORE.replace(month=11, day=16)
YEAR_END = BEFORE.replace(month=12, day=22)  # when the file is made
LIST_MONTH = D(730) / 720  # without a bill, a month has 730 hours

type Machine = tuple[str, str, str]  # type, operation and when it runs


@dataclass(frozen=True)
class Truth:
    """What the customer really has."""

    reserved: dict[str, Decimal]  # units by family
    family_plan: tuple[str, Decimal]  # an EC2 Instance plan: family, USD per hour
    compute_plan: Decimal  # USD per hour
    discount: dict[str, Decimal]  # on demand, by operation
    reserved_discount: Decimal


def split(name: str) -> tuple[str, int]:
    family, _, size = name.partition(".")
    return family, UNITS[size]


def hour(fleet: Sequence[Machine], truth: Truth) -> dict[tuple[str, str, str], list[Decimal]]:
    """One hour as AWS bills it: reservations, then plans where they save most, then on demand.
    (type, operation, purchase) to share of hours, before and after discounts."""
    rows: dict[tuple[str, str, str], list[Decimal]] = defaultdict(lambda: [ZERO, ZERO, ZERO])

    def add(machine: Machine, purchase: str, share: Decimal, gross: Decimal, net: Decimal) -> None:
        for index, value in enumerate((share, gross, net)):
            rows[*machine[:2], purchase][index] += value

    units = dict(truth.reserved)
    open_shares = []
    for machine in fleet:
        name, operation, _ = machine
        family, size = split(name)
        used = min(units.get(family, ZERO), D(size)) if operation == LINUX else ZERO
        if used:
            units[family] -= used
            gross = P.ec2_on_demand(name, operation) * RESERVED_RATE * used / size
            net = gross * (1 - truth.reserved_discount)
            add(machine, RESERVED, used / size, gross, net)
        open_shares.append([machine, 1 - used / size])

    def rate(machine: Machine, plan: Plan) -> Decimal:
        # The price list of the tests has only this EC2 Instance rate, the lowest there is.
        terms = (3, Payment.ALL_UPFRONT) if plan is Plan.INSTANCE else (1, Payment.NO_UPFRONT)
        return P.ec2_savings_plan(*machine[:2], plan, *terms)

    for plan, family, money in (
        (Plan.INSTANCE, *truth.family_plan),
        (Plan.COMPUTE, None, truth.compute_plan),
    ):
        order = sorted(open_shares, key=lambda o: rate(o[0], plan) / P.ec2_on_demand(*o[0][:2]))
        for one in order:
            machine, share = one
            if family and split(machine[0])[0] != family:
                continue
            covered = min(share, money / rate(machine, plan))
            if covered:
                money -= covered * rate(machine, plan)
                one[1] -= covered
                spent = covered * rate(machine, plan)
                add(machine, PLANS, covered, spent, spent)
    for machine, share in open_shares:
        if share:
            gross = share * P.ec2_on_demand(*machine[:2])
            add(machine, ON_DEMAND, share, gross, gross * (1 - truth.discount[machine[1]]))
    return rows


def month(fleet: Sequence[Machine], truth: Truth) -> dict[tuple[str, str, str], list[Decimal]]:
    """The bill of 30 days. Hours in which the same servers run are calculated once."""
    rows: dict[tuple[str, str, str], list[Decimal]] = defaultdict(lambda: [ZERO, ZERO, ZERO])
    times = Counter(tuple(at in RUNS[runs] for *_, runs in fleet) for at in range(24))
    for running, count in times.items():
        now = [machine for machine, on in zip(fleet, running, strict=True) if on]
        for key, values in hour(now, truth).items():
            rows[key] = [a + b * count * 30 for a, b in zip(rows[key], values, strict=True)]
    return rows


def on_demand(fleet: Sequence[Machine], truth: Truth) -> Decimal:
    """All that can change: commitments are paid in any case."""
    rows = month(fleet, truth)
    return sum((net for (*_, how), (_, _, net) in rows.items() if how == ON_DEMAND), ZERO)


def server_account(
    seed: int,
    *,
    with_payments: bool = True,
    part_time: bool = False,
    changing: bool = False,
    billed: bool = True,
) -> tuple[AwsInventory, list[Machine], Truth]:
    """`part_time`: some run by day or by night only. `changing`: some were made in the middle of
    the billed month, or after it, or were stopped and started after it."""
    pick = random.Random(seed)  # noqa: S311
    machines = [
        ("m5.xlarge", LINUX),
        ("m5.xlarge", LINUX),
        ("m5.large", LINUX),
        ("m4.xlarge", LINUX),
        ("t2.medium", LINUX),
        ("m5.4xlarge", LINUX),
        ("m5.xlarge", WINDOWS),
        ("t3.medium", WINDOWS),
    ]
    schedules = ("always", "always", "office", "night", "half") if part_time else ("always",)

    def some(count: int) -> list[Machine]:
        return [(*pick.choice(machines), pick.choice(schedules)) for _ in range(count)]

    fleet = some(pick.randint(1, 8 if part_time else 14))
    gone = some(pick.choice((0, 0, 1, 4)))
    # Made before the month, in its middle, or so many days before the file.
    moments = ("old", "again", "again", MIDDLE, 3, 9, 12, 20) if changing else ("old",)
    ages = [pick.choice(moments) for _ in fleet]
    none = Truth({}, ("m5", ZERO), ZERO, {LINUX: ZERO, WINDOWS: ZERO}, ZERO)
    commitments: list[Commitment] = []
    before = now = none
    if billed and pick.random() < 0.5:  # list prices know no discount
        discounts = [D("0"), D("0.1"), D("0.3"), D("0.4")]
        before = now = replace(
            none,
            discount={LINUX: pick.choice(discounts), WINDOWS: pick.choice(discounts)},
            reserved_discount=pick.choice(discounts),
        )
    if pick.random() < 0.5:
        name, count = pick.choice((("m5.large", 3), ("m5.xlarge", 2), ("m5.4xlarge", 1)))
        family, units = split(name)
        now = replace(now, reserved={family: D(units * count)})
        commitments.append(
            commitment(
                "reserved_server",
                region=REGION,
                description=name,
                count=count,
                hourly_commitment=None,
            )
        )
    if pick.random() < 0.4:
        money = pick.choice((D("0.1"), D("0.35"), D("1.5")))
        now = replace(now, compute_plan=money)
        commitments.append(commitment(hourly_commitment=money))
    if pick.random() < 0.25:
        money = pick.choice((D("0.05"), D("0.3")))
        now = replace(now, family_plan=(pick.choice(("m5", "m4")), money))
        commitments.append(
            commitment(description="EC2Instance", region=REGION, hourly_commitment=money)
        )
    if pick.random() < 0.7:  # otherwise all of them were bought after the billed month
        before = now

    first = [one for one, age in zip(fleet, ages, strict=True) if age in ("old", "again")] + gone
    second = first + [one for one, age in zip(fleet, ages, strict=True) if age == MIDDLE]
    halves: dict[tuple[str, str, str], list[Decimal]] = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for order in (first, second):
        pick.shuffle(order)
        for key, values in month(order, before).items():
            halves[key] = [a + b / 2 for a, b in zip(halves[key], values, strict=True)]
    lines: dict[str, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO, ZERO])
    payments = []
    for (name, operation, how), values in sorted(halves.items()):
        share, gross, net = (value.quantize(D("1e-6")) for value in values)
        payments.append(paid(f"BoxUsage:{name}", gross, share, how, operation))
        for index, value in enumerate((share, gross, net)):
            lines[name][index] += value
    cost = bill(
        *(
            line(f"APS3-BoxUsage:{name}", gross, share, net=net)
            for name, (share, gross, net) in lines.items()
        ),
        line("TimedStorage-ByteHrs", "1", 40, S3),  # there is a bill, also when all servers are new
        payments=tuple(payments) if with_payments else (),
    )
    idle, busy = cpu(p95=20, average=4, maximum=40), cpu(p95=90)
    memory = cpu(p95=20, average=20, maximum=30)

    def usage_and_start(runs: str, age: object) -> tuple[Usage | None, datetime]:
        days = age if isinstance(age, int) else 14
        usage = pick.choice((idle, busy, None))
        usage = usage and replace(usage, hours=len(RUNS[runs]) * min(days, 14))
        if runs != "always":  # started this morning, or at some time after the month
            return usage, YEAR_END - timedelta(hours=pick.choice((3, 5, 288)))
        if age == "old":
            return usage, BEFORE
        if age == "again":
            return usage, YEAR_END - timedelta(days=pick.choice((2, 8, 15)))
        return usage, MIDDLE if age == MIDDLE else YEAR_END - timedelta(days=days)

    servers = []
    for number, ((name, operation, runs), age) in enumerate(zip(fleet, ages, strict=True), 1):
        usage, start = usage_and_start(runs, age)
        memory_use = pick.choice((None, memory))
        servers.append(
            server(
                number, name, operation=operation, launched_at=start, cpu=usage, memory=memory_use
            )
        )
    # Some files have the dates of the disks. A disk can also be newer than its server.
    dates = random.Random(-seed)  # noqa: S311
    made = [
        BEFORE
        if age in ("old", "again")
        else MIDDLE
        if age == MIDDLE
        else YEAR_END - timedelta(days=int(str(age)))
        for age in ages
    ]
    disks = tuple(
        disk(
            number,
            "gp3",
            attached_to=(one.id,),
            created_at=YEAR_END - timedelta(days=1) if dates.random() < 0.2 else at,
        )
        for number, (one, at) in enumerate(zip(servers, made, strict=True))
        if changing and seed % 2
    )
    estate = inventory(
        cost if billed else NO_BILL,
        servers=tuple(servers),
        disks=disks,
        commitments=tuple(commitments),
    )
    return estate, fleet, now


def claimed_and_real(
    estate: AwsInventory, fleet: list[Machine], truth: Truth
) -> tuple[Decimal, Decimal]:
    result = find_savings(estate, compute_costs(estate, PRICES), PRICES)
    main = [one for one in result.suggestions if one.in_total]
    changed = {one.resource.id: one.proposed for one in main if one.resource.kind == "server"}
    after = [
        (changed.get(one.id, name), operation, runs)
        for one, (name, operation, runs) in zip(estate.servers, fleet, strict=True)
    ]
    # The plan already owned and the advised one are of the same kind.
    new_plan = ZERO
    for one in main:
        if one.kind is Kind.SAVINGS_PLAN:
            new_plan = D(re.search(r"([0-9.]+) USD per hour", one.proposed)[1])
    later = replace(truth, compute_plan=truth.compute_plan + new_plan)
    real = on_demand(fleet, truth) - on_demand(after, later) - new_plan * MONTH
    if not estate.cost.lines:
        real *= LIST_MONTH
    return sum((one.saving for one in main), ZERO), real


@pytest.mark.parametrize("block", range(10))
def test_servers(block: int) -> None:
    claims = 0
    for seed in range(block * 200, block * 200 + 200):
        claimed, real = claimed_and_real(*server_account(seed))
        assert claimed <= real + D("0.01"), seed
        claims += claimed > 0
    assert claims > 40  # not true only because nothing is claimed


@pytest.mark.parametrize("block", range(5))
def test_servers_that_run_by_day_or_by_night(block: int) -> None:
    claims = 0
    for seed in range(block * 400, block * 400 + 400):
        estate, fleet, truth = server_account(seed, part_time=True)
        claimed, real = claimed_and_real(estate, fleet, truth)
        assert claimed <= real + D("0.01"), seed
        claims += claimed > 0
    assert claims > 80


@pytest.mark.parametrize("block", range(4))
@pytest.mark.parametrize("billed", [True, False])
def test_servers_made_during_or_after_the_month(block: int, billed: bool) -> None:
    claims = 0
    for seed in range(block * 400, block * 400 + 400):
        account = server_account(seed, part_time=block % 2 == 0, changing=True, billed=billed)
        claimed, real = claimed_and_real(*account)
        assert claimed <= real + D("0.01"), seed
        claims += claimed > 0
    assert claims > 40


@pytest.mark.parametrize("seed", [10413, 13339, 13469])
def test_a_commitment_that_moved_to_a_server_that_is_not_in_the_bill(seed: int) -> None:
    """Accounts from a longer search, where that server uses hours the bill shows as free."""
    account = server_account(seed, part_time=seed % 4 < 2, changing=True)
    claimed, real = claimed_and_real(*account)
    assert 0 < claimed <= real + D("0.01")


def test_servers_without_the_list_of_payments() -> None:
    claims = 0
    for seed in range(1000):
        claimed, real = claimed_and_real(*server_account(seed, with_payments=False))
        assert claimed <= real + D("0.01"), seed
        claims += claimed > 0
    assert claims > 20


@pytest.mark.parametrize("billed", [True, False])
def test_databases_and_disks(billed: bool) -> None:
    claims = 0
    for seed in range(1500):
        pick = random.Random(seed)  # noqa: S311
        engines = ("mysql", "postgres")
        discount = {
            engine: pick.choice((ZERO, ZERO, D("0.2"))) if billed else ZERO for engine in engines
        }
        dear = pick.choice((0, 0, 1))  # a deleted engine that costs far more
        kind = pick.choice(("db.m5.xlarge", "db.m4.xlarge", "db.r5.large"))

        def price(name: str, engine: str, runs: str = "always") -> Decimal:
            hourly = P.database_on_demand(name, engine, None, Deployment.SINGLE_AZ)
            return hourly * len(RUNS[runs]) * 30

        times = ("always", "always", "office", "half")
        live, gone = (
            [(pick.choice(engines), pick.choice(times)) for _ in range(count)]
            for count in (pick.randint(1, 6), pick.choice((0, 0, 2)))
        )
        # The share of the month it existed, and the days before the file.
        ages = [pick.choice(((1, 14), (1, 14), (D("0.5"), 14), (0, 14), (0, 5))) for _ in live]
        existed = [share for share, _ in ages] + [1] * len(gone)
        everything = [
            (engine, price(kind, engine, runs) * share)
            for (engine, runs), share in zip(live + gone, existed, strict=True)
        ]
        gross = sum((amount for _, amount in everything), ZERO) + dear * 1500
        net = sum((a * (1 - discount[e]) for e, a in everything), ZERO) + dear * 1500
        hours = dear * MONTH + sum(
            len(RUNS[runs]) * 30 * share
            for (_, runs), share in zip(live + gone, existed, strict=True)
        )

        def created(share: Decimal | int, days: int, dated: int = seed % 2) -> datetime | None:
            if not dated:  # a file of version 1
                return None
            if share == 1:
                return BEFORE
            return MIDDLE if share else YEAR_END - timedelta(days=days)

        sizes = [pick.randint(1, 3000) for _ in range(4)]
        disk_net = 1 - pick.choice((ZERO, D("0.15"))) if billed else D(1)
        size = sum(sizes) + pick.choice((0, 700))
        estate = inventory(
            bill(
                line(f"InstanceUsage:{kind}", gross, hours, RDS, net=net),
                line("EBS:VolumeUsage.gp2", D(size) / 10, size, OTHER, net=size * disk_net / 10),
            )
            if billed
            else NO_BILL,
            databases=tuple(
                database(
                    f"d{number}",
                    kind,
                    engine=engine,
                    created_at=created(share, days),
                    cpu=pick.choice(
                        (
                            None,
                            cpu(hours=len(RUNS[runs]) * days),
                            cpu(p95=20, average=4, maximum=40, hours=len(RUNS[runs]) * days),
                        )
                    ),
                )
                for number, ((engine, runs), (share, days)) in enumerate(
                    zip(live, ages, strict=True)
                )
            ),
            disks=tuple(
                disk(number, size=size, created_at=BEFORE if seed % 2 else None)
                for number, size in enumerate(sizes)
            ),
        )
        result = find_savings(estate, compute_costs(estate, PRICES), PRICES)
        real = claimed = ZERO
        longer = 1 if billed else LIST_MONTH  # disks have prices for a month, not for an hour
        classes = {f"d{number}": kind for number in range(len(live))}
        # Changes first: the reservations are for what is left after them.
        for one in sorted(result.suggestions, key=lambda s: s.kind is Kind.RESERVATION):
            if not one.in_total:
                continue
            claimed += one.saving
            if one.resource.kind == "database":
                engine, runs = live[int(one.resource.id[1:])]
                classes[one.resource.id] = one.proposed
                change = price(kind, engine, runs) - price(one.proposed, engine, runs)
                real += change * (1 - discount[engine]) * longer
            elif one.kind is Kind.RESERVATION:
                name, engine = one.resource.id.split(", ")[:2]
                count = int(one.proposed.split()[0])
                same = [
                    number
                    for number, now in enumerate(live)
                    if now == (engine, "always") and classes[f"d{number}"] == name
                ]
                assert count <= len(same)
                hourly = P.database_reserved(
                    name, engine, None, Deployment.SINGLE_AZ, 1, Payment.NO_UPFRONT
                ).hourly
                full = price(name, engine) * (1 - discount[engine])
                real += count * (full - hourly * MONTH) * longer
            else:
                assert one.kind is Kind.GP3
                gib = sizes[int(one.resource.id[4:], 16)]
                iops = min(max(3 * gib, 3000), 16_000) - 3000
                mibps = 3 if gib <= 170 else 125
                new = gib * D("0.08") + iops * D("0.005") + mibps * D("0.04")
                real += (D(gib) / 10 - new) * disk_net
        assert claimed <= real + D("0.01"), seed
        claims += any(s.resource.kind.startswith("database") for s in result.suggestions)
    assert claims > 300
