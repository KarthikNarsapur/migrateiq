"""Right-size servers to EC2 instances from utilisation, not from allocated capacity.

The rules are also written up in docs/sizing-rules.md. In short:

1. Required capacity per dimension (vCPU, memory) =
   allocated x max(measured utilisation, floor) x headroom, never more than allocated.
   Measured utilisation is read as a peak or p95 figure. Where utilisation is missing the
   requirement is the allocated capacity itself, the server is flagged
   `sized_on_allocated_capacity` and its confidence is LOW.
2. The ratio required_memory / required_vcpu picks the family:
   <= 3 compute, <= 6 general purpose, <= 12 memory optimised, above that high memory.
3. Development and test servers with known CPU utilisation at or below 20% try burstable first.
4. Within a family the cheapest instance that covers both requirements wins; ties go to the
   lowest name. If the family has nothing large enough, the next family up is tried.
5. x86 only, unless Graviton is requested and the operating system is a recognised Linux.
6. Windows is priced licence-included. Red Hat, SUSE and SQL Server licence premiums are not
   priced; the result carries a note.
7. Storage is the provisioned size at the gp3 rate, because disk utilisation is not collected.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum

from migrateiq.core.inventory import Environment, Server, UtilisationSource
from migrateiq.core.price_snapshot import SnapshotPricingProvider
from migrateiq.core.pricing import (
    Architecture,
    Category,
    InstancePrice,
    InstanceType,
    OsFamily,
    PricingProvider,
)

HOURS_PER_MONTH = Decimal(730)
_ONE_HUNDRED = Decimal(100)

# Family ratio thresholds (GiB of memory per vCPU), see the rules table.
COMPUTE_MAX_RATIO = Decimal(3)
GENERAL_MAX_RATIO = Decimal(6)
MEMORY_MAX_RATIO = Decimal(12)

_CATEGORY_ORDER = (Category.COMPUTE, Category.GENERAL, Category.MEMORY, Category.HIGH_MEMORY)


class Confidence(StrEnum):
    NORMAL = "normal"
    LOW = "low"


class SizingStatus(StrEnum):
    SIZED = "sized"
    NO_FIT = "no_fit"
    UNPRICED = "unpriced"


@dataclass(frozen=True, slots=True)
class SizingOptions:
    headroom: float = 1.25
    utilisation_floor_pct: float = 10.0
    prefer_graviton: bool = False
    burstable_max_cpu_pct: float = 20.0

    def __post_init__(self) -> None:
        if not 1.0 <= self.headroom <= 3.0:
            raise ValueError("headroom must be between 1.0 and 3.0")
        if not 0 < self.utilisation_floor_pct <= 100:
            raise ValueError("utilisation_floor_pct must be above 0 and at most 100")
        if not 0 <= self.burstable_max_cpu_pct <= 100:
            raise ValueError("burstable_max_cpu_pct must be between 0 and 100")


@dataclass(frozen=True, slots=True)
class OsClassification:
    family: OsFamily
    recognised: bool
    notes: tuple[str, ...]


_LICENSED_LINUX = ("red hat", "rhel", "suse", "sles")
_OTHER_LINUX = (
    "ubuntu",
    "debian",
    "centos",
    "rocky",
    "alma",
    "amazon linux",
    "oracle linux",
    "fedora",
    "linux",
)


def classify_os(text: str) -> OsClassification:
    """Map a guest operating system string to a price family."""
    lowered = text.casefold()
    if "windows" in lowered:
        notes = ("sql_licence_not_priced",) if "sql" in lowered else ()
        return OsClassification(OsFamily.WINDOWS, True, notes)
    if any(word in lowered for word in _LICENSED_LINUX):
        return OsClassification(OsFamily.LINUX, True, ("os_licence_not_priced",))
    if any(word in lowered for word in _OTHER_LINUX):
        return OsClassification(OsFamily.LINUX, True, ())
    return OsClassification(OsFamily.LINUX, False, ("os_unrecognised",))


@dataclass(frozen=True, slots=True)
class ServerSizing:
    server_name: str
    status: SizingStatus
    instance_type: str | None
    category: Category | None
    architecture: Architecture | None
    instance_vcpu: int | None
    instance_memory_gb: float | None
    required_vcpu: Decimal
    required_memory_gb: Decimal
    sized_on_allocated_capacity: bool
    confidence: Confidence
    os_family: OsFamily
    notes: tuple[str, ...]
    on_demand_hourly: Decimal | None
    savings_plan_hourly: Decimal | None
    compute_on_demand_monthly: Decimal | None
    compute_savings_plan_monthly: Decimal | None
    storage_gb: Decimal
    storage_monthly: Decimal


@dataclass(frozen=True, slots=True)
class SizingReport:
    results: tuple[ServerSizing, ...]
    pricing_source: str
    region: str
    options: SizingOptions
    # Set from the provider's type, never from the source string (CLAUDE.md rule 13).
    presentable: bool = False

    @property
    def sized_on_allocated_count(self) -> int:
        return sum(1 for r in self.results if r.sized_on_allocated_capacity)

    @property
    def low_confidence(self) -> bool:
        return self.sized_on_allocated_count > 0


# ---------------------------------------------------------------------------


class _Catalogue:
    """Instance types grouped by category, with memoised price lookups."""

    def __init__(self, provider: PricingProvider) -> None:
        self.provider = provider
        self.by_category: dict[Category, list[InstanceType]] = {}
        for instance in provider.instance_types():
            self.by_category.setdefault(instance.category, []).append(instance)
        self._prices: dict[tuple[str, OsFamily], InstancePrice | None] = {}
        self.storage_gb_month = provider.storage_gb_month()

    def price(self, name: str, os_family: OsFamily) -> InstancePrice | None:
        key = (name, os_family)
        if key not in self._prices:
            self._prices[key] = self.provider.instance_price(name, os_family)
        return self._prices[key]

    def largest(self) -> tuple[float, float]:
        types = [t for group in self.by_category.values() for t in group]
        return max((t.vcpu for t in types), default=0), max(
            (t.memory_gb for t in types), default=0.0
        )


def _decimal(value: float | int) -> Decimal:
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)


def _required(
    allocated: Decimal, utilisation: float | None, floor: Decimal, headroom: Decimal
) -> Decimal:
    if utilisation is None:
        return allocated
    effective = max(_decimal(utilisation), floor)
    return min(allocated, allocated * effective / _ONE_HUNDRED * headroom)


def _primary_category(ratio: Decimal) -> Category:
    if ratio <= COMPUTE_MAX_RATIO:
        return Category.COMPUTE
    if ratio <= GENERAL_MAX_RATIO:
        return Category.GENERAL
    if ratio <= MEMORY_MAX_RATIO:
        return Category.MEMORY
    return Category.HIGH_MEMORY


def _burstable_eligible(server: Server, options: SizingOptions) -> bool:
    return (
        server.environment in (Environment.DEVELOPMENT, Environment.TEST)
        and server.cpu_utilisation_pct is not None
        and server.cpu_utilisation_pct <= options.burstable_max_cpu_pct
    )


def _without_snapshot_utilisation(server: Server) -> Server:
    """Snapshot guard: RVTools utilisation is one point-in-time sample, not a peak, so until the
    sizing rules weigh it explicitly it must not drive right-sizing. Such a server is sized on
    allocation, exactly as if it had no utilisation; the figures stay on the Server for display.
    """
    if server.utilisation_source is UtilisationSource.RVTOOLS_SNAPSHOT:
        return replace(server, cpu_utilisation_pct=None, memory_utilisation_pct=None)
    return server


def _size(server: Server, catalogue: _Catalogue, options: SizingOptions) -> ServerSizing:
    server = _without_snapshot_utilisation(server)
    headroom = _decimal(options.headroom)
    floor = _decimal(options.utilisation_floor_pct)
    vcpu_allocated = Decimal(server.vcpu)
    memory_allocated = _decimal(server.memory_gb)
    need_vcpu = _required(vcpu_allocated, server.cpu_utilisation_pct, floor, headroom)
    need_memory = _required(memory_allocated, server.memory_utilisation_pct, floor, headroom)

    notes: list[str] = []
    if server.cpu_utilisation_pct is None:
        notes.append("cpu_utilisation_missing")
    if server.memory_utilisation_pct is None:
        notes.append("memory_utilisation_missing")
    on_allocated = bool(notes)

    os_class = classify_os(server.os)
    notes.extend(os_class.notes)

    architectures = {Architecture.X86_64}
    if options.prefer_graviton and os_class.family is OsFamily.LINUX and os_class.recognised:
        architectures.add(Architecture.ARM64)

    primary = _primary_category(need_memory / need_vcpu)
    chain: list[Category] = []
    if _burstable_eligible(server, options):
        chain.append(Category.BURSTABLE)
    chain.extend(_CATEGORY_ORDER[_CATEGORY_ORDER.index(primary) :])

    chosen: InstanceType | None = None
    chosen_price: InstancePrice | None = None
    any_fit = False
    any_fit_unpriced = False
    for category in chain:
        fitting = [
            t
            for t in catalogue.by_category.get(category, [])
            if t.architecture in architectures
            and Decimal(t.vcpu) >= need_vcpu
            and _decimal(t.memory_gb) >= need_memory
        ]
        if fitting:
            any_fit = True
        priced = [
            (price, t)
            for t in fitting
            if (price := catalogue.price(t.name, os_class.family)) is not None
        ]
        if fitting and not priced:
            any_fit_unpriced = True
        if priced:
            price, chosen = min(priced, key=lambda pair: (pair[0].on_demand_hourly, pair[1].name))
            chosen_price = price
            if category is Category.BURSTABLE:
                notes.append("burstable_for_light_non_production")
            elif category is not primary:
                notes.append("family_fallback")
            break

    storage_gb = _decimal(server.storage_gb)
    storage_monthly = storage_gb * catalogue.storage_gb_month
    confidence = Confidence.LOW if on_allocated else Confidence.NORMAL

    if chosen is None or chosen_price is None:
        if not any_fit:
            notes.append("exceeds_largest_instance")
            status = SizingStatus.NO_FIT
        else:
            notes.append("no_price_for_os")
            status = SizingStatus.UNPRICED
        del any_fit_unpriced
        return ServerSizing(
            server_name=server.name,
            status=status,
            instance_type=None,
            category=None,
            architecture=None,
            instance_vcpu=None,
            instance_memory_gb=None,
            required_vcpu=need_vcpu,
            required_memory_gb=need_memory,
            sized_on_allocated_capacity=on_allocated,
            confidence=confidence,
            os_family=os_class.family,
            notes=tuple(notes),
            on_demand_hourly=None,
            savings_plan_hourly=None,
            compute_on_demand_monthly=None,
            compute_savings_plan_monthly=None,
            storage_gb=storage_gb,
            storage_monthly=storage_monthly,
        )

    savings = chosen_price.savings_plan_1yr_hourly
    return ServerSizing(
        server_name=server.name,
        status=SizingStatus.SIZED,
        instance_type=chosen.name,
        category=chosen.category,
        architecture=chosen.architecture,
        instance_vcpu=chosen.vcpu,
        instance_memory_gb=chosen.memory_gb,
        required_vcpu=need_vcpu,
        required_memory_gb=need_memory,
        sized_on_allocated_capacity=on_allocated,
        confidence=confidence,
        os_family=os_class.family,
        notes=tuple(notes),
        on_demand_hourly=chosen_price.on_demand_hourly,
        savings_plan_hourly=savings,
        compute_on_demand_monthly=chosen_price.on_demand_hourly * HOURS_PER_MONTH,
        compute_savings_plan_monthly=None if savings is None else savings * HOURS_PER_MONTH,
        storage_gb=storage_gb,
        storage_monthly=storage_monthly,
    )


def size_server(
    server: Server, provider: PricingProvider, options: SizingOptions | None = None
) -> ServerSizing:
    """Size one server."""
    return _size(server, _Catalogue(provider), options or SizingOptions())


def size_servers(
    servers: Sequence[Server], provider: PricingProvider, options: SizingOptions | None = None
) -> SizingReport:
    """Size every server against one catalogue. Results keep the input order."""
    settings = options or SizingOptions()
    catalogue = _Catalogue(provider)
    results = tuple(_size(server, catalogue, settings) for server in servers)
    return SizingReport(
        results=results,
        pricing_source=provider.source,
        region=provider.region,
        options=settings,
        presentable=isinstance(provider, SnapshotPricingProvider) and provider.presentable,
    )


__all__ = [
    "HOURS_PER_MONTH",
    "Confidence",
    "OsClassification",
    "ServerSizing",
    "SizingOptions",
    "SizingReport",
    "SizingStatus",
    "classify_os",
    "size_server",
    "size_servers",
]

_ = Mapping  # re-exported typing helper kept for callers building option mappings
