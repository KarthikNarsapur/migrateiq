"""Suggestions that lower the bill of an AWS account, for its resources.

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
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from functools import partial
from typing import NamedTuple

from migrateiq.core.aws_costs import (
    MIN_HISTORY_HOURS,
    NEARLY,
    ONE,
    RUNNING,
    ZERO,
    AwsCosts,
    Basis,
    ComputeCost,
    Limit,
    Unmatched,
    billed_share,
    deployments,
    disk_items,
    family,
    list_disk,
    running_share,
)
from migrateiq.core.aws_inventory import (
    AwsInventory,
    AwsServer,
    LoadBalancer,
    NatGateway,
    RegionStatus,
    Usage,
)
from migrateiq.core.aws_usage import LOAD_BALANCING, dearest, fits, read_usage
from migrateiq.core.pricing import Architecture
from migrateiq.core.service_prices import (
    BILLED_ITEMS,
    Deployment,
    Payment,
    Plan,
    ServicePrices,
    Size,
)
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
# As long as the traffic figures of the file.
MIN_IDLE_DAYS = 14
_GIB = Decimal(2**30)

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
    IDLE_BALANCER = "load_balancer_without_traffic"
    IDLE_NAT = "nat_gateway_without_traffic"
    FREE_ADDRESS = "unattached_address"
    STOPPED_ADDRESS = "address_of_a_stopped_server"
    OLD_SNAPSHOTS = "snapshots_of_deleted_disks"
    COLD_FILES = "efs_infrequent_access"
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
    TRAFFIC_HISTORY = "not_enough_traffic_history"
    # A newer type of the same size can still be suggested.
    CPU_HISTORY = "not_enough_cpu_history"
    # Changes are still suggested, but not in the total.
    HOURS_UNCLEAR = "hours_it_ran_last_month_not_known"
    # Why a database, or a class of databases, gets no Reserved Instance.
    NOT_ALWAYS_ON = "not_shown_to_run_all_the_time_so_no_reservation"
    NO_RESERVATION = "no_reservation_is_sold"
    RESERVATION_NOT_CHEAPER = "a_reservation_would_not_be_cheaper"


class SuggestionNote(StrEnum):
    """What a reader has to know about one suggestion."""

    PEAK = "too_small_for_the_highest_peak"
    MEMORY_KEPT = "memory_not_reduced"
    HALF_CORES = "half_core_vcpus"
    NEEDS_DISCOUNT = "needs_todays_discount"
    HOURS_UNCLEAR = "hours_not_known"
    HOURS_SHARED = "hours_shared"
    UNUSED_PLAN = "existing_plan_may_already_pay"
    PLAN_MOVES = "an_existing_plan_may_move_to_another_server"
    THREE_YEARS = "instead_of_1_year"
    UNBILLED_SERVERS = "a_new_server_may_use_the_plan"
    COVERED_SERVERS = "a_server_with_a_commitment_may_use_the_plan"
    LIST_PRICE = "at_list_price_because_the_bill_has_no_full_month"
    ADDRESSES_TOO = "its_public_addresses_are_freed_too"
    AT_MOST = "at_most"
    TRAFFIC_ESTIMATED = "aws_only_estimates_its_traffic"
    OTHER_PRICE = "at_list_price_because_the_bill_has_an_unexpected_price"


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
    # The same for one that a commitment may cover, but only in part, and whose price is not known.
    COVERED_SERVERS = "a_server_that_a_commitment_may_cover_may_use_the_plan"
    NO_SAVING = "a_plan_would_not_be_cheaper"


_UNKNOWN_FIRST = {
    NoPlan.UNBILLED_SERVERS: SuggestionNote.UNBILLED_SERVERS,
    NoPlan.COVERED_SERVERS: SuggestionNote.COVERED_SERVERS,
}


@dataclass(frozen=True, slots=True)
class Resource:
    # server, disk, database, bucket, load_balancer, nat_gateway, address,
    # snapshots_of_a_region, file_system, account, or database_class for a reservation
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
    return [
        Suggestion(
            kind,
            resource,
            *change,
            today,
            today - saving,
            saving,
            confidence,
            in_total,
            _ordered(notes),
            upfront,
        )
    ]


def _ordered(notes: Iterable[SuggestionNote]) -> tuple[SuggestionNote, ...]:
    return tuple(sorted(set(notes), key=list(SuggestionNote).index))


def _option(one: Suggestion, why: SuggestionNote) -> Suggestion:
    notes = _ordered((*one.notes, why))
    return replace(one, notes=notes, confidence=Confidence.LOW, in_total=False)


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


@dataclass(frozen=True, slots=True)
class _Remaining:
    """What is still paid on demand after the suggestion in the main total."""

    name: str
    on_demand: Decimal
    share: Decimal


class _PlanUse(NamedTuple):
    """How a server uses a Savings Plan. AWS serves the lowest ratio first."""

    ratio: Decimal  # price with the plan, as a share of the list price
    worth: Decimal  # on-demand USD that one USD of plan replaces
    usd: Decimal  # of plan it can use: per hour if it runs all the time, otherwise in the month


type _ServerChange = tuple[AwsServer, ComputeCost, list[Suggestion], _Remaining]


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
        self.usage = read_usage(inventory)
        self.hours_given: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
        self.remaining: list[tuple[AwsServer, ComputeCost, _Remaining]] = []
        self._types: dict[tuple[object, ...], list[_Type]] = {}
        # The lowest price on demand as a share of the list price, by operating system.
        self._paid: dict[str, Decimal] = {}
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
        changes: list[_ServerChange] = []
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
        changes = self._keep_plans_in_place(changes)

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

    def _plan_ratio(self, name: str, server: AwsServer) -> Decimal:
        """AWS uses a plan first where this is lowest. Zero when it is not known."""
        planned, listed = self._plan_rates(name, server, 1)
        return planned / listed if listed else ZERO

    def plan_follows(self, server: AwsServer, prices: ServicePrices) -> Callable[[str], bool]:
        old = self._plan_rates(server.type, server, 1)[0]
        old_ratio = self._plan_ratio(server.type, server)

        def follows(name: str) -> bool:
            new = self._plan_rates(name, server, 1)[0]
            cheaper = ZERO < new <= old and self._plan_ratio(name, server) <= old_ratio
            return self.costs.flexible_plans and cheaper

        return follows

    def _keep_plans_in_place(self, changes: list[_ServerChange]) -> list[_ServerChange]:
        """AWS uses a plan first where it saves the largest share of the list price. So a server
        with a new type can take an existing plan from another one. That costs money when the plan
        is worth more there, because of the discounts. Then the change is only an option."""
        new_types = {(one.region, one.id): left.name for one, _, _, left in changes}
        rates: dict[str, Decimal] = {}  # the most that is paid on demand, by operating system
        in_plan = []
        for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True):
            listed = self._plan_rates(server.type, server, 1)[1]
            if cost and cost.hourly_most is not None and listed:
                rate = cost.hourly_most / listed
                rates[server.operation] = max(rate, rates.get(server.operation, ZERO))
            if cost and cost.plan_share and listed:
                in_plan.append((server, cost, listed))
        # The ratio and the worth, as in _PlanUse, of each server that a plan pays for.
        covered: set[tuple[Decimal, Decimal]] = set()
        for server, cost, listed in in_plan:
            rate = rates.get(server.operation, Decimal(1))
            if cost.hourly_most is not None:
                rate = cost.hourly_most / listed
            for name in (server.type, new_types.get((server.region, server.id), server.type)):
                if ratio := self._plan_ratio(name, server):
                    covered.add((ratio, rate / ratio))

        def takes(server: AwsServer, cost: ComputeCost, name: str) -> bool:
            ratio = self._plan_ratio(name, server)
            if name == server.type or not ratio:
                return False
            worth = (self._paid_rate(server, cost) or ZERO) / ratio
            return any(ratio < at and worth < there for at, there in covered)

        return [
            (
                server,
                cost,
                [_option(s, SuggestionNote.PLAN_MOVES) if s.in_total else s for s in found],
                _Remaining(server.type, cost.on_demand, cost.on_demand_share),
            )
            if takes(server, cost, left.name)
            else (server, cost, found, left)
            for server, cost, found, left in changes
        ]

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
        """A disk without a full month in the bill is shown at its list price. That is not in
        today's total, so what it can save is not in the total either."""
        states = {(s.region, s.id): s.state for s in self.inventory.servers}
        of_stopped: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        at_list = set()
        for disk, cost, new in zip(
            self.inventory.disks, self.costs.disks, self.costs.disks_new, strict=True
        ):
            if disk.state not in ("creating", "available", "in-use"):
                continue
            resource = Resource("disk", disk.region, disk.id)
            if new:
                items = disk_items(disk.type, disk.size_gib, disk.iops, disk.throughput_mibps)
                prices = self.prices.get(disk.region)
                cost = list_disk(prices, items) if prices else None
            if cost is None:
                self.skip(resource, SkipReason.NO_COST)
                continue
            found: list[Suggestion] = []
            attached = [(disk.region, server) for server in disk.attached_to]
            if disk.state == "available" and not attached:
                found = _suggest(
                    Kind.UNATTACHED,
                    resource,
                    (disk.type, "deleted"),
                    cost,
                    cost,
                    self.level(Confidence.MEDIUM),
                    in_total=True,
                )
            elif disk.type == "gp2":
                found = self.gp3(resource, disk.size_gib, disk.iops, cost)
            self.found += [_option(s, SuggestionNote.LIST_PRICE) for s in found] if new else found
            if attached and all(states.get(server) == "stopped" for server in attached):
                of_stopped[min(attached)] += cost  # once, also when several servers share it
                if new:
                    at_list.add(min(attached))
        for (region, server), cost in of_stopped.items():
            self.found += _suggest(
                Kind.STOPPED,
                Resource("server", region, server),
                ("stopped, disks kept", "disks deleted"),
                cost,
                cost,
                Confidence.LOW,
                in_total=False,
                notes=(SuggestionNote.LIST_PRICE,) if (region, server) in at_list else (),
            )

    def gp3(
        self, resource: Resource, size: int, reported: int | None, cost: Decimal
    ) -> list[Suggestion]:
        """gp3 with what the gp2 volume can reach: its IOPS or 3,000 burst, and throughput."""
        prices = self.prices.get(resource.region or "")
        if prices is None:
            self.skip(resource, SkipReason.NO_PRICE)
            return []
        iops = max(3_000, reported or 0, min(3 * size, 16_000))
        mibps = 128 if size <= 170 else 250
        old = list_disk(prices, disk_items("gp2", size, None, None))
        new = list_disk(prices, disk_items("gp3", size, iops, mibps))
        if not old or new is None:
            self.skip(resource, SkipReason.NO_PRICE)
            return []
        return _suggest(
            Kind.GP3,
            resource,
            ("gp2", f"gp3, {iops} IOPS, {mibps} MiB/s"),
            cost,
            cost * (1 - new / old),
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

    def _plan_rates(self, name: str, server: AwsServer, years: int) -> tuple[Decimal, Decimal]:
        """The price of an hour with a plan, and the list price. Zero when one is not known."""
        prices = self.prices.get(server.region)
        if prices is None:
            return ZERO, ZERO
        planned = prices.ec2_savings_plan(
            name, server.operation, Plan.COMPUTE, years, Payment.NO_UPFRONT
        )
        listed = prices.ec2_on_demand(name, server.operation)
        return (planned, listed) if planned and listed else (ZERO, ZERO)

    def _paid_rate(self, server: AwsServer, cost: ComputeCost | None) -> Decimal | None:
        """The least this one pays on demand, as a share of the list price. When the bill does not
        say it, the least that any server with its operating system pays."""
        if not self._paid:
            for one, known in zip(self.inventory.servers, self.costs.servers, strict=True):
                listed = self._plan_rates(one.type, one, 1)[1]
                if known and known.hourly and listed:
                    rate = known.hourly / listed
                    self._paid[one.operation] = min(rate, self._paid.get(one.operation, rate))
        listed = self._plan_rates(server.type, server, 1)[1]
        if cost and cost.hourly and listed:
            return cost.hourly / listed
        return self._paid.get(server.operation)

    def _also_first(self, years: int) -> tuple[list[_PlanUse], set[NoPlan]]:
        """Servers without a known on-demand cost that a plan may pay for first: those without a
        cost, such as new ones, and those that a commitment may cover, but perhaps only in part.
        They are taken to use as much as they can. Also why the plan is only an option, when nobody
        knows what one of them pays."""
        found: list[_PlanUse] = []
        unknown: set[NoPlan] = set()
        for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True):
            if server.state not in RUNNING:
                continue
            reason = _skip_server(server, cost)
            if cost is None:
                if reason is not SkipReason.NO_COST:
                    continue
            elif reason is not SkipReason.COMMITMENT:
                continue
            # The discount can be so large that nothing is known to be paid for the part on demand.
            open_share = 1 if cost is None or cost.may_be_covered else cost.on_demand_share
            planned, listed = self._plan_rates(server.type, server, years)
            if not planned or not open_share:
                continue
            rate = self._paid_rate(server, cost)
            if rate is None:
                unknown.add(NoPlan.COVERED_SERVERS if cost else NoPlan.UNBILLED_SERVERS)
                continue
            hours = self.costs.month_hours * open_share * (self._share_now(server) if cost else 1)
            found.append(_PlanUse(planned / listed, rate * listed / planned, planned * hours))
        return found, unknown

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
        always: dict[tuple[str, str, str], list[_PlanUse]] = defaultdict(list)
        others: list[_PlanUse] = []
        for server, cost, left in self.remaining:
            planned, listed = self._plan_rates(left.name, server, years)
            if not planned or not left.share:
                continue
            # At list price for the plan, so a discount of the customer can only add to the saving.
            hourly = planned * left.share
            if cost.steady and (alike or cost.on_demand_share == 1):
                worth = left.on_demand / (hourly * month)
                group = (server.region, family(left.name), server.operation)
                always[group].append(_PlanUse(planned / listed, worth, hourly))
                base += hourly if worth > 1 else ZERO
            else:
                worth = left.on_demand / (hourly * cost.hours)
                # The bill has fewer hours of a server that is new.
                hours = max(cost.hours, month * self._share_now(server))
                others.append(_PlanUse(planned / listed, worth, planned * hours))
        commitment = (base * COMMITMENT_SHARE).quantize(_COMMITMENT_STEP, rounding=ROUND_DOWN)
        if not commitment:
            if always:
                return NoPlan.NO_SAVING
            if any(cost.steady for _, cost, _ in self.remaining):
                return NoPlan.NO_SAVING if alike else NoPlan.HOURS_UNKNOWN
            return NoPlan.NONE_ALL_MONTH if self.remaining else NoPlan.NO_SERVERS
        first, unknown = self._also_first(years)
        orders, moved = self._any_size(always, years)
        today = min(
            _replaced(uses, others + first, commitment, month, taken)
            for uses in orders
            for taken in (ZERO, moved)
        )
        main = years == 1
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
            self.level(Confidence.MEDIUM) if main else Confidence.LOW,
            in_total=main,
            notes=() if main else (SuggestionNote.THREE_YEARS,),
        )
        if not made:
            return NoPlan.NO_SAVING
        for reason in sorted(unknown):
            made = [_option(one, _UNKNOWN_FIRST[reason]) for one in made]
        self.found += made
        return min(unknown, default=None)

    def _any_size(
        self, always: Mapping[tuple[str, str, str], list[_PlanUse]], years: int
    ) -> tuple[tuple[list[_PlanUse], list[_PlanUse]], Decimal]:
        """The uses in the order of AWS at its two extremes, and what existing plans may pay for
        more than in the billed month, in USD of plan per hour.

        A commitment may pay for another size of a family than in that month, and the plan prices
        of the sizes differ a little, because AWS rounds them. So a family with a commitment
        counts at its worst size. A plan also moves to a new type on which it saves more."""
        sizes: dict[tuple[str, str, str], list[_PlanUse]] = defaultdict(list)
        for server, cost in zip(self.inventory.servers, self.costs.servers, strict=True):
            planned, listed = self._plan_rates(server.type, server, years)
            rate = self._paid_rate(server, cost)
            # A commitment may have moved to a server that is not in the bill.
            unbilled = (
                cost is None
                and rate is not None
                and self.inventory.commitments
                and server.state in RUNNING
                and _skip_server(server, cost) is SkipReason.NO_COST
            )
            if planned and (unbilled or (cost and cost.on_demand_share < 1)):
                # Without a rate no size of it is on demand, so its worth is not used.
                worth = ZERO if rate is None else rate * listed / planned
                group = (server.region, family(server.type), server.operation)
                use = _PlanUse(planned / listed, worth, planned * (cost.plan_share if cost else 0))
                sizes[group].append(use)
        last = free = ZERO
        low, high, moved = [], [], self.costs.plans_nearly_used / self.costs.month_hours
        for group in {**always, **sizes}:
            uses, covered = always.get(group, []), sizes.get(group, [])
            if not covered:
                low += uses
                high += uses
                continue
            ratios = [one.ratio for one in uses + covered]
            worst = min(one.worth for one in uses + covered)
            low += [_PlanUse(min(ratios), worst, one.usd) for one in uses]
            high += [_PlanUse(max(ratios), worst, one.usd) for one in uses]
            in_plans = sum((one.usd for one in covered), ZERO)
            moved += in_plans * (max(ratios) / min(ratios) - 1)
            if in_plans:
                last, free = max(last, *ratios), free + in_plans
        for one in sorted(use for uses in always.values() for use in uses):
            if one.ratio < last:
                usd = min(one.usd, free)
                free -= usd
                moved += usd * (last / one.ratio - 1)
        return (low, high), moved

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
            due = (offer.upfront * count).quantize(_CENT) if offer.upfront else None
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
                self.level(Confidence.MEDIUM) if main else Confidence.LOW,
                in_total=main,
                notes=() if years == 1 else (SuggestionNote.THREE_YEARS,),
                upfront=due,
            )

    # -- What the bill has only by Region -----------------------------------

    def paid(self, region: str, service: str, name: str, item: str) -> _Paid | None:
        """The price of a unit, after the customer's discount. None without a list price.

        The bill has one sum for all kinds of an item. The discount is worked out as if all of it
        was the dearest kind, so with several kinds it comes out too large and the saving too
        small, never the other way round."""
        prices = self.prices.get(region)
        listed = prices.unit_price(BILLED_ITEMS[service, name][0], item) if prices else None
        if prices is None or listed is None:
            return None
        at_list = listed.cost(ONE)
        found = self.usage.get((region, service, name))
        if found is None or found.quantity <= 0:
            return _Paid(at_list, ZERO, ZERO)
        if found.amount <= 0:
            return _Paid(ZERO, found.quantity, ZERO)
        high = dearest(prices, found)
        whole = high.cost(found.quantity) if high else ZERO
        if not whole or not fits(found.amount / whole):
            return _Paid(at_list, ZERO, ZERO, expected=False)
        return _Paid(at_list * min(found.amount / whole, ONE), found.quantity, found.amount)

    def by_the_hour(
        self,
        kind: Kind,
        resource: Resource,
        change: tuple[str, str],
        billed: tuple[str, str, str],
        confidence: Confidence,
        *,
        all_month: bool = True,
        option: bool = False,
        notes: tuple[SuggestionNote, ...] = (),
    ) -> None:
        """Something to delete that costs the same in every hour. `billed` is the service, usage
        type and item. The hours of the bill are given out once, so that the savings of one usage
        type are never more than its cost. What gets none is an option at list price."""
        paid = self.paid(resource.region or "", *billed)
        if paid is None:
            self.skip(resource, SkipReason.NO_PRICE)
            return
        key = (resource.region or "", *billed[:2])
        month = self.costs.month_hours
        left = paid.quantity - self.hours_given[key]
        cost = paid.rate * month
        in_bill = all_month and left >= month * NEARLY
        if in_bill:
            self.hours_given[key] += min(left, month)
            cost = paid.rate * min(left, month)
        found = _suggest(kind, resource, change, cost, cost, confidence, in_total=not option,
                         notes=notes)  # fmt: skip
        why = SuggestionNote.LIST_PRICE if paid.expected else SuggestionNote.OTHER_PRICE
        self.found += found if in_bill else [_option(one, why) for one in found]

    def idle(self, resource: Resource, one: LoadBalancer | NatGateway, hours: int) -> bool:
        """No traffic in two weeks, by at least `hours` hours of data."""
        age = self.inventory.collected_at - one.created_at
        if one.traffic is None or age < timedelta(days=MIN_IDLE_DAYS) or one.traffic.hours < hours:
            # Traffic in few hours is still traffic.
            if one.traffic is None or not one.traffic.bytes:
                self.skip(resource, SkipReason.TRAFFIC_HISTORY)
            return False
        return not one.traffic.bytes

    def load_balancers(self) -> None:
        for one in self.inventory.load_balancers:
            resource = Resource("load_balancer", one.region, one.name)
            # Without traffic there is no data at all, so no hours are asked for.
            if one.state != "active" or not self.idle(resource, one, 0):
                continue
            # AWS only estimates the traffic of this kind.
            classic = one.type == "classic"
            notes = [SuggestionNote.ADDRESSES_TOO] if one.internet_facing else []
            notes += [SuggestionNote.TRAFFIC_ESTIMATED] if classic else []
            self.by_the_hour(
                Kind.IDLE_BALANCER,
                resource,
                (one.type, "deleted"),
                (LOAD_BALANCING, "LoadBalancerUsage", f"{one.type}_hour"),
                Confidence.LOW if classic else Confidence.MEDIUM,
                all_month=billed_share(one, self.inventory.cost) >= NEARLY,
                option=classic,
                notes=tuple(notes),
            )

    def nat_gateways(self) -> None:
        for one in self.inventory.nat_gateways:
            resource = Resource("nat_gateway", one.region, one.id)
            if one.state != "available" or not self.idle(resource, one, MIN_HISTORY_HOURS):
                continue
            self.by_the_hour(
                Kind.IDLE_NAT,
                resource,
                ("public" if one.public else "private", "deleted"),
                ("EC2 - Other", "NatGateway-Hours", "hour"),
                Confidence.MEDIUM,
                all_month=billed_share(one, self.inventory.cost) >= NEARLY,
                notes=(SuggestionNote.ADDRESSES_TOO,) if one.public else (),
            )

    def addresses(self) -> None:
        stopped = {(s.region, s.id) for s in self.inventory.servers if s.state == "stopped"}
        billed = ("Amazon Virtual Private Cloud", "PublicIPv4:IdleAddress", "idle_hour")
        rows = self.inventory.addresses
        for one in rows:
            if not one.attached:
                resource = Resource("address", one.region, one.id)
                change = ("attached to nothing", "released")
                self.by_the_hour(Kind.FREE_ADDRESS, resource, change, billed, Confidence.HIGH)
        for one in rows:
            if one.server and (one.region, one.server) in stopped:
                self.by_the_hour(
                    Kind.STOPPED_ADDRESS,
                    Resource("address", one.region, one.id),
                    (f"on the stopped server {one.server}", "released"),
                    billed,
                    Confidence.LOW,
                    option=True,
                )

    def snapshots(self) -> None:
        """The list has the size of a disk and not of a snapshot, so the saving is a limit."""
        for one in self.inventory.snapshots:
            if not one.unused_count:
                continue
            resource = Resource("snapshots_of_a_region", one.region)
            other = ("EC2 - Other", "EBS:SnapshotUsage", "snapshot_gb_month")
            paid = self.paid(one.region, *other)
            archive = self.usage.get((one.region, "EC2 - Other", "EBS:SnapshotArchiveStorage"))
            if paid is None or not paid.amount:
                self.skip(resource, SkipReason.NO_COST)
                continue
            today = paid.amount + (max(archive.amount, ZERO) if archive else ZERO)
            names = ", ".join(s.id for s in one.unused[:3])
            self.found += _suggest(
                Kind.OLD_SNAPSHOTS,
                resource,
                (
                    f"{one.unused_count:,} of {one.count:,}, oldest: {names}",
                    "deleted after a check",
                ),
                today,
                min(paid.rate * one.unused_disk_gib, today),
                Confidence.LOW,
                in_total=False,
                notes=(SuggestionNote.AT_MOST,),
            )

    def file_systems(self) -> None:
        """All of it in the colder class is the most that this can save."""
        for one in self.inventory.file_systems:
            colder = one.infrequent_bytes or one.archive_bytes
            if colder or one.standard_bytes < MIN_BUCKET_BYTES:
                continue
            resource = Resource("file_system", one.region, one.id)
            zone = one.one_zone
            usage = "TimedStorage-Z-ByteHrs" if zone else "TimedStorage-ByteHrs"
            item = "one_zone_gb_month" if zone else "standard_gb_month"
            paid = self.paid(one.region, "Amazon Elastic File System", usage, item)
            if zone:
                cold = "one_zone_ia_gb_month"
            else:
                elastic = one.throughput_mode == "elastic"
                cold = "ia_elastic_gb_month" if elastic else "ia_gb_month"
            prices = self.prices.get(one.region)
            now, then = (
                prices.unit_price("file_system", name) if prices else None for name in (item, cold)
            )
            if paid is None or not paid.amount or now is None or then is None:
                self.skip(resource, SkipReason.NO_COST)
                continue
            today = min(paid.rate * one.standard_bytes / _GIB, paid.amount)
            self.found += _suggest(
                Kind.COLD_FILES,
                resource,
                ("Standard", "Infrequent Access"),
                today,
                today * (1 - then.cost(ONE) / now.cost(ONE)),
                Confidence.LOW,
                in_total=False,
                notes=(SuggestionNote.AT_MOST,),
            )


@dataclass(frozen=True, slots=True)
class _Paid:
    rate: Decimal
    # Of the whole usage type. Zero when the bill does not have it.
    quantity: Decimal
    amount: Decimal
    expected: bool = True  # False when the bill does not fit the list price


def _replaced(
    always: list[_PlanUse],
    others: list[_PlanUse],
    commitment: Decimal,
    month: Decimal,
    taken: Decimal,
) -> Decimal:
    """On-demand USD a month that the plan replaces at least, after existing plans have `taken`
    their part.

    AWS uses a plan first where it saves the largest share of the list price. That can be a server
    on which this customer, with a discount, saves less. A server that is not always on may come
    first too, in all the hours it ran.
    """
    total, open_part = ZERO, commitment
    best_at: dict[Decimal, Decimal] = {}
    for ratio, worth, hourly in sorted(always):
        gone = min(taken, hourly)
        taken -= gone
        used = min(open_part, hourly - gone)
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
    finder.load_balancers()
    finder.nat_gateways()
    finder.addresses()
    finder.snapshots()
    finder.file_systems()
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
