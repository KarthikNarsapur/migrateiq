"""Right-size servers to EC2 instances from utilisation, not from allocated capacity.

The rules are also written up in docs/sizing-rules.md. In short:

1. Required capacity per dimension (vCPU, memory) =
   allocated x max(measured utilisation, floor) x headroom, never more than allocated.
   Measured utilisation is read as a peak or p95 figure. Where utilisation is missing the
   requirement is the allocated capacity itself, the server is flagged
   `sized_on_allocated_capacity` and its confidence is LOW.
2. The cheapest current-generation instance that covers both requirements wins, across the
   compute, general purpose, memory and high memory families; ties go to the lowest name.
   Previous-generation families are never recommended.
3. Development and test servers with known CPU utilisation at or below 20% may also be sized on
   burstable instances, but only on a type whose published baseline CPU covers the measured load
   (above the baseline, unlimited mode bills CPU credits the On-Demand rate does not include).
4. x86 only, unless Graviton is requested and the operating system is a recognised Linux.
5. Windows is priced licence-included. Red Hat, SUSE and SQL Server licence premiums are not
   priced and an unrecognised operating system is priced as Linux: those results carry a note
   and LOW confidence, so the gap is never silent.
6. Storage is the provisioned size, rounded up to whole GiB, at the gp3 rate, because disk
   utilisation is not collected and EBS volumes are provisioned in whole GiB.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum

from migrateiq.core.inventory import Environment, PowerState, Server, UtilisationSource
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

# Families AWS has superseded (Haswell/Broadwell era and the first burstable generation). They are
# priced in the snapshot but never recommended: capacity is limited and a current type is cheaper
# or equal for the same shape. The snapshot does not carry the Price List's `currentGeneration`
# attribute, so this set is maintained by hand until scripts/build_price_snapshot.py records it.
PREVIOUS_GENERATION_FAMILIES = frozenset({"c4", "m4", "r3", "r4", "t2", "x1", "x1e"})

# AWS published baseline CPU, percent per vCPU, of the unlimited-mode burstable families
# (EC2 User Guide, "Baseline performance"). A burstable family not listed here is not used,
# because its CPU credit cost cannot be bounded.
BURSTABLE_BASELINE_PCT: Mapping[str, Mapping[str, Decimal]] = {
    family: {
        "nano": Decimal(5),
        "micro": Decimal(10),
        "small": Decimal(20),
        "medium": Decimal(20),
        "large": Decimal(30),
        "xlarge": Decimal(40),
        "2xlarge": Decimal(40),
    }
    for family in ("t3", "t3a", "t4g")
}

# Notes that mean part of the cost is not priced. Each makes the server's confidence LOW.
LICENCE_NOT_PRICED_NOTES = frozenset(
    {"os_licence_not_priced", "sql_licence_not_priced", "database_licence_not_priced"}
)

# RVTools reports the guest OS only, so a SQL Server or Oracle Database VM looks like a plain
# Windows or Linux one. The VM name is the one free-text field that reaches sizing. A heuristic
# that only lowers confidence, never the price:
# - a name token containing "sql" (MSSQL, SQL01, SQLPROD01, PRODSQL01, WEBSQL, SQLSRV) marks SQL
#   Server, unless it names a free engine (SQLite, MySQL, PostgreSQL, PgSQL, NoSQL);
# - a token starting "oracle" or "oradb" marks Oracle Database, unless it is the Oracle Linux OS
#   (the guest OS is Oracle Linux, the token is "oraclelinux...", or the next token is "linux")
#   and no other token is a database marker (rac, db, db01, oradb..., database, dbs..., ora19).
_NAME_TOKEN = re.compile(r"[a-z0-9]+", re.ASCII)
_FREE_SQL_ENGINES = ("sqlite", "mysql", "postgresql", "pgsql", "nosql")
_ORACLE_PREFIXES = ("oracle", "oradb")
# Where "oracle" may just be the Oracle Linux OS, another token must say database.
_DATABASE_MARKER = re.compile(
    r"rac|db[0-9]*|oradb[a-z0-9]*|database|dbs[a-z0-9]*|ora[0-9]+", re.ASCII
)

# Owner decision 2026-12-21: flex types (no sustained 100% CPU) only for development and test.
_NON_PRODUCTION = (Environment.DEVELOPMENT, Environment.TEST)
FLEX_SUFFIX = "-flex"
OS_UNRECOGNISED_NOTE = "os_unrecognised"

# Owner decision 2026-12-21: powered-off and suspended VMs are not part of the estimate total.
# Unknown power state (CSV, or no Powerstate column) counts as powered on.
EXCLUDED_POWER_STATES = frozenset({PowerState.OFF, PowerState.SUSPENDED})

# Kinds of licence the estimate does not price (bring-your-own-licence), in display order.
LICENCE_RHEL = "rhel"
LICENCE_SUSE = "suse"
LICENCE_SQL_SERVER = "sql_server"
LICENCE_ORACLE = "oracle_database"
LICENCE_UNKNOWN_OS = "unknown_os"
LICENCE_KINDS = (LICENCE_RHEL, LICENCE_SUSE, LICENCE_SQL_SERVER, LICENCE_ORACLE, LICENCE_UNKNOWN_OS)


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
    # Defaults keep results built without them (older tests, callers) valid.
    power_state: PowerState = PowerState.UNKNOWN
    # In-use storage as the export reports it. Information only: pricing uses storage_gb.
    storage_in_use_gb: float | None = None
    # Which licences are not in the price (LICENCE_KINDS values); empty when none.
    licence_kinds: tuple[str, ...] = ()

    @property
    def in_estimate(self) -> bool:
        """False for a powered-off or suspended server: listed apart, not in any total."""
        return self.power_state not in EXCLUDED_POWER_STATES


@dataclass(frozen=True, slots=True)
class SizingReport:
    results: tuple[ServerSizing, ...]
    pricing_source: str
    region: str
    options: SizingOptions
    # Set from the provider's type, never from the source string (CLAUDE.md rule 13).
    presentable: bool = False
    # Date (YYYY-MM-DD) of the price snapshot the figures come from, None if the provider has none.
    price_snapshot_date: str | None = None

    @property
    def sized_on_allocated_count(self) -> int:
        return sum(1 for r in self.results if r.sized_on_allocated_capacity)

    @property
    def low_confidence(self) -> bool:
        return any(r.confidence is Confidence.LOW for r in self.results)


# ---------------------------------------------------------------------------


class _Catalogue:
    """Instance types grouped by category, with memoised price lookups."""

    def __init__(self, provider: PricingProvider) -> None:
        self.provider = provider
        self.recommendable: list[InstanceType] = [
            t for t in provider.instance_types() if t.family not in PREVIOUS_GENERATION_FAMILIES
        ]
        self._prices: dict[tuple[str, OsFamily], InstancePrice | None] = {}
        self.storage_gb_month = provider.storage_gb_month()

    def price(self, name: str, os_family: OsFamily) -> InstancePrice | None:
        key = (name, os_family)
        if key not in self._prices:
            self._prices[key] = self.provider.instance_price(name, os_family)
        return self._prices[key]


def _decimal(value: float | int) -> Decimal:
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)


def _required(
    allocated: Decimal, utilisation: float | None, floor: Decimal, headroom: Decimal
) -> Decimal:
    if utilisation is None:
        return allocated
    effective = max(_decimal(utilisation), floor)
    return min(allocated, allocated * effective / _ONE_HUNDRED * headroom)


def _burstable_eligible(server: Server, options: SizingOptions) -> bool:
    return (
        server.environment in _NON_PRODUCTION
        and server.cpu_utilisation_pct is not None
        and server.cpu_utilisation_pct <= options.burstable_max_cpu_pct
    )


SNAPSHOT_NOT_USED_NOTE = "utilisation_snapshot_not_used"


def _without_snapshot_utilisation(server: Server) -> Server:
    """Snapshot guard: RVTools utilisation is one point-in-time sample, not a peak, so until the
    sizing rules weigh it explicitly it must not drive right-sizing. Such a server is sized on
    allocation, exactly as if it had no utilisation; the figures stay on the Server for display.
    """
    if server.utilisation_source is UtilisationSource.RVTOOLS_SNAPSHOT:
        return replace(server, cpu_utilisation_pct=None, memory_utilisation_pct=None)
    return server


def _within_baseline(instance: InstanceType, sustained_vcpu: Decimal) -> bool:
    """True if the measured load fits under the burstable type's published baseline."""
    baseline = BURSTABLE_BASELINE_PCT.get(instance.family, {})
    size = instance.name.partition(".")[2]
    pct = baseline.get(size)
    return pct is not None and sustained_vcpu <= Decimal(instance.vcpu) * pct / _ONE_HUNDRED


def _commercial_database_kind(name: str, os_text: str) -> str | None:
    """LICENCE_SQL_SERVER or LICENCE_ORACLE when the VM name says so, else None."""
    tokens = _NAME_TOKEN.findall(name.casefold())
    on_oracle_linux = "oracle linux" in os_text.casefold()
    for index, token in enumerate(tokens):
        if "sql" in token and not any(free in token for free in _FREE_SQL_ENGINES):
            return LICENCE_SQL_SERVER
        if token.startswith(_ORACLE_PREFIXES):
            following = tokens[index + 1] if index + 1 < len(tokens) else ""
            is_the_os = (
                on_oracle_linux or token.startswith("oraclelinux") or following.startswith("linux")
            )
            others = tokens[:index] + tokens[index + 1 :]
            if not is_the_os or any(_DATABASE_MARKER.fullmatch(other) for other in others):
                return LICENCE_ORACLE
    return None


def _licence_kinds(
    os_text: str, database_kind: str | None, notes: Sequence[str]
) -> tuple[str, ...]:
    """The licences not in the price, from the same facts that set the notes."""
    lowered = os_text.casefold()
    kinds: list[str] = []
    if "os_licence_not_priced" in notes:
        kinds.append(LICENCE_RHEL if ("red hat" in lowered or "rhel" in lowered) else LICENCE_SUSE)
    if "sql_licence_not_priced" in notes:
        kinds.append(LICENCE_SQL_SERVER)
    elif "database_licence_not_priced" in notes and database_kind is not None:
        kinds.append(database_kind)
    if OS_UNRECOGNISED_NOTE in notes:
        kinds.append(LICENCE_UNKNOWN_OS)
    return tuple(kinds)


def _billed_storage_gb(provisioned: float) -> Decimal:
    """EBS volumes are provisioned in whole GiB; the total is never less than its ceiling."""
    return _decimal(provisioned).to_integral_value(rounding=ROUND_CEILING)


def _size(server: Server, catalogue: _Catalogue, options: SizingOptions) -> ServerSizing:
    snapshot_ignored = server.utilisation_source is UtilisationSource.RVTOOLS_SNAPSHOT
    server = _without_snapshot_utilisation(server)
    headroom = _decimal(options.headroom)
    floor = _decimal(options.utilisation_floor_pct)
    vcpu_allocated = Decimal(server.vcpu)
    memory_allocated = _decimal(server.memory_gb)
    need_vcpu = _required(vcpu_allocated, server.cpu_utilisation_pct, floor, headroom)
    need_memory = _required(memory_allocated, server.memory_utilisation_pct, floor, headroom)

    notes: list[str] = []
    if snapshot_ignored:
        # The export had figures, so "missing" would be wrong: say why they were not used.
        notes.append(SNAPSHOT_NOT_USED_NOTE)
    else:
        if server.cpu_utilisation_pct is None:
            notes.append("cpu_utilisation_missing")
        if server.memory_utilisation_pct is None:
            notes.append("memory_utilisation_missing")
    on_allocated = bool(notes)

    os_class = classify_os(server.os)
    notes.extend(os_class.notes)
    database_kind = _commercial_database_kind(server.name, server.os)
    if database_kind is not None and "sql_licence_not_priced" not in notes:
        notes.append("database_licence_not_priced")
    licence_kinds = _licence_kinds(server.os, database_kind, notes)

    architectures = {Architecture.X86_64}
    if options.prefer_graviton and os_class.family is OsFamily.LINUX and os_class.recognised:
        architectures.add(Architecture.ARM64)

    burstable = _burstable_eligible(server, options)
    # Sustained load without headroom: what the burstable baseline has to carry.
    sustained_vcpu = (
        vcpu_allocated * max(_decimal(server.cpu_utilisation_pct), floor) / _ONE_HUNDRED
        if server.cpu_utilisation_pct is not None
        else vcpu_allocated
    )
    fitting = [
        t
        for t in catalogue.recommendable
        if t.architecture in architectures
        and (not t.family.endswith(FLEX_SUFFIX) or server.environment in _NON_PRODUCTION)
        and Decimal(t.vcpu) >= need_vcpu
        and _decimal(t.memory_gb) >= need_memory
        and (
            t.category is not Category.BURSTABLE
            or (burstable and _within_baseline(t, sustained_vcpu))
        )
    ]
    priced = [
        (price, t)
        for t in fitting
        if (price := catalogue.price(t.name, os_class.family)) is not None
    ]
    chosen: InstanceType | None = None
    chosen_price: InstancePrice | None = None
    if priced:
        chosen_price, chosen = min(
            priced, key=lambda pair: (pair[0].on_demand_hourly, pair[1].name)
        )
        if chosen.category is Category.BURSTABLE:
            notes.append("burstable_for_light_non_production")

    storage_gb = _billed_storage_gb(server.storage_gb)
    storage_monthly = storage_gb * catalogue.storage_gb_month
    cost_gap = bool(LICENCE_NOT_PRICED_NOTES.intersection(notes)) or OS_UNRECOGNISED_NOTE in notes
    confidence = Confidence.LOW if on_allocated or cost_gap else Confidence.NORMAL

    if chosen is None or chosen_price is None:
        if not fitting:
            notes.append("exceeds_largest_instance")
            status = SizingStatus.NO_FIT
        else:
            notes.append("no_price_for_os")
            status = SizingStatus.UNPRICED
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
            power_state=server.power_state,
            storage_in_use_gb=server.storage_in_use_gb,
            licence_kinds=licence_kinds,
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
        power_state=server.power_state,
        storage_in_use_gb=server.storage_in_use_gb,
        licence_kinds=licence_kinds,
    )


def _snapshot_date(provider: PricingProvider) -> str | None:
    """YYYY-MM-DD of the snapshot's generation, or None for a provider that has no such date."""
    generated = getattr(provider, "generated_at", None)
    return generated.strftime("%Y-%m-%d") if isinstance(generated, datetime) else None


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
        price_snapshot_date=_snapshot_date(provider),
    )


__all__ = [
    "BURSTABLE_BASELINE_PCT",
    "EXCLUDED_POWER_STATES",
    "FLEX_SUFFIX",
    "HOURS_PER_MONTH",
    "LICENCE_KINDS",
    "LICENCE_NOT_PRICED_NOTES",
    "LICENCE_ORACLE",
    "LICENCE_RHEL",
    "LICENCE_SQL_SERVER",
    "LICENCE_SUSE",
    "LICENCE_UNKNOWN_OS",
    "OS_UNRECOGNISED_NOTE",
    "PREVIOUS_GENERATION_FAMILIES",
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
