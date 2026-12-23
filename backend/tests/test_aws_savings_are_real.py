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
from decimal import Decimal

import pytest

from aws_cost_helpers import (
    AFTER,
    BEFORE,
    MONTH,
    ON_DEMAND,
    OTHER,
    PLANS,
    PRICES,
    RDS,
    REGION,
    RESERVED,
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
    seed: int, *, with_payments: bool = True, part_time: bool = False
) -> tuple[AwsInventory, list[Machine], Truth]:
    pick = random.Random(seed)  # noqa: S311
    machines = [
        ("m5.xlarge", LINUX),
        ("m5.xlarge", LINUX),
        ("m5.large", LINUX),
        ("m4.xlarge", LINUX),
        ("t2.medium", LINUX),
        ("m5.xlarge", WINDOWS),
    ]
    schedules = ("always", "always", "office", "night", "half") if part_time else ("always",)

    def some(count: int) -> list[Machine]:
        return [(*pick.choice(machines), pick.choice(schedules)) for _ in range(count)]

    fleet = some(pick.randint(1, 8 if part_time else 14))
    gone = some(pick.choice((0, 0, 1, 4)))
    none = Truth({}, ("m5", ZERO), ZERO, {LINUX: ZERO, WINDOWS: ZERO}, ZERO)
    commitments: list[Commitment] = []
    before = now = none
    if pick.random() < 0.5:
        discounts = [D("0"), D("0.1"), D("0.3")]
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

    order = fleet + gone
    pick.shuffle(order)
    lines: dict[str, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO, ZERO])
    payments = []
    for (name, operation, how), values in sorted(month(order, before).items()):
        share, gross, net = (value.quantize(D("1e-6")) for value in values)
        payments.append(paid(f"BoxUsage:{name}", gross, share, how, operation))
        for index, value in enumerate((share, gross, net)):
            lines[name][index] += value
    cost = bill(
        *(
            line(f"APS3-BoxUsage:{name}", gross, share, net=net)
            for name, (share, gross, net) in lines.items()
        ),
        payments=tuple(payments) if with_payments else (),
    )
    idle, busy = cpu(p95=20, average=4, maximum=40), cpu(p95=90)
    memory = cpu(p95=20, average=20, maximum=30)

    def seen(runs: str) -> Usage | None:
        usage = pick.choice((idle, busy, None))
        return usage and replace(usage, hours=len(RUNS[runs]) * 14)

    servers = tuple(
        server(
            number,
            name,
            operation=operation,
            launched_at=BEFORE if runs == "always" else AFTER,
            cpu=seen(runs),
            memory=pick.choice((None, memory)),
        )
        for number, (name, operation, runs) in enumerate(fleet, 1)
    )
    return inventory(cost, servers=servers, commitments=tuple(commitments)), fleet, now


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


def test_servers_without_the_list_of_payments() -> None:
    claims = 0
    for seed in range(1000):
        claimed, real = claimed_and_real(*server_account(seed, with_payments=False))
        assert claimed <= real + D("0.01"), seed
        claims += claimed > 0
    assert claims > 20


def test_databases_and_disks() -> None:
    claims = 0
    for seed in range(1500):
        pick = random.Random(seed)  # noqa: S311
        engines = ("mysql", "postgres")
        discount = {engine: pick.choice((ZERO, ZERO, D("0.2"))) for engine in engines}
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
        everything = [(engine, price(kind, engine, runs)) for engine, runs in live + gone]
        gross = sum((amount for _, amount in everything), ZERO) + dear * 1500
        net = sum((a * (1 - discount[e]) for e, a in everything), ZERO) + dear * 1500
        hours = sum(len(RUNS[runs]) * 30 for _, runs in live + gone) + dear * MONTH
        sizes = [pick.randint(1, 3000) for _ in range(4)]
        disk_net = 1 - pick.choice((ZERO, D("0.15")))
        size = sum(sizes) + pick.choice((0, 700))
        estate = inventory(
            bill(
                line(f"InstanceUsage:{kind}", gross, hours, RDS, net=net),
                line("EBS:VolumeUsage.gp2", D(size) / 10, size, OTHER, net=size * disk_net / 10),
            ),
            databases=tuple(
                database(
                    f"d{number}",
                    kind,
                    engine=engine,
                    cpu=pick.choice(
                        (
                            None,
                            cpu(hours=len(RUNS[runs]) * 14),
                            cpu(p95=20, average=4, maximum=40, hours=len(RUNS[runs]) * 14),
                        )
                    ),
                )
                for number, (engine, runs) in enumerate(live)
            ),
            disks=tuple(disk(number, size=size) for number, size in enumerate(sizes)),
        )
        result = find_savings(estate, compute_costs(estate, PRICES), PRICES)
        real = claimed = ZERO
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
                real += change * (1 - discount[engine])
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
                real += count * (price(name, engine) * (1 - discount[engine]) - hourly * MONTH)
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
