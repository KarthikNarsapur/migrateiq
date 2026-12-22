"""Suggestions that lower the bill of an AWS account, for EC2, EBS, RDS, Aurora and S3.

A saving is the customer's own cost times the ratio of two list prices, so their discounts stay in.
Each server, database or disk has at most one suggestion in the main total, and Savings Plans are
worked out on what remains after those, so nothing is counted twice. Thresholds, rules and known
limits: docs/aws-cost-optimisation.md. MigrateIQ only recommends.

Amounts are rounded once, when a suggestion is made: today's cost and the saving are cut to cents,
and the total is the sum of the savings shown.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from functools import partial

from migrateiq.core.aws_costs import (
    ZERO,
    AwsCosts,
    Basis,
    ComputeCost,
    Limit,
    Unmatched,
    deployments,
    disk_items,
    list_disk,
)
from migrateiq.core.aws_inventory import AwsInventory, AwsServer, RegionStatus, Usage
from migrateiq.core.pricing import Architecture
from migrateiq.core.service_prices import Payment, Plan, ServicePrices, Size
from migrateiq.core.sizing import BURSTABLE_BASELINE_PCT

# One full week, so that weekdays and a weekend have been seen. The file holds up to two weeks.
MIN_HISTORY_HOURS = 168
# After a change, the busy hours (95th percentile of the hourly peaks) use at most this much CPU.
CPU_TARGET_PCT = Decimal(70)
# Memory cannot be exceeded for a moment, as CPU can, so its highest value counts, not the 95th
# percentile.
MEMORY_TARGET_PCT = Decimal(80)
# Two weeks of data do not justify more than two sizes down.
MIN_SIZE_SHARE = Decimal("0.25")
# A change of a server or database is work and a restart. Below this it is not worth it.
MIN_SAVING_SHARE = Decimal("0.05")
# A commitment cannot be undone. The rest is room for the options below and for later changes.
COMMITMENT_SHARE = Decimal("0.8")
# Older types are never suggested, although AWS marks some, such as m4 and t2, as current.
MIN_GENERATION = 5
# S3 bills an object in Standard-IA as at least 128 KiB. Small buckets are not worth a test.
MIN_OBJECT_BYTES = 128 * 1024
MIN_BUCKET_BYTES = 100 * 2**30

_CENT = Decimal("0.01")
_DUST = Decimal("1e-6")
_COMMITMENT_STEP = Decimal("0.001")
_HUNDRED = Decimal(100)

# General purpose, compute, memory and burstable types without extra hardware. A letter other than
# the processor maker (a, g, i) means local disks, more network or similar, which a cheaper type
# may lack.
_PLAIN = re.compile(r"(c|m|r|t)([0-9]+)[agi]?", re.ASCII)
_BURSTABLE = "t"
# These have local disks although their name does not say so.
_LOCAL_DISKS = frozenset({"c1", "c3", "m1", "m2", "m3", "r3"})


class Kind(StrEnum):
    SMALLER = "smaller_size"
    NEWER = "newer_generation"
    GRAVITON = "graviton"
    GP3 = "gp2_to_gp3"
    UNATTACHED = "unattached_volume"
    STOPPED = "disks_of_a_stopped_server"
    COLD_STORAGE = "s3_infrequent_access"
    SAVINGS_PLAN = "savings_plan"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class SkipReason(StrEnum):
    NO_COST = "not_priced_or_not_in_the_bill"
    NO_PRICE = "no_list_price"  # such as SQL Server images, or a Region without a price file
    COMMITMENT = "a_commitment_may_already_pay"
    SPOT = "spot"
    TENANCY = "dedicated_hardware"
    SPECIAL_HARDWARE = "special_hardware"
    # A newer type of the same size can still be suggested.
    CPU_HISTORY = "not_enough_cpu_history"


@dataclass(frozen=True, slots=True)
class Resource:
    kind: str  # server, disk, database, bucket or account
    region: str | None = None
    id: str | None = None


@dataclass(frozen=True, slots=True)
class Suggestion:
    kind: Kind
    resource: Resource
    current: str
    proposed: str
    # USD a month of the part that changes: instance hours, disk or storage class.
    today: Decimal
    new: Decimal
    saving: Decimal
    reason: str
    confidence: Confidence
    in_total: bool


@dataclass(frozen=True, slots=True)
class Skipped:
    resource: Resource
    reason: SkipReason


@dataclass(frozen=True, slots=True)
class Optimisation:
    basis: Basis
    # The whole bill, or without one the sum of what has a list price.
    today: Decimal
    # Only suggestions with `in_total`.
    saving: Decimal
    credits: Decimal | None
    suggestions: tuple[Suggestion, ...]
    skipped: tuple[Skipped, ...]
    unmatched: tuple[Unmatched, ...]
    unread: tuple[RegionStatus, ...]
    limits: tuple[Limit, ...]
    # CLAUDE.md rule 13: false is never shown to a customer.
    customer_presentable: bool


def _cut(amount: Decimal) -> Decimal:
    """Down to cents. A division can leave 9.9999999999 for 10, which must not become 9.99."""
    return amount.quantize(_DUST).quantize(_CENT, rounding=ROUND_DOWN)


def _suggest(
    kind: Kind,
    resource: Resource,
    change: tuple[str, str],
    today: Decimal,
    saving: Decimal,
    reason: str,
    confidence: Confidence,
    *,
    in_total: bool,
) -> list[Suggestion]:
    """Empty when nothing is left after rounding."""
    today, saving = _cut(today), _cut(saving)
    if not ZERO < saving <= today:
        return []
    return [
        Suggestion(
            kind, resource, *change, today, today - saving, saving, reason, confidence, in_total
        )
    ]


def _lower(confidence: Confidence) -> Confidence:
    return Confidence.MEDIUM if confidence is Confidence.HIGH else Confidence.LOW


# ---------------------------------------------------------------------------
# Servers and databases
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Type:
    """An instance type or database class that may be suggested."""

    name: str
    hourly: Decimal
    vcpu: int
    memory: Decimal
    architecture: Architecture
    series: str
    generation: int
    baseline: Decimal  # vCPUs it can use all the time


def _plain(name: str) -> tuple[str, int] | None:
    """Series and generation. None for special hardware."""
    family = name.removeprefix("db.").partition(".")[0]
    match = _PLAIN.fullmatch(family)
    if match is None or family in _LOCAL_DISKS or ".metal" in name or name.count(".") > 2:
        return None
    return match[1], int(match[2])


def _types(
    names: Iterable[str],
    size_of: Callable[[str], Size | None],
    price_of: Callable[[str], Decimal | None],
) -> list[_Type]:
    """What may be suggested, cheapest first."""
    found = []
    for name in names:
        plain, size, hourly = _plain(name), size_of(name), price_of(name)
        if (
            plain is None
            or hourly is None
            or size is None
            or size.vcpu is None
            or size.memory_gib is None
            or size.architecture is None
            or size.current_generation is False
        ):
            continue
        series, generation = plain
        baseline = _HUNDRED
        if series == _BURSTABLE:
            # Above the baseline AWS bills CPU credits, so without a baseline the cost is unknown.
            family, _, size_name = name.removeprefix("db.").partition(".")
            known = BURSTABLE_BASELINE_PCT.get(family, {}).get(size_name)
            if known is None:
                continue
            baseline = known
        elif generation < MIN_GENERATION:
            continue
        found.append(
            _Type(
                name,
                hourly,
                size.vcpu,
                size.memory_gib,
                size.architecture,
                series,
                generation,
                size.vcpu * baseline / _HUNDRED,
            )
        )
    return sorted(found, key=lambda one: (one.hourly, -one.generation, one.name))


@dataclass(frozen=True, slots=True)
class _Machine:
    """What servers and databases have in common."""

    resource: Resource
    name: str
    vcpu: int
    memory: Decimal
    architecture: Architecture
    hourly: Decimal
    cost: ComputeCost
    cpu: Usage | None
    memory_use: Usage | None
    types: list[_Type]
    # Whether an existing Savings Plan would cover this type as well as it covers today's.
    plan_follows: Callable[[str], bool]
    note: str = ""


@dataclass(frozen=True, slots=True)
class _Remaining:
    """What is still paid on demand after the suggestion in the main total."""

    name: str
    on_demand: Decimal
    share: Decimal


def _enough(usage: Usage | None) -> bool:
    return usage is not None and usage.hours >= MIN_HISTORY_HOURS


def _number(value: float) -> Decimal:
    return Decimal(str(value))


def _needs(machine: _Machine) -> tuple[Decimal, Decimal]:
    """vCPUs and memory a new type must have."""
    vcpu, memory = Decimal(machine.vcpu), machine.memory
    plain = _plain(machine.name)
    # The CPU of a burstable server may have been held down, so its use says too little.
    if machine.cpu and _enough(machine.cpu) and plain and plain[0] != _BURSTABLE:
        busy = vcpu * _number(machine.cpu.p95) / CPU_TARGET_PCT
        vcpu = min(vcpu, max(busy, vcpu * MIN_SIZE_SHARE))
    if machine.memory_use and _enough(machine.memory_use):
        used = memory * _number(machine.memory_use.maximum) / MEMORY_TARGET_PCT
        memory = min(memory, max(used, memory * MIN_SIZE_SHARE))
    return vcpu, memory


def _cheapest(
    machine: _Machine, vcpu: Decimal, memory: Decimal, architecture: Architecture
) -> _Type | None:
    plain = _plain(machine.name)
    if plain is None:
        return None
    series, generation = plain
    for one in machine.types:
        if one.hourly >= machine.hourly:
            return None
        if one.architecture is not architecture or one.vcpu < vcpu or one.memory < memory:
            continue
        burstable = one.series == _BURSTABLE
        if burstable:
            if series != _BURSTABLE or not machine.cpu or not _enough(machine.cpu):
                continue
            if machine.vcpu * _number(machine.cpu.average) / _HUNDRED > one.baseline:
                continue
        # t3 and m5 are of about the same age, so generations compare only inside each group.
        if burstable == (series == _BURSTABLE) and one.generation < generation:
            continue
        return one
    return None


def _change(machine: _Machine, new: _Type) -> tuple[Decimal, _Remaining]:
    """The saving, and what is still paid on demand.

    A commitment goes on being paid. Hours it covered have to be bought on demand after the change,
    unless it follows the server to its new type.
    """
    cost = machine.cost
    share = 1 - (cost.plan_share if machine.plan_follows(new.name) else ZERO)
    all_hours = cost.on_demand / cost.on_demand_share  # at the customer's own on-demand price
    remaining = all_hours * share * new.hourly / machine.hourly
    return cost.on_demand - remaining, _Remaining(new.name, remaining, share)


def _why(machine: _Machine, new: _Type) -> str:
    parts = []
    if new.vcpu < machine.vcpu and machine.cpu:
        parts.append(
            f"Busy hours use {machine.cpu.p95:.0f} % of {machine.vcpu} vCPUs. "
            f"The new type has {new.vcpu}, which leaves room to spare."
        )
    if new.memory < machine.memory and machine.memory_use:
        parts.append(f"Memory use never went above {machine.memory_use.maximum:.0f} %.")
    elif new.vcpu < machine.vcpu:
        parts.append("Memory was not measured, or is needed, so it is not reduced.")
    if not parts:
        parts.append("A newer or cheaper type with at least the same vCPUs and memory.")
    if new.architecture is not machine.architecture:
        parts.append("It has a Graviton (ARM) processor, so the software must be tested on it.")
    return " ".join([*parts, machine.note]).strip()


def _improve(machine: _Machine, basis: Basis) -> tuple[list[Suggestion], _Remaining]:
    """At most one suggestion for the main total, and one Graviton option beside it."""
    cost = machine.cost
    remaining = _Remaining(machine.name, cost.on_demand, cost.on_demand_share)
    vcpu, memory = _needs(machine)
    found: list[Suggestion] = []
    best = ZERO
    for architecture in dict.fromkeys((machine.architecture, Architecture.ARM64)):
        main = architecture is machine.architecture
        new = _cheapest(machine, vcpu, memory, architecture)
        if new is None:
            continue
        saving, after = _change(machine, new)
        if saving <= best or saving < cost.total * MIN_SAVING_SHARE:
            continue
        smaller = new.vcpu < machine.vcpu or new.memory < machine.memory
        peak = machine.vcpu * _number(machine.cpu.maximum) / new.vcpu if machine.cpu else ZERO
        unsure = basis is Basis.LIST or not cost.steady or (smaller and peak > _HUNDRED)
        confidence = Confidence.LOW if unsure or not main else Confidence.MEDIUM
        kind = Kind.GRAVITON if not main else Kind.SMALLER if smaller else Kind.NEWER
        made = _suggest(
            kind,
            machine.resource,
            (machine.name, new.name),
            cost.total,
            saving,
            _why(machine, new),
            confidence,
            in_total=main,
        )
        found += made
        if main and made:
            best, remaining = saving, after
    return found, remaining


def _skip_server(server: AwsServer, cost: ComputeCost | None) -> SkipReason | None:
    if server.lifecycle != "on-demand":
        return SkipReason.SPOT
    if server.tenancy != "default":
        return SkipReason.TENANCY
    return _skip_compute(cost)


def _skip_compute(cost: ComputeCost | None) -> SkipReason | None:
    if cost is None:
        return SkipReason.NO_COST
    return None if cost.on_demand > 0 and cost.on_demand_share > 0 else SkipReason.COMMITMENT


class _Finder:
    def __init__(
        self, inventory: AwsInventory, costs: AwsCosts, prices: Mapping[str, ServicePrices]
    ) -> None:
        self.inventory = inventory
        self.costs = costs
        self.prices = prices
        self.found: list[Suggestion] = []
        self.skipped: list[Skipped] = []
        self.remaining: list[tuple[AwsServer, _Remaining]] = []  # servers that run all the time
        self._types: dict[tuple[object, ...], list[_Type]] = {}

    def skip(self, resource: Resource, reason: SkipReason) -> None:
        self.skipped.append(Skipped(resource, reason))

    def level(self, confidence: Confidence) -> Confidence:
        return _lower(confidence) if self.costs.basis is Basis.LIST else confidence

    def machine(self, machine: _Machine) -> _Remaining:
        if not _enough(machine.cpu):
            self.skip(machine.resource, SkipReason.CPU_HISTORY)
        if _plain(machine.name) is None:
            self.skip(machine.resource, SkipReason.SPECIAL_HARDWARE)
        found, remaining = _improve(machine, self.costs.basis)
        self.found += found
        return remaining

    def servers(self) -> None:
        for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True):
            if server.state not in ("pending", "running"):
                continue
            resource = Resource("server", server.region, server.id)
            reason = _skip_server(server, cost)
            if reason or cost is None:
                self.skip(resource, reason or SkipReason.NO_COST)
                continue
            prices = self.prices.get(server.region)
            size = prices.ec2_size(server.type) if prices else None
            hourly = prices.ec2_on_demand(server.type, server.operation) if prices else None
            if not prices or not size or not hourly:
                self.skip(resource, SkipReason.NO_PRICE)
                continue
            remaining = _Remaining(server.type, cost.on_demand, cost.on_demand_share)
            if size.vcpu and size.memory_gib and size.architecture:
                remaining = self.machine(
                    _Machine(
                        resource,
                        server.type,
                        size.vcpu,
                        size.memory_gib,
                        size.architecture,
                        hourly,
                        cost,
                        server.cpu,
                        server.memory,
                        self.server_types(server, prices),
                        self.plan_follows(server, prices),
                    )
                )
            else:
                self.skip(resource, SkipReason.NO_PRICE)
            if cost.steady:
                self.remaining.append((server, remaining))

    def server_types(self, server: AwsServer, prices: ServicePrices) -> list[_Type]:
        key = ("server", server.region, server.operation)
        if key not in self._types:
            self._types[key] = _types(
                prices.ec2_types(),
                prices.ec2_size,
                lambda name: prices.ec2_on_demand(name, server.operation),
            )
        return self._types[key]

    def plan_follows(self, server: AwsServer, prices: ServicePrices) -> Callable[[str], bool]:
        def rate(name: str) -> Decimal | None:
            return prices.ec2_savings_plan(
                name, server.operation, Plan.COMPUTE, 1, Payment.NO_UPFRONT
            )

        def follows(name: str) -> bool:
            old, new = rate(server.type), rate(name)
            return self.costs.flexible_plans and bool(old and new and new <= old)

        return follows

    def databases(self) -> None:
        billed_as = deployments(self.inventory)
        for one, cost, deployment in zip(
            self.inventory.databases, self.costs.databases, billed_as, strict=True
        ):
            if one.class_name is None or deployment is None or one.status == "stopped":
                continue
            resource = Resource("database", one.region, one.id)
            reason = _skip_compute(cost.compute)
            if reason or cost.compute is None:
                self.skip(resource, reason or SkipReason.NO_COST)
                continue
            prices = self.prices.get(one.region)
            size = prices.database_size(one.class_name) if prices else None
            if not prices or not size or not (size.vcpu and size.memory_gib and size.architecture):
                self.skip(resource, SkipReason.NO_PRICE)
                continue
            key = ("database", one.region, one.engine, one.licence, deployment)
            price = partial(
                prices.database_on_demand,
                engine=one.engine,
                licence=one.licence,
                deployment=deployment,
            )
            hourly = price(one.class_name)
            if hourly is None:
                self.skip(resource, SkipReason.NO_PRICE)
                continue
            if key not in self._types:
                self._types[key] = _types(prices.database_classes(), prices.database_size, price)
            self.machine(
                _Machine(
                    resource,
                    one.class_name,
                    size.vcpu,
                    size.memory_gib,
                    size.architecture,
                    hourly,
                    cost.compute,
                    one.cpu,
                    None,
                    self._types[key],
                    lambda _: False,
                    "Check first that the engine version supports the new class.",
                )
            )

    # -- Disks and buckets --------------------------------------------------

    def disks(self) -> None:
        states = {(s.region, s.id): s.state for s in self.inventory.servers}
        of_stopped: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for disk, cost in zip(self.inventory.disks, self.costs.disks, strict=True):
            if disk.state not in ("creating", "available", "in-use"):
                continue
            resource = Resource("disk", disk.region, disk.id)
            if cost is None:
                self.skip(resource, SkipReason.NO_COST)
                continue
            if disk.state == "available" and not disk.attached_to:
                self.found += _suggest(
                    Kind.UNATTACHED,
                    resource,
                    (disk.type, "deleted"),
                    cost,
                    cost,
                    "Attached to no server. Delete it if nobody needs the data. A snapshot kept "
                    "first has its own cost, which is not taken off here.",
                    self.level(Confidence.MEDIUM),
                    in_total=True,
                )
                continue
            if disk.type == "gp2":
                self.gp3(resource, disk.size_gib, disk.iops, cost)
            attached = [(disk.region, server) for server in disk.attached_to]
            if attached and all(states.get(server) == "stopped" for server in attached):
                of_stopped[min(attached)] += cost  # once, also when several servers share it
        for (region, server), cost in of_stopped.items():
            self.found += _suggest(
                Kind.STOPPED,
                Resource("server", region, server),
                ("stopped, disks kept", "disks deleted"),
                cost,
                cost,
                "The server is stopped but its disks still cost. Delete both if they are no longer "
                "needed. A snapshot kept first has its own cost, which is not taken off here.",
                Confidence.LOW,
                in_total=False,
            )

    def gp3(self, resource: Resource, size: int, reported: int | None, cost: Decimal) -> None:
        """gp3 with what the gp2 volume can reach: its IOPS or 3,000 burst, and throughput."""
        prices = self.prices.get(resource.region or "")
        if prices is None:
            self.skip(resource, SkipReason.NO_PRICE)
            return
        iops = max(3_000, reported or 0, min(3 * size, 16_000))
        mibps = 128 if size <= 170 else 250
        old = list_disk(prices, disk_items("gp2", size, None, None))
        new = list_disk(prices, disk_items("gp3", size, iops, mibps))
        if not old or new is None:
            self.skip(resource, SkipReason.NO_PRICE)
            return
        self.found += _suggest(
            Kind.GP3,
            resource,
            ("gp2", f"gp3, {iops} IOPS, {mibps} MiB/s"),
            cost,
            cost * (1 - new / old),
            "gp3 gives the same IOPS and throughput for less, and changes while the disk is used.",
            self.level(Confidence.HIGH),
            in_total=True,
        )

    def buckets(self) -> None:
        for bucket, parts in zip(self.inventory.buckets, self.costs.buckets, strict=True):
            resource = Resource("bucket", bucket.region, bucket.name)
            if any(cost is None for cost in parts):
                self.skip(resource, SkipReason.NO_COST)
            prices = self.prices.get(bucket.region or "")
            standard = prices.bucket_storage("StandardStorage") if prices else None
            cold = prices.bucket_storage("StandardIAStorage") if prices else None
            total = sum(stored.size_bytes for stored in bucket.storage)
            small = not bucket.objects or total < bucket.objects * MIN_OBJECT_BYTES
            if standard is None or cold is None or small:
                continue
            # The price of the last tier is the lowest, so the saving is never too high.
            ratio = cold.steps[0][1] / standard.steps[-1][1]
            for stored, cost in zip(bucket.storage, parts, strict=True):
                if (
                    cost is None
                    or stored.class_name != "StandardStorage"
                    or stored.size_bytes < MIN_BUCKET_BYTES
                ):
                    continue
                self.found += _suggest(
                    Kind.COLD_STORAGE,
                    resource,
                    ("S3 Standard", "S3 Standard-IA"),
                    cost,
                    cost * (1 - ratio),
                    "Only for data read less than about once a month, which is not known here. "
                    "Reading it and moving it there cost extra and are not included.",
                    Confidence.LOW,
                    in_total=False,
                )

    # -- Savings Plans ------------------------------------------------------

    def savings_plan(self, years: int) -> None:
        """One plan for all servers that run all the time, on what the suggestions leave over."""
        on_demand = rate = ZERO
        for server, left in self.remaining:
            planned = self.prices[server.region].ec2_savings_plan(
                left.name, server.operation, Plan.COMPUTE, years, Payment.NO_UPFRONT
            )
            # At list price for the plan, so a discount of the customer can only add to the saving.
            hourly = (planned or ZERO) * left.share
            if planned and hourly * self.costs.month_hours < left.on_demand:
                on_demand += left.on_demand
                rate += hourly
        commitment = (rate * COMMITMENT_SHARE).quantize(_COMMITMENT_STEP, rounding=ROUND_DOWN)
        if not commitment:
            return
        today = on_demand * commitment / rate
        main = years == 1
        text = (
            f"Covers {COMMITMENT_SHARE:.0%} of the servers that run all the time, after the "
            "other changes and existing commitments. It is paid every hour of the term, also when "
            "nothing uses it. An estimate from monthly totals."
        )
        self.found += _suggest(
            Kind.SAVINGS_PLAN,
            Resource("account"),
            (
                "on demand",
                f"Compute Savings Plan, {years} year{'' if main else 's'}, no upfront, "
                f"{commitment} USD per hour",
            ),
            today,
            today - commitment * self.costs.month_hours,
            text if main else f"Instead of the 1-year plan. {text}",
            self.level(Confidence.MEDIUM) if main else Confidence.LOW,
            in_total=main,
        )


def find_savings(
    inventory: AwsInventory, costs: AwsCosts, prices: Mapping[str, ServicePrices]
) -> Optimisation:
    """All suggestions, those of the main total first. `costs` is `compute_costs` of the same two
    arguments."""
    finder = _Finder(inventory, costs, prices)
    finder.servers()
    finder.databases()
    finder.disks()
    finder.buckets()
    finder.savings_plan(1)
    finder.savings_plan(3)

    today = _cut(costs.matched if costs.bill is None else costs.bill)
    saving = sum((one.saving for one in finder.found if one.in_total), ZERO)
    return Optimisation(
        basis=costs.basis,
        today=today,
        # Lines below zero can make the bill smaller than its parts.
        saving=min(saving, max(today, ZERO)),
        credits=None if costs.credits is None else _cut(costs.credits),
        suggestions=tuple(
            sorted(
                finder.found,
                key=lambda one: (
                    not one.in_total,
                    -one.saving,
                    one.kind,
                    one.resource.region or "",
                    one.resource.id or "",
                ),
            )
        ),
        skipped=tuple(finder.skipped),
        unmatched=costs.unmatched,
        unread=tuple(region for region in inventory.regions if region.unread),
        limits=costs.limits,
        customer_presentable=bool(prices) and all(p.presentable for p in prices.values()),
    )
