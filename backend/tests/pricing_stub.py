"""A tiny in-memory pricing provider with a catalogue small enough to reason about by hand."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from migrateiq.core.pricing import (
    Architecture,
    Category,
    InstancePrice,
    InstanceType,
    OsFamily,
)

# name, category, architecture, vcpu, memory_gb
CATALOGUE: list[tuple[str, Category, Architecture, int, float]] = [
    ("c.large", Category.COMPUTE, Architecture.X86_64, 2, 4),
    ("c.xlarge", Category.COMPUTE, Architecture.X86_64, 4, 8),
    ("c.2xlarge", Category.COMPUTE, Architecture.X86_64, 8, 16),
    ("c.4xlarge", Category.COMPUTE, Architecture.X86_64, 16, 32),
    ("m.large", Category.GENERAL, Architecture.X86_64, 2, 8),
    ("m.xlarge", Category.GENERAL, Architecture.X86_64, 4, 16),
    ("m.2xlarge", Category.GENERAL, Architecture.X86_64, 8, 32),
    ("m.4xlarge", Category.GENERAL, Architecture.X86_64, 16, 64),
    ("m.8xlarge", Category.GENERAL, Architecture.X86_64, 32, 128),
    ("r.large", Category.MEMORY, Architecture.X86_64, 2, 16),
    ("r.xlarge", Category.MEMORY, Architecture.X86_64, 4, 32),
    ("r.2xlarge", Category.MEMORY, Architecture.X86_64, 8, 64),
    ("r.4xlarge", Category.MEMORY, Architecture.X86_64, 16, 128),
    ("x.xlarge", Category.HIGH_MEMORY, Architecture.X86_64, 4, 128),
    ("x.2xlarge", Category.HIGH_MEMORY, Architecture.X86_64, 8, 256),
    ("t3.small", Category.BURSTABLE, Architecture.X86_64, 2, 2),
    ("t3.medium", Category.BURSTABLE, Architecture.X86_64, 2, 4),
    ("t3.large", Category.BURSTABLE, Architecture.X86_64, 2, 8),
    ("t3.xlarge", Category.BURSTABLE, Architecture.X86_64, 4, 16),
    ("g.large", Category.GENERAL, Architecture.ARM64, 2, 8),
    ("g.xlarge", Category.GENERAL, Architecture.ARM64, 4, 16),
    ("g.2xlarge", Category.GENERAL, Architecture.ARM64, 8, 32),
]

PER_VCPU_HOUR = {
    Category.COMPUTE: Decimal("0.040"),
    Category.GENERAL: Decimal("0.048"),
    Category.MEMORY: Decimal("0.063"),
    Category.HIGH_MEMORY: Decimal("0.150"),
    Category.BURSTABLE: Decimal("0.021"),
}
GRAVITON_PER_VCPU_HOUR = Decimal("0.0384")
WINDOWS_PER_VCPU_HOUR = Decimal("0.046")
SAVINGS_PLAN_FACTOR = Decimal("0.70")
STORAGE_GB_MONTH = Decimal("0.10")


class StaticProvider:
    """Not a subclass of anything: it only has to satisfy the PricingProvider protocol."""

    def __init__(
        self,
        *,
        source: str = "test-static",
        windows: bool = True,
        savings_plan: bool = True,
        no_savings_plan_for: Sequence[str] = (),
        extra: Sequence[tuple[str, Category, Architecture, int, float, Decimal]] = (),
        catalogue: Sequence[tuple[str, Category, Architecture, int, float]] | None = None,
    ) -> None:
        self.source = source
        self.region = "ap-south-1"
        self._windows = windows
        self._savings_plan = savings_plan
        self._no_savings_plan_for = frozenset(no_savings_plan_for)
        self._types: dict[str, InstanceType] = {}
        self._hourly: dict[str, Decimal] = {}
        for name, category, arch, vcpu, memory in catalogue if catalogue is not None else CATALOGUE:
            rate = GRAVITON_PER_VCPU_HOUR if arch is Architecture.ARM64 else PER_VCPU_HOUR[category]
            self._add(name, category, arch, vcpu, memory, rate * vcpu)
        for name, category, arch, vcpu, memory, hourly in extra:
            self._add(name, category, arch, vcpu, memory, hourly)

    def _add(
        self,
        name: str,
        category: Category,
        arch: Architecture,
        vcpu: int,
        memory: float,
        hourly: Decimal,
    ) -> None:
        self._types[name] = InstanceType(
            name=name,
            family=name.split(".")[0],
            category=category,
            architecture=arch,
            vcpu=vcpu,
            memory_gb=memory,
        )
        self._hourly[name] = hourly

    def instance_types(self) -> Sequence[InstanceType]:
        return tuple(self._types.values())

    def instance_price(self, name: str, os_family: OsFamily) -> InstancePrice | None:
        instance = self._types.get(name)
        if instance is None:
            return None
        base = self._hourly[name]
        if os_family is OsFamily.WINDOWS:
            if not self._windows or instance.architecture is Architecture.ARM64:
                return None
            base = base + WINDOWS_PER_VCPU_HOUR * instance.vcpu
        savings = (
            base * SAVINGS_PLAN_FACTOR
            if self._savings_plan and name not in self._no_savings_plan_for
            else None
        )
        return InstancePrice(on_demand_hourly=base, savings_plan_1yr_hourly=savings)

    def storage_gb_month(self) -> Decimal:
        return STORAGE_GB_MONTH


class PresentableStaticProvider(StaticProvider):
    """Stand-in for the real snapshot provider in tests that need a presentable result.

    Presentability comes from the provider TYPE (sizing checks isinstance against the real class),
    so a test must swap that class name in sizing; see `make_presentable`.
    """

    presentable = True


def make_presentable(monkeypatch: object, source: str = "aws-price-list") -> StaticProvider:
    from migrateiq.core import sizing

    monkeypatch.setattr(sizing, "SnapshotPricingProvider", PresentableStaticProvider)  # type: ignore[attr-defined]
    return PresentableStaticProvider(source=source)
