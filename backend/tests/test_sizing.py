from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from core_helpers import csv_row, to_csv
from migrateiq.core.inventory import Environment, Server, parse_csv, parse_rvtools_xlsx
from migrateiq.core.pricing import (
    Architecture,
    Category,
    JsonPricingProvider,
    OsFamily,
    PricingProvider,
)
from migrateiq.core.sizing import (
    HOURS_PER_MONTH,
    Confidence,
    SizingOptions,
    SizingStatus,
    classify_os,
    size_server,
    size_servers,
)
from pricing_stub import STORAGE_GB_MONTH, WINDOWS_PER_VCPU_HOUR, StaticProvider
from xlsx_builders import build_workbook, rvtools_row

LINUX = "Ubuntu Linux (64-bit)"
WINDOWS = "Microsoft Windows Server 2022 (64-bit)"


def server(
    vcpu: int = 8,
    memory_gb: float = 32,
    cpu: float | None = 50,
    memory: float | None = 50,
    *,
    os: str = LINUX,
    environment: Environment = Environment.PRODUCTION,
    name: str = "srv",
    storage_gb: float = 100,
) -> Server:
    return Server(
        name=name,
        os=os,
        vcpu=vcpu,
        memory_gb=memory_gb,
        storage_gb=storage_gb,
        cpu_utilisation_pct=cpu,
        memory_utilisation_pct=memory,
        environment=environment,
    )


@pytest.fixture
def provider() -> StaticProvider:
    return StaticProvider()


def pick(s: Server, provider: PricingProvider, **options: Any) -> str | None:
    result = size_server(s, provider, SizingOptions(**options) if options else None)
    return result.instance_type


class TestSizingFromUtilisationNotAllocation:
    def test_a_half_used_server_is_sized_below_its_allocation(
        self, provider: StaticProvider
    ) -> None:
        result = size_server(server(8, 32, 50, 50), provider)
        assert result.required_vcpu == Decimal("5")
        assert result.required_memory_gb == Decimal("20")
        assert result.instance_type == "m.2xlarge"
        assert result.status is SizingStatus.SIZED

    def test_a_mostly_idle_server_shrinks_a_lot_and_changes_family(
        self, provider: StaticProvider
    ) -> None:
        result = size_server(server(16, 64, 10, 20), provider)
        assert result.required_vcpu == Decimal("2")
        assert result.required_memory_gb == Decimal("16")
        assert result.instance_type == "r.large"
        assert result.category is Category.MEMORY

    def test_the_same_server_without_utilisation_is_sized_on_allocated_capacity(
        self, provider: StaticProvider
    ) -> None:
        result = size_server(server(16, 64, None, None), provider)
        assert (result.required_vcpu, result.required_memory_gb) == (Decimal("16"), Decimal("64"))
        assert result.instance_type == "m.4xlarge"

    def test_utilisation_floor(self, provider: StaticProvider) -> None:
        result = size_server(server(8, 32, 1, 1), provider)  # 1% is treated as 10%
        assert result.required_vcpu == Decimal("1")
        assert result.required_memory_gb == Decimal("4")
        assert result.instance_type == "c.large"  # 2 / 4 at 0.080 beats m.large at 0.096

    def test_never_sized_above_the_allocation(self, provider: StaticProvider) -> None:
        result = size_server(server(4, 16, 100, 100), provider)  # 100% x headroom would be 5 / 20
        assert (result.required_vcpu, result.required_memory_gb) == (Decimal("4"), Decimal("16"))
        assert result.instance_type == "m.xlarge"

    def test_headroom_is_configurable(self, provider: StaticProvider) -> None:
        tight = size_server(server(8, 32, 50, 50), provider, SizingOptions(headroom=1.0))
        loose = size_server(server(8, 32, 50, 50), provider, SizingOptions(headroom=2.0))
        assert tight.required_vcpu == Decimal("4")
        assert loose.required_vcpu == Decimal("8")
        assert tight.instance_type == "m.xlarge"
        assert loose.instance_type == "m.2xlarge"

    @pytest.mark.parametrize(
        "bad",
        [
            {"headroom": 0.99},
            {"headroom": 3.01},
            {"utilisation_floor_pct": -1},
            {"utilisation_floor_pct": 101},
            {"burstable_max_cpu_pct": 101},
        ],
    )
    def test_invalid_options_are_programmer_errors(self, bad: dict[str, float]) -> None:
        with pytest.raises(ValueError):
            SizingOptions(**bad)


class TestSizedOnAllocatedCapacityFlag:
    """Where utilisation is missing the server is sized on what is allocated, at low confidence."""

    @pytest.mark.parametrize(
        ("cpu", "memory", "flagged"),
        [(None, None, True), (10, None, True), (None, 10, True), (10, 10, False), (0, 0, False)],
    )
    def test_flag_and_confidence(
        self, provider: StaticProvider, cpu: Any, memory: Any, flagged: bool
    ) -> None:
        result = size_server(server(8, 32, cpu, memory), provider)
        assert result.sized_on_allocated_capacity is flagged
        assert result.confidence is (Confidence.LOW if flagged else Confidence.NORMAL)

    def test_notes_say_which_utilisation_is_missing(self, provider: StaticProvider) -> None:
        both = size_server(server(cpu=None, memory=None), provider)
        cpu_only = size_server(server(cpu=None, memory=40), provider)
        memory_only = size_server(server(cpu=40, memory=None), provider)
        assert {"cpu_utilisation_missing", "memory_utilisation_missing"} <= set(both.notes)
        assert "cpu_utilisation_missing" in cpu_only.notes
        assert "memory_utilisation_missing" not in cpu_only.notes
        assert "memory_utilisation_missing" in memory_only.notes
        assert "cpu_utilisation_missing" not in memory_only.notes

    def test_a_missing_dimension_uses_the_allocation_for_that_dimension_only(
        self, provider: StaticProvider
    ) -> None:
        result = size_server(server(16, 64, 10, None), provider)
        assert result.required_vcpu == Decimal("2")  # from utilisation
        assert result.required_memory_gb == Decimal("64")  # allocated

    def test_the_report_counts_flagged_servers(self, provider: StaticProvider) -> None:
        report = size_servers(
            [server(name="a", cpu=None, memory=None), server(name="b"), server(name="c", cpu=None)],
            provider,
        )
        assert report.sized_on_allocated_count == 2
        assert report.low_confidence is True
        assert [r.sized_on_allocated_capacity for r in report.results] == [True, False, True]

    def test_a_fully_measured_estate_is_not_low_confidence(self, provider: StaticProvider) -> None:
        report = size_servers([server(name="a"), server(name="b")], provider)
        assert report.sized_on_allocated_count == 0
        assert report.low_confidence is False

    def test_unsized_servers_still_carry_the_flag(self, provider: StaticProvider) -> None:
        result = size_server(server(512, 512, None, None), provider)
        assert result.status is SizingStatus.NO_FIT
        assert result.sized_on_allocated_capacity is True

    def test_servers_parsed_from_rvtools_are_flagged(self, provider: StaticProvider) -> None:
        parsed = parse_rvtools_xlsx(build_workbook([rvtools_row("a"), rvtools_row("b")]))
        report = size_servers(parsed.servers, provider)
        assert report.sized_on_allocated_count == 2
        assert all(r.confidence is Confidence.LOW for r in report.results)

    def test_servers_parsed_from_the_csv_template_with_utilisation_are_not(
        self, provider: StaticProvider
    ) -> None:
        parsed = parse_csv(to_csv([csv_row("a"), csv_row("b", cpu="", memory="")]))
        report = size_servers(parsed.servers, provider)
        assert [r.sized_on_allocated_capacity for r in report.results] == [False, True]


class TestFamilyRulesTable:
    """The cheapest instance that covers both requirements wins, whatever its family.
    See docs/sizing-rules.md. Stub rates per vCPU-hour: compute 0.040, general 0.048,
    memory 0.063, high memory 0.150."""

    @pytest.mark.parametrize(
        ("vcpu", "memory", "category", "expected"),
        [
            (4, 8, Category.COMPUTE, "c.xlarge"),  # 0.160
            (4, 12, Category.GENERAL, "m.xlarge"),  # 0.192, not c.2xlarge at 0.320
            (4, 16, Category.GENERAL, "m.xlarge"),
            (4, 24, Category.MEMORY, "r.xlarge"),  # 0.252, not m.2xlarge at 0.384
            (4, 32, Category.MEMORY, "r.xlarge"),
            (4, 48, Category.MEMORY, "r.2xlarge"),  # 0.504, not x.xlarge at 0.600
            (4, 64, Category.MEMORY, "r.2xlarge"),
            (4, 64.04, Category.HIGH_MEMORY, "x.xlarge"),  # 0.600, not r.4xlarge at 1.008
            (4, 128, Category.HIGH_MEMORY, "x.xlarge"),
        ],
    )
    def test_boundaries(
        self, provider: StaticProvider, vcpu: int, memory: float, category: Category, expected: str
    ) -> None:
        result = size_server(server(vcpu, memory, 100, 100), provider)
        assert result.category is category
        assert result.instance_type == expected

    def test_a_family_too_small_is_simply_not_a_candidate(self, provider: StaticProvider) -> None:
        result = size_server(server(32, 64, None, None), provider)  # compute stops at 16 vCPU
        assert result.instance_type == "m.8xlarge"
        assert "family_fallback" not in result.notes

    def test_nothing_fits(self, provider: StaticProvider) -> None:
        result = size_server(server(512, 512, None, None), provider)
        assert result.status is SizingStatus.NO_FIT
        assert result.instance_type is None
        assert result.compute_on_demand_monthly is None
        assert "exceeds_largest_instance" in result.notes

    def test_burstable_for_lightly_used_development_and_test_servers(
        self, provider: StaticProvider
    ) -> None:
        light = {"cpu": 15, "memory": 25}
        # Needs 0.75 vCPU / 5 GiB; sustained 0.6 vCPU fits t3.large's 2 x 30% baseline.
        development = server(4, 16, **light, environment=Environment.DEVELOPMENT)
        assert pick(development, provider) == "t3.large"
        assert pick(server(4, 16, **light, environment=Environment.TEST), provider) == "t3.large"
        for environment in (
            Environment.PRODUCTION,
            Environment.STAGING,
            Environment.UNSPECIFIED,
            Environment.DR,
        ):
            assert pick(server(4, 16, **light, environment=environment), provider) == "m.large"

    def test_burstable_needs_known_low_cpu(self, provider: StaticProvider) -> None:
        busy = server(4, 16, 25, 25, environment=Environment.DEVELOPMENT)
        unknown = server(4, 16, None, 25, environment=Environment.DEVELOPMENT)
        assert size_server(busy, provider).category is not Category.BURSTABLE
        assert size_server(unknown, provider).category is not Category.BURSTABLE


class TestOperatingSystems:
    @pytest.mark.parametrize(
        ("text", "family", "recognised", "notes"),
        [
            ("Microsoft Windows Server 2022 (64-bit)", OsFamily.WINDOWS, True, ()),
            ("Windows 10", OsFamily.WINDOWS, True, ()),
            ("Ubuntu Linux (64-bit)", OsFamily.LINUX, True, ()),
            ("Debian GNU/Linux 12", OsFamily.LINUX, True, ()),
            ("CentOS 7 (64-bit)", OsFamily.LINUX, True, ()),
            ("Amazon Linux 2", OsFamily.LINUX, True, ()),
            (
                "Red Hat Enterprise Linux 9 (64-bit)",
                OsFamily.LINUX,
                True,
                ("os_licence_not_priced",),
            ),
            ("SUSE Linux Enterprise 15", OsFamily.LINUX, True, ("os_licence_not_priced",)),
            (
                "Windows Server 2019 with SQL Server 2019",
                OsFamily.WINDOWS,
                True,
                ("sql_licence_not_priced",),
            ),
            ("Solaris 11", OsFamily.LINUX, False, ("os_unrecognised",)),
            ("", OsFamily.LINUX, False, ("os_unrecognised",)),
            ("WINDOWS", OsFamily.WINDOWS, True, ()),
        ],
    )
    def test_classification(
        self, text: str, family: OsFamily, recognised: bool, notes: tuple[str, ...]
    ) -> None:
        result = classify_os(text)
        assert result.family is family
        assert result.recognised is recognised
        assert result.notes == notes

    def test_windows_is_priced_with_the_licence_included(self, provider: StaticProvider) -> None:
        linux = size_server(server(os=LINUX), provider)
        windows = size_server(server(os=WINDOWS), provider)
        assert linux.instance_type == windows.instance_type
        assert windows.on_demand_hourly == linux.on_demand_hourly + WINDOWS_PER_VCPU_HOUR * 8

    def test_unknown_and_licensed_os_notes_reach_the_result(self, provider: StaticProvider) -> None:
        assert "os_unrecognised" in size_server(server(os="Solaris 11"), provider).notes
        assert (
            "os_licence_not_priced"
            in size_server(server(os="Red Hat Enterprise Linux 9"), provider).notes
        )

    def test_a_server_with_no_price_for_its_os_is_unpriced_not_a_crash(self) -> None:
        provider = StaticProvider(windows=False)
        result = size_server(server(os=WINDOWS), provider)
        assert result.status is SizingStatus.UNPRICED
        assert result.instance_type is None
        assert "no_price_for_os" in result.notes


class TestGraviton:
    def test_off_by_default(self, provider: StaticProvider) -> None:
        assert pick(server(8, 32, 100, 100), provider) == "m.2xlarge"

    def test_opt_in_for_linux(self, provider: StaticProvider) -> None:
        assert pick(server(8, 32, 100, 100), provider, prefer_graviton=True) == "g.2xlarge"

    def test_never_for_windows_or_unknown_os(self, provider: StaticProvider) -> None:
        assert (
            pick(server(8, 32, 100, 100, os=WINDOWS), provider, prefer_graviton=True) == "m.2xlarge"
        )
        assert (
            pick(server(8, 32, 100, 100, os="Solaris 11"), provider, prefer_graviton=True)
            == "m.2xlarge"
        )

    def test_the_chosen_architecture_is_reported(self, provider: StaticProvider) -> None:
        result = size_server(server(8, 32, 100, 100), provider, SizingOptions(prefer_graviton=True))
        assert result.architecture is Architecture.ARM64


class TestPricingAndOutputs:
    def test_monthly_figures_are_exact_decimals(self, provider: StaticProvider) -> None:
        result = size_server(server(8, 32, 50, 50, storage_gb=100), provider)
        assert result.on_demand_hourly == Decimal("0.384")
        assert (
            result.compute_on_demand_monthly
            == Decimal("0.384") * HOURS_PER_MONTH
            == Decimal("280.320")
        )
        assert result.savings_plan_hourly == Decimal("0.2688")
        assert result.compute_savings_plan_monthly == Decimal("196.224")
        assert result.storage_monthly == Decimal("100") * STORAGE_GB_MONTH == Decimal("10.0")
        assert isinstance(result.compute_on_demand_monthly, Decimal)

    def test_a_missing_savings_plan_rate_is_none_not_a_guess(self) -> None:
        result = size_server(server(), StaticProvider(savings_plan=False))
        assert result.savings_plan_hourly is None
        assert result.compute_savings_plan_monthly is None
        assert result.compute_on_demand_monthly is not None

    def test_ties_are_broken_by_name_so_results_are_deterministic(self) -> None:
        provider = StaticProvider(
            extra=[
                ("m.dup2", Category.GENERAL, Architecture.X86_64, 8, 32, Decimal("0.001")),
                ("m.dup1", Category.GENERAL, Architecture.X86_64, 8, 32, Decimal("0.001")),
            ]
        )
        assert pick(server(8, 32, 50, 50), provider) == "m.dup1"

    def test_results_keep_the_input_order_and_names(self, provider: StaticProvider) -> None:
        servers = [server(name=f"srv-{n}") for n in range(5)]
        report = size_servers(servers, provider)
        assert [r.server_name for r in report.results] == [s.name for s in servers]
        assert report.pricing_source == "test-static"
        assert report.region == "ap-south-1"

    def test_an_empty_estate(self, provider: StaticProvider) -> None:
        report = size_servers([], provider)
        assert report.results == ()
        assert report.sized_on_allocated_count == 0

    def test_any_object_with_the_right_shape_is_a_provider(self, provider: StaticProvider) -> None:
        assert isinstance(provider, PricingProvider)

        class NotAProvider:
            pass

        assert not isinstance(NotAProvider(), PricingProvider)

    def test_it_works_with_the_bundled_fixture_file(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "pricing_fixture.json"
        report = size_servers([server(8, 32, 50, 50)], JsonPricingProvider.from_path(fixture))
        assert report.pricing_source == "fixture"
        assert report.results[0].status is SizingStatus.SIZED
        assert report.results[0].instance_type == "m7i.2xlarge"

    def test_five_thousand_servers_are_sized_quickly(self, provider: StaticProvider) -> None:
        servers = [
            server(
                vcpu=2 ** (n % 5),
                memory_gb=4 * (1 + n % 7),
                cpu=n % 100,
                memory=(n * 7) % 100,
                name=f"s{n}",
            )
            for n in range(5000)
        ]
        started = time.perf_counter()
        report = size_servers(servers, provider)
        assert time.perf_counter() - started < 10
        assert len(report.results) == 5000


class TestInvariants:
    GRID = [
        (vcpu, memory, cpu, mem)
        for vcpu in (1, 2, 4, 8, 16, 32)
        for memory in (2.0, 8.0, 32.0, 128.0)
        for cpu in (None, 0, 5, 20, 50, 90, 100)
        for mem in (None, 0, 30, 100)
    ]

    def test_the_chosen_instance_always_covers_the_requirement(
        self, provider: StaticProvider
    ) -> None:
        for vcpu, memory, cpu, mem in self.GRID:
            result = size_server(server(vcpu, memory, cpu, mem), provider)
            if result.status is SizingStatus.SIZED:
                assert result.instance_vcpu is not None and result.instance_memory_gb is not None
                assert result.instance_vcpu >= result.required_vcpu
                assert result.instance_memory_gb >= result.required_memory_gb
            # The requirement never exceeds the allocation and never drops to zero.
            assert 0 < result.required_vcpu <= vcpu
            assert 0 < result.required_memory_gb <= Decimal(str(memory))

    def test_more_utilisation_never_gives_a_cheaper_instance(
        self, provider: StaticProvider
    ) -> None:
        for vcpu in (4, 16):
            for memory in (16.0, 64.0):
                previous = Decimal(0)
                for pct in (10, 20, 30, 40, 50, 60, 70, 80, 90, 100):
                    result = size_server(server(vcpu, memory, pct, pct), provider)
                    assert result.on_demand_hourly is not None
                    assert result.on_demand_hourly >= previous, (vcpu, memory, pct)
                    previous = result.on_demand_hourly

    def test_sizing_is_deterministic(self, provider: StaticProvider) -> None:
        servers = [
            server(vcpu, memory, cpu, mem, name=f"s{i}")
            for i, (vcpu, memory, cpu, mem) in enumerate(self.GRID[:200])
        ]
        assert size_servers(servers, provider) == size_servers(servers, provider)
