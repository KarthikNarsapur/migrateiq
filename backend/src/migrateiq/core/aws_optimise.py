"""Suggestions that lower the bill of an AWS account, for EC2, EBS, RDS, Aurora and S3.

A saving is the customer's own cost times the ratio of two list prices, so their discounts stay in.
Each server, database or disk has at most one suggestion in the main total, and commitments are
worked out on what remains after those, so nothing is counted twice. Thresholds, rules and known
limits: docs/aws-cost-optimisation.md. MigrateIQ only recommends.

Amounts are rounded once, when a suggestion is made: today's cost and the saving are cut to cents,
and the total is the sum of the savings shown.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from functools import partial

from migrateiq.core.aws_costs import (
    MIN_HISTORY_HOURS,
    NEARLY,
    RUNNING,
    ZERO,
    AwsCosts,
    Basis,
    ComputeCost,
    Limit,
    Unmatched,
    deployments,
    disk_items,
    is_newer_than_bill,
    list_disk,
    running_share,
)
from migrateiq.core.aws_inventory import AwsInventory, AwsServer, RegionStatus, Usage
from migrateiq.core.pricing import Architecture
from migrateiq.core.service_prices import Deployment, Payment, Plan, ServicePrices, Size
from migrateiq.core.sizing import BURSTABLE_BASELINE_PCT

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
# Here a vCPU is a full core. In other x86 types it is one of two threads of a core.
_FULL_CORE = re.compile(r"[cmr](?:[7-9]|[1-9][0-9])a", re.ASCII)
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
    RESERVATION = "reserved_database"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class SkipReason(StrEnum):
    NO_COST = "not_priced_or_not_in_the_bill"
    NO_PRICE = "no_list_price"  # such as SQL Server images, or a Region without a price file
    COMMITMENT = "a_commitment_may_already_pay"
    SPOT = "spot"
    OTHER_LIFECYCLE = "scheduled_or_capacity_block"
    TENANCY = "dedicated_hardware"
    SPECIAL_HARDWARE = "special_hardware"
    # A newer type of the same size can still be suggested.
    CPU_HISTORY = "not_enough_cpu_history"
    # Changes are still suggested, but not in the total.
    HOURS_UNCLEAR = "hours_it_ran_last_month_not_known"
    # Why a database, or a class of databases, gets no Reserved Instance.
    NOT_ALWAYS_ON = "not_shown_to_run_all_the_time_so_no_reservation"
    NO_RESERVATION = "no_reservation_is_sold"
    RESERVATION_NOT_CHEAPER = "a_reservation_would_not_be_cheaper"


class SuggestionNote(StrEnum):
    """What a reader has to know about one suggestion. `Suggestion.reason` has the sentence."""

    PEAK = "too_small_for_the_highest_peak"
    MEMORY_KEPT = "memory_not_reduced"
    HALF_CORES = "half_core_vcpus"
    NEEDS_DISCOUNT = "needs_todays_discount"
    HOURS_UNCLEAR = "hours_not_known"
    HOURS_SHARED = "hours_shared"
    UNUSED_PLAN = "existing_plan_may_already_pay"
    THREE_YEARS = "instead_of_1_year"
    UNBILLED_SERVERS = "a_new_server_may_use_the_plan"


_SENTENCES = {
    SuggestionNote.PEAK: "But the highest peak needs more than the new type has. Work such as a "
    "nightly job would take longer, so this is an option and not in the total.",
    SuggestionNote.MEMORY_KEPT: "Memory was not measured, or is needed, so it is not reduced.",
    SuggestionNote.HALF_CORES: "Its vCPUs are half a core each, not a full one. The measured use "
    "still fits.",
    SuggestionNote.NEEDS_DISCOUNT: "The list price of the new type is not below what is paid "
    "today. This saves only if today's discount also applies to the new type, so it is not in the "
    "total.",
    SuggestionNote.HOURS_UNCLEAR: "The file does not show how long this one ran in a month. Its "
    "cost here can be too high, so this is not in the total.",
    SuggestionNote.HOURS_SHARED: "The bill has the hours of all servers of this type together, and "
    "some ran only part of the month. They do not all get the same change, so this is not in the "
    "total.",
    SuggestionNote.UNUSED_PLAN: "An existing Savings Plan is not used up and may already pay for "
    "this server, so this is not in the total.",
    SuggestionNote.THREE_YEARS: "Instead of the 1-year offer, not beside it.",
    SuggestionNote.UNBILLED_SERVERS: "A server that is not in the bill yet may use the plan first, "
    "and what it costs today is not known, so this is not in the total.",
}


class NoPlan(StrEnum):
    """Why no Savings Plan is in the main total."""

    COMMITMENTS_UNREAD = "commitments_not_read"
    PLAN_NOT_USED_UP = "an_existing_plan_is_not_used_up"
    NO_SERVERS = "no_server_with_on_demand_cost"
    NONE_ALL_MONTH = "no_server_ran_all_month"
    # Some hours of the servers that run all the time are covered, and other servers run part of the
    # time. The bill does not say in which hours the rest is on demand.
    HOURS_UNKNOWN = "existing_commitments_cover_unknown_hours"
    # The plan is shown as an option. A server without a cost may use it first and save less.
    UNBILLED_SERVERS = "a_server_that_is_not_in_the_bill_may_use_the_plan"
    NO_SAVING = "a_plan_would_not_be_cheaper"


@dataclass(frozen=True, slots=True)
class Resource:
    # server, disk, database, bucket, account, or database_class for a reservation
    kind: str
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
    notes: tuple[SuggestionNote, ...] = ()  # in the order of the enum
    upfront: Decimal | None = None  # USD due at the start, for all reservations together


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
    no_plan: NoPlan | None  # None when a plan is in the main total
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
    notes: Iterable[SuggestionNote] = (),
    upfront: Decimal | None = None,
) -> list[Suggestion]:
    """Empty when nothing is left after rounding."""
    today, saving = _cut(today), _cut(saving)
    if not ZERO < saving <= today:
        return []
    one = Suggestion(
        kind,
        resource,
        *change,
        today,
        today - saving,
        saving,
        reason,
        confidence,
        in_total,
        upfront=upfront,
    )
    return [_noted(one, *notes)]


def _noted(one: Suggestion, *notes: SuggestionNote) -> Suggestion:
    """With the sentences of the notes behind its reason."""
    return replace(
        one,
        reason=" ".join([one.reason, *(_SENTENCES[note] for note in notes)]),
        notes=tuple(note for note in SuggestionNote if note in {*one.notes, *notes}),
    )


def _option(one: Suggestion, why: SuggestionNote) -> Suggestion:
    return replace(_noted(one, why), confidence=Confidence.LOW, in_total=False)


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


def _full_core(name: str) -> bool:
    return bool(_FULL_CORE.fullmatch(name.removeprefix("db.").partition(".")[0]))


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


def _needs(machine: _Machine) -> tuple[Decimal, Decimal, Decimal]:
    """vCPUs a new type must have for the busy hours and for the highest peak, and its memory."""
    vcpu, memory = Decimal(machine.vcpu), machine.memory
    busy = peak = vcpu
    plain = _plain(machine.name)
    # The CPU of a burstable server may have been held down, so its use says too little.
    if machine.cpu and _enough(machine.cpu) and plain and plain[0] != _BURSTABLE:
        used = vcpu * _number(machine.cpu.p95) / CPU_TARGET_PCT
        busy = min(vcpu, max(used, vcpu * MIN_SIZE_SHARE))
        peak = max(busy, vcpu * _number(machine.cpu.maximum) / _HUNDRED)
    if machine.memory_use and _enough(machine.memory_use):
        used = memory * _number(machine.memory_use.maximum) / MEMORY_TARGET_PCT
        memory = min(memory, max(used, memory * MIN_SIZE_SHARE))
    return busy, peak, memory


def _smaller(machine: _Machine, new: _Type) -> bool:
    return new.vcpu < machine.vcpu or new.memory < machine.memory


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
        if one.architecture is not architecture or one.memory < memory:
            continue
        # Two threads of one core count as one full core.
        threads = one.architecture is Architecture.X86_64 and not _full_core(one.name)
        if one.vcpu < vcpu * (2 if threads and _full_core(machine.name) else 1):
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
        # A type of the same size and processor has to be newer, not only cheaper.
        if (
            architecture is machine.architecture
            and not _smaller(machine, one)
            and one.generation <= generation
        ):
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
            f"The new type has {new.vcpu}."
        )
    if new.memory < machine.memory and machine.memory_use:
        parts.append(f"Memory use never went above {machine.memory_use.maximum:.0f} %.")
    if not _smaller(machine, new):
        parts.append("A newer type with at least the same vCPUs and memory for less.")
    if new.architecture is not machine.architecture:
        parts.append("It has a Graviton (ARM) processor, so the software must be tested on it.")
    parts.append("Its disk and network limits can be lower: check them first.")
    return " ".join([*parts, machine.note]).strip()


def _type_notes(
    machine: _Machine, new: _Type, *, peak_fits: bool, sure_price: bool
) -> list[SuggestionNote]:
    memory_kept = new.vcpu < machine.vcpu and new.memory >= machine.memory
    half_cores = (
        _full_core(machine.name)
        and not _full_core(new.name)
        and new.architecture is machine.architecture
    )
    found = {
        SuggestionNote.PEAK: not peak_fits,
        SuggestionNote.MEMORY_KEPT: memory_kept,
        SuggestionNote.HALF_CORES: half_cores,
        SuggestionNote.NEEDS_DISCOUNT: not sure_price,
    }
    return [note for note, applies in found.items() if applies]


def _improve(machine: _Machine, basis: Basis) -> tuple[list[Suggestion], _Remaining]:
    """At most one suggestion for the main total. Beside it, as options: a size that is too small
    for the highest peak, and Graviton."""
    cost = machine.cost
    remaining = _Remaining(machine.name, cost.on_demand, cost.on_demand_share)
    busy, peak, memory = _needs(machine)
    found: list[Suggestion] = []
    best = ZERO
    own = machine.architecture
    tries = [(own, peak), (own, busy)]
    if own is not Architecture.ARM64:
        tries.append((Architecture.ARM64, peak))
    for number, (architecture, vcpu) in enumerate(tries):
        main = number == 0
        new = _cheapest(machine, vcpu, memory, architecture)
        if new is None:
            continue
        saving, after = _change(machine, new)
        if saving <= best or saving < cost.total * MIN_SAVING_SHARE:
            continue
        kind = Kind.SMALLER if _smaller(machine, new) else Kind.NEWER
        paid = cost.on_demand / (cost.on_demand_share * cost.hours)
        sure_price = new.hourly < paid
        in_total = main and sure_price
        unsure = basis is Basis.LIST or not cost.steady or not in_total
        made = _suggest(
            kind if architecture is own else Kind.GRAVITON,
            machine.resource,
            (machine.name, new.name),
            cost.total,
            saving,
            _why(machine, new),
            Confidence.LOW if unsure else Confidence.MEDIUM,
            in_total=in_total,
            notes=_type_notes(machine, new, peak_fits=number != 1, sure_price=sure_price),
        )
        found += made
        if main and made:
            best = saving
            remaining = after if in_total else remaining
    return found, remaining


def _skip_server(server: AwsServer, cost: ComputeCost | None) -> SkipReason | None:
    if server.lifecycle != "on-demand":
        return SkipReason.SPOT if server.lifecycle == "spot" else SkipReason.OTHER_LIFECYCLE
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
        self.remaining: list[tuple[AwsServer, ComputeCost, _Remaining]] = []
        self._types: dict[tuple[object, ...], list[_Type]] = {}
        # Databases that run all the time, by what a reservation is for: the on-demand cost of a
        # full month, and the part of the month that is in the bill.
        self.reservable: dict[
            tuple[str, str, str, str | None, Deployment], list[tuple[Decimal, Decimal]]
        ] = defaultdict(list)

    def skip(self, resource: Resource, reason: SkipReason) -> None:
        self.skipped.append(Skipped(resource, reason))

    def level(self, confidence: Confidence) -> Confidence:
        return _lower(confidence) if self.costs.basis is Basis.LIST else confidence

    def name_gaps(self, machine: _Machine) -> None:
        if not _enough(machine.cpu):
            self.skip(machine.resource, SkipReason.CPU_HISTORY)
        if _plain(machine.name) is None:
            self.skip(machine.resource, SkipReason.SPECIAL_HARDWARE)

    def unclear(
        self,
        resource: Resource,
        name: str,
        cost: ComputeCost,
        found: list[Suggestion],
        remaining: _Remaining,
    ) -> tuple[list[Suggestion], _Remaining]:
        """Changes of a machine that may not have run the hours it was given are options."""
        if not cost.hours_unclear:
            return found, remaining
        self.skip(resource, SkipReason.HOURS_UNCLEAR)
        options = [
            _option(one, SuggestionNote.HOURS_UNCLEAR) if one.in_total else one for one in found
        ]
        return options, _Remaining(name, cost.on_demand, cost.on_demand_share)

    def servers(self) -> None:
        changes: list[tuple[AwsServer, ComputeCost, list[Suggestion], _Remaining]] = []
        for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True):
            if server.state not in RUNNING:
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
            found: list[Suggestion] = []
            remaining = _Remaining(server.type, cost.on_demand, cost.on_demand_share)
            if size.vcpu and size.memory_gib and size.architecture:
                machine = _Machine(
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
                self.name_gaps(machine)
                found, remaining = _improve(machine, self.costs.basis)
            else:
                self.skip(resource, SkipReason.NO_PRICE)
            if self.costs.unused_plans:
                found = [_option(one, SuggestionNote.UNUSED_PLAN) for one in found]
            found, remaining = self.unclear(resource, server.type, cost, found, remaining)
            changes.append((server, cost, found, remaining))

        # The hours of all of them together are known, so the sum is right only for one change.
        new_types: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for server, cost, _, remaining in changes:
            if cost.hours_shared:
                new_types[server.region, server.type, server.operation].add(remaining.name)
        for server, cost, found, remaining in changes:
            types = new_types[server.region, server.type, server.operation]
            if cost.hours_shared and len(types) > 1:
                found = [
                    _option(one, SuggestionNote.HOURS_SHARED) if one.in_total else one
                    for one in found
                ]
                remaining = _Remaining(server.type, cost.on_demand, cost.on_demand_share)
            self.found += found
            self.remaining.append((server, cost, remaining))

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
            machine = _Machine(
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
            self.name_gaps(machine)
            found, remaining = self.unclear(
                resource, one.class_name, cost.compute, *_improve(machine, self.costs.basis)
            )
            self.found += found
            if cost.compute.steady:
                billed = cost.compute.hours / self.costs.month_hours
                self.reservable[
                    one.region, remaining.name, one.engine, one.licence, deployment
                ].append((remaining.on_demand / billed, billed))
            elif not cost.compute.hours_unclear:
                self.skip(resource, SkipReason.NOT_ALWAYS_ON)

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
            unknown = any(cost is None for cost in parts)
            if unknown:
                self.skip(resource, SkipReason.NO_COST)
            prices = self.prices.get(bucket.region or "")
            standard = prices.bucket_storage("StandardStorage") if prices else None
            cold = prices.bucket_storage("StandardIAStorage") if prices else None
            total = sum(stored.size_bytes for stored in bucket.storage)
            small = not bucket.objects or total < bucket.objects * MIN_OBJECT_BYTES
            large = any(
                stored.class_name == "StandardStorage" and stored.size_bytes >= MIN_BUCKET_BYTES
                for stored in bucket.storage
            )
            if small or not large:
                continue
            if standard is None or cold is None:
                if not unknown:
                    self.skip(resource, SkipReason.NO_PRICE)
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

    def _alike(self) -> bool:
        """Whether existing commitments cover every hour alike.

        The bill has no hours of the day. A commitment that covers half of the hours of a server may
        do so at night only, when other servers are off. All hours are alike only if every server
        that can use the commitment runs all the time.
        """
        return all(
            cost is not None and cost.steady
            for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True)
            if server.state in RUNNING and server.lifecycle == "on-demand"
        )

    def _unbilled(
        self, years: int, paid: Mapping[str, Decimal]
    ) -> tuple[list[tuple[Decimal, Decimal, Decimal]], bool]:
        """Servers that can use a plan and have no cost in the bill, as in `savings_plan`. They are
        taken to run all the time, with the largest discount that a server with the same operating
        system has. Also whether that is known for all of them."""
        found, known = [], True
        for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True):
            if (
                self.costs.basis is Basis.LIST
                or cost is not None
                or not is_newer_than_bill(server, self.inventory.cost)
                or server.state not in RUNNING
                or _skip_server(server, None) is not SkipReason.NO_COST
            ):
                continue
            prices = self.prices.get(server.region)
            if prices is None:
                continue
            planned = prices.ec2_savings_plan(
                server.type, server.operation, Plan.COMPUTE, years, Payment.NO_UPFRONT
            )
            listed = prices.ec2_on_demand(server.type, server.operation)
            if not planned or not listed:
                continue
            if server.operation in paid:
                worth = paid[server.operation] * listed / planned
                found.append((planned / listed, worth, planned * self.costs.month_hours))
            else:
                known = False
        return found, known

    def _share_now(self, server: AwsServer) -> Decimal:
        """The largest part of the time it can be running. One that is on for a week stays on."""
        now = self.inventory.collected_at
        share = running_share(server, now)
        on_for = (now - server.launched_at).total_seconds() / 3600
        return Decimal(1) if share is None or on_for >= MIN_HISTORY_HOURS else share

    def savings_plan(self, years: int) -> NoPlan | None:
        """One plan for all servers that run all the time, on what the suggestions leave over.
        Returns the reason when there is none."""
        month = self.costs.month_hours
        alike = self._alike()
        base = ZERO
        # Price of the plan as a share of the list price, on-demand USD that one USD of plan
        # replaces, and USD of plan the server can use: per hour, and in the month for the others.
        always: list[tuple[Decimal, Decimal, Decimal]] = []
        others: list[tuple[Decimal, Decimal, Decimal]] = []
        # The lowest price on demand as a share of the list price, by operating system.
        paid: dict[str, Decimal] = {}
        for server, cost, left in self.remaining:
            prices = self.prices[server.region]
            planned = prices.ec2_savings_plan(
                left.name, server.operation, Plan.COMPUTE, years, Payment.NO_UPFRONT
            )
            listed = prices.ec2_on_demand(left.name, server.operation)
            if not planned or not listed or not left.share:
                continue
            # At list price for the plan, so a discount of the customer can only add to the saving.
            hourly = planned * left.share
            if cost.steady and (alike or cost.on_demand_share == 1):
                worth = left.on_demand / (hourly * month)
                always.append((planned / listed, worth, hourly))
                base += hourly if worth > 1 else ZERO
            else:
                worth = left.on_demand / (hourly * cost.hours)
                # The bill has fewer hours of a server that is new.
                hours = max(cost.hours, month * self._share_now(server))
                others.append((planned / listed, worth, planned * hours))
            rate = worth * planned / listed
            paid[server.operation] = min(rate, paid.get(server.operation, rate))
        commitment = (base * COMMITMENT_SHARE).quantize(_COMMITMENT_STEP, rounding=ROUND_DOWN)
        if not commitment:
            if always:
                return NoPlan.NO_SAVING
            if any(cost.steady for _, cost, _ in self.remaining):
                return NoPlan.NO_SAVING if alike else NoPlan.HOURS_UNKNOWN
            return NoPlan.NONE_ALL_MONTH if self.remaining else NoPlan.NO_SERVERS
        unbilled, known = self._unbilled(years, paid)
        today = _replaced(always, others + unbilled, commitment, month)
        main = years == 1
        text = (
            f"Covers {COMMITMENT_SHARE:.0%} of the servers that run all the time, after the "
            "other changes and existing commitments. It is paid every hour of the term, also when "
            "nothing uses it. Preferred to Reserved Instances, which do not follow a server to "
            "another family or Region. An estimate from monthly totals."
        )
        made = _suggest(
            Kind.SAVINGS_PLAN,
            Resource("account"),
            (
                "on demand",
                f"Compute Savings Plan, {years} year{'' if main else 's'}, no upfront, "
                f"{commitment} USD per hour",
            ),
            today,
            today - commitment * self.costs.month_hours,
            text,
            self.level(Confidence.MEDIUM) if main else Confidence.LOW,
            in_total=main,
            notes=() if main else (SuggestionNote.THREE_YEARS,),
        )
        if not made:
            return NoPlan.NO_SAVING
        self.found += (
            made if known else [_option(one, SuggestionNote.UNBILLED_SERVERS) for one in made]
        )
        return None if known else NoPlan.UNBILLED_SERVERS

    # -- Reserved databases -------------------------------------------------

    def reservations(self, years: int) -> None:
        """Savings Plans here do not cover databases, so each class gets its own reservation."""
        for (region, name, engine, licence, deployment), paid in self.reservable.items():
            offer = None
            for payment in Payment:  # no upfront first, where AWS sells it
                offer = self.prices[region].database_reserved(
                    name, engine, licence, deployment, years, payment
                )
                if offer:
                    break
            resource = Resource(
                "database_class", region, f"{name}, {engine}, {licence}, {deployment}"
            )
            if offer is None:
                if years == 1:
                    self.skip(resource, SkipReason.NO_RESERVATION)
                continue
            monthly = offer.upfront / (12 * years) + offer.hourly * self.costs.month_hours
            # The cheapest first, because nobody knows which ones a reservation will pay for.
            # No more than ran all of last month.
            whole = int(sum((billed for _, billed in paid), ZERO) + 1 - NEARLY)
            worth = sorted(amount for amount, _ in paid if amount > monthly)[:whole]
            if not worth and years == 1:
                reason = SkipReason.RESERVATION_NOT_CHEAPER if whole else SkipReason.NOT_ALWAYS_ON
                self.skip(resource, reason)
            count = len(worth) - int(len(worth) * (1 - COMMITMENT_SHARE))
            today = sum(worth[:count], ZERO)
            main = years == 1 and payment is Payment.NO_UPFRONT
            text = (
                f"For {count} of {len(paid)} databases of this class that run all the time, after "
                "the other changes and existing reservations. It is paid for the whole term, also "
                "when nothing uses it."
            )
            due = (offer.upfront * count).quantize(_CENT) if offer.upfront else None
            if due:
                text += f" {due} USD is due at the start."
            upfront = "no" if payment is Payment.NO_UPFRONT else payment
            self.found += _suggest(
                Kind.RESERVATION,
                resource,
                (
                    "on demand",
                    f"{count} Reserved Instance{'s' if count > 1 else ''}, {years} "
                    f"year{'s' if years > 1 else ''}, {upfront} upfront",
                ),
                today,
                today - monthly * count,
                text,
                self.level(Confidence.MEDIUM) if main else Confidence.LOW,
                in_total=main,
                notes=() if years == 1 else (SuggestionNote.THREE_YEARS,),
                upfront=due,
            )


def _replaced(
    always: list[tuple[Decimal, Decimal, Decimal]],
    others: list[tuple[Decimal, Decimal, Decimal]],
    commitment: Decimal,
    month: Decimal,
) -> Decimal:
    """On-demand USD a month that the plan replaces at least.

    AWS uses a plan first where it saves the largest share of the list price. That can be a server
    on which this customer, with a discount, saves less. A server that is not always on may come
    first too, in all the hours it ran.
    """
    total, open_part = ZERO, commitment
    best_at: dict[Decimal, Decimal] = {}
    for ratio, worth, hourly in sorted(always):
        used = min(open_part, hourly)
        if used:
            total += worth * used * month
            best_at[ratio] = max(worth, best_at.get(ratio, ZERO))
        open_part -= used
    losses = []
    for ratio, worth, usd in others:
        # It pushes out what comes after it.
        loss = max((w for at, w in best_at.items() if at >= ratio), default=ZERO) - worth
        if loss > 0:
            losses.append((loss, usd))
    open_part = commitment * month
    for loss, usd in sorted(losses, reverse=True):
        used = min(open_part, usd)
        total -= loss * used
        open_part -= used
    return total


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
    no_plan: NoPlan | None = NoPlan.COMMITMENTS_UNREAD
    if Limit.COMMITMENTS_UNREAD not in costs.limits:
        # Nobody should buy a second plan while the first is not used up.
        no_plan = NoPlan.PLAN_NOT_USED_UP
        if not costs.unused_plans:
            no_plan = finder.savings_plan(1)
            finder.savings_plan(3)
        finder.reservations(1)
        finder.reservations(3)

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
        no_plan=no_plan,
        unmatched=costs.unmatched,
        unread=tuple(region for region in inventory.regions if region.unread),
        limits=costs.limits,
        customer_presentable=bool(prices) and all(p.presentable for p in prices.values()),
    )
