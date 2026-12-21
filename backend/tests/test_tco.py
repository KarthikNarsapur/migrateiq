from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.pricing import JsonPricingProvider
from migrateiq.core.sizing import size_servers
from migrateiq.core.tco import (
    MAX_MONTHLY_COST,
    SP_TCO_FIELDS,
    SP_UNAVAILABLE_REASON,
    InvalidCostError,
    compute_tco,
    parse_monthly_cost,
    suppress_unavailable_savings_plan,
)
from pricing_stub import StaticProvider
from test_sizing import LINUX, server


@pytest.fixture
def provider() -> StaticProvider:
    return StaticProvider()


def report_for(provider: Any, *servers: Any) -> Any:
    return size_servers(list(servers), provider)


class TestArithmetic:
    def test_known_numbers(self, provider: StaticProvider) -> None:
        # 8 vCPU / 32 GB at 50%: m.2xlarge. On-demand 280.32 + 10.00 storage = 290.32.
        # Savings plan compute 196.224 + 10.00 storage = 206.224 -> 206.22.
        result = compute_tco("400", report_for(provider, server(8, 32, 50, 50)))
        assert result.current_monthly == Decimal("400.00")
        assert result.aws_on_demand_monthly == Decimal("290.32")
        assert result.aws_one_year_sp_monthly == Decimal("206.22")
        assert result.saving_on_demand_monthly == Decimal("109.68")
        assert result.saving_one_year_sp_monthly == Decimal("193.78")
        assert result.saving_on_demand_pct == Decimal("27.42")
        assert result.saving_one_year_sp_pct == Decimal("48.45")  # 48.445 rounds half up
        assert result.saving_on_demand_annual == Decimal("1316.16")
        assert result.saving_one_year_sp_annual == Decimal("2325.36")
        assert result.cheaper_on_aws_on_demand and result.cheaper_on_aws_one_year_sp
        assert result.currency == "USD"

    def test_several_servers_are_summed_before_rounding(self, provider: StaticProvider) -> None:
        servers = [server(8, 32, 50, 50, name=f"s{n}") for n in range(3)]
        result = compute_tco(1000, report_for(provider, *servers))
        assert result.aws_on_demand_monthly == Decimal("870.96")
        assert result.servers_total == 3
        assert result.servers_priced == 3

    def test_storage_is_not_discounted_by_the_savings_plan(self, provider: StaticProvider) -> None:
        small = compute_tco(0, report_for(provider, server(8, 32, 50, 50, storage_gb=0)))
        big = compute_tco(0, report_for(provider, server(8, 32, 50, 50, storage_gb=1000)))
        assert big.aws_on_demand_monthly - small.aws_on_demand_monthly == Decimal("100.00")
        assert big.aws_one_year_sp_monthly - small.aws_one_year_sp_monthly == Decimal("100.00")

    def test_aws_more_expensive_gives_negative_savings(self, provider: StaticProvider) -> None:
        result = compute_tco("100", report_for(provider, server(8, 32, 50, 50)))
        assert result.saving_on_demand_monthly == Decimal("-190.32")
        assert result.saving_on_demand_pct == Decimal("-190.32")
        assert not result.cheaper_on_aws_on_demand

    def test_break_even(self, provider: StaticProvider) -> None:
        result = compute_tco("290.32", report_for(provider, server(8, 32, 50, 50)))
        assert result.saving_on_demand_monthly == Decimal("0.00")
        assert not result.cheaper_on_aws_on_demand

    def test_zero_current_cost_has_no_percentage(self, provider: StaticProvider) -> None:
        result = compute_tco(0, report_for(provider, server()))
        assert result.saving_on_demand_pct is None
        assert result.saving_one_year_sp_pct is None
        assert result.saving_on_demand_monthly < 0

    def test_an_empty_estate(self, provider: StaticProvider) -> None:
        result = compute_tco("500", report_for(provider))
        assert result.aws_on_demand_monthly == Decimal("0.00")
        assert result.saving_on_demand_monthly is None  # nothing to compare: not a 100 % saving
        assert result.comparison_available is False
        assert result.servers_total == 0

    def test_all_servers_lacking_a_rate_gives_no_savings_plan_figures(self) -> None:
        provider = StaticProvider(savings_plan=False)
        result = compute_tco("400", report_for(provider, server(8, 32, 50, 50)))
        assert result.savings_plan_available is False
        assert result.savings_plan_unavailable_reason == SP_UNAVAILABLE_REASON
        for name in SP_TCO_FIELDS:
            assert getattr(result, name) is None, name
        assert result.servers_without_sp_rate == 1
        # On-demand numbers are untouched.
        assert result.aws_on_demand_monthly == Decimal("290.32")
        assert result.saving_on_demand_pct == Decimal("27.42")

    def test_a_mixed_estate_gives_no_savings_plan_figures(self) -> None:
        provider = StaticProvider(no_savings_plan_for=["m.2xlarge"])
        report = report_for(
            provider, server(8, 32, 50, 50, name="a"), server(2, 4, 50, 50, name="b")
        )
        without = sum(r.compute_savings_plan_monthly is None for r in report.results)
        assert 0 < without < 2
        result = compute_tco("400", report)
        assert result.savings_plan_available is False
        assert all(getattr(result, name) is None for name in SP_TCO_FIELDS)
        assert result.servers_without_sp_rate == without

    def test_all_servers_with_a_rate_keeps_the_figures(self, provider: StaticProvider) -> None:
        result = compute_tco("400", report_for(provider, server(8, 32, 50, 50)))
        assert result.savings_plan_available is True
        assert result.savings_plan_unavailable_reason is None
        assert result.servers_without_sp_rate == 0

    def test_unsized_servers_do_not_count_as_lacking_a_rate(self, provider: StaticProvider) -> None:
        result = compute_tco(
            "400",
            report_for(provider, server(8, 32, 50, 50), server(512, 512, None, None, name="huge")),
        )
        assert result.savings_plan_available is True

    def test_customer_presentable_is_unchanged(self) -> None:
        provider = StaticProvider(savings_plan=False)
        report = report_for(provider, server(8, 32, 50, 50))
        assert compute_tco("400", report).customer_presentable is report.presentable


class TestStoredResults:
    def test_legacy_stored_figures_are_suppressed(self) -> None:
        tco = {
            "servers_without_sp_rate": 8,
            "aws_one_year_sp_monthly": "932.41",
            "saving_one_year_sp_pct": "81.35",
        }
        clean, servers = suppress_unavailable_savings_plan(
            tco, [{"name": "a", "one_year_sp_monthly": "5.00"}]
        )
        assert clean["aws_one_year_sp_monthly"] is None
        assert clean["saving_one_year_sp_pct"] is None
        assert clean["savings_plan_available"] is False
        assert clean["servers_without_sp_rate"] == 8
        assert servers[0]["one_year_sp_monthly"] is None
        assert tco["aws_one_year_sp_monthly"] == "932.41"  # the input is not mutated

    def test_stored_results_with_every_rate_are_unchanged(self) -> None:
        tco = {"servers_without_sp_rate": 0, "aws_one_year_sp_monthly": "322.65"}
        clean, servers = suppress_unavailable_savings_plan(tco, [{"one_year_sp_monthly": "1"}])
        assert clean["aws_one_year_sp_monthly"] == "322.65"
        assert clean["savings_plan_available"] is True
        assert servers == [{"one_year_sp_monthly": "1"}]

    def test_money_is_always_decimal(self, provider: StaticProvider) -> None:
        result = compute_tco("400", report_for(provider, server()))
        for value in (
            result.current_monthly,
            result.aws_on_demand_monthly,
            result.aws_one_year_sp_monthly,
            result.saving_on_demand_monthly,
            result.saving_on_demand_annual,
        ):
            assert isinstance(value, Decimal)


class TestIncompleteEstates:
    def test_unsized_servers_are_excluded_and_counted(self, provider: StaticProvider) -> None:
        result = compute_tco(
            "400",
            report_for(provider, server(8, 32, 50, 50), server(512, 512, None, None, name="huge")),
        )
        assert result.aws_on_demand_monthly == Decimal("290.32")
        assert (result.servers_total, result.servers_priced, result.servers_unsized) == (2, 1, 1)
        assert result.is_complete is False

    def test_unpriced_servers_are_excluded_and_counted(self) -> None:
        provider = StaticProvider(windows=False)
        win = server(os="Microsoft Windows Server 2022", name="win")
        result = compute_tco("400", report_for(provider, server(8, 32, 50, 50), win))
        assert result.servers_unsized == 1
        assert result.is_complete is False

    def test_a_complete_estate(self, provider: StaticProvider) -> None:
        assert compute_tco("1", report_for(provider, server())).is_complete is True


class TestLowConfidenceIsCarriedThrough:
    def test_flagged_servers_are_counted_and_the_result_is_low_confidence(
        self, provider: StaticProvider
    ) -> None:
        report = report_for(
            provider, server(8, 32, 50, 50, name="a"), server(8, 32, None, None, name="b")
        )
        result = compute_tco("1000", report)
        assert result.servers_sized_on_allocated == 1
        assert result.low_confidence is True

    def test_the_share_of_cost_that_rests_on_allocated_sizing(
        self, provider: StaticProvider
    ) -> None:
        report = report_for(
            provider, server(8, 32, 50, 50, name="a"), server(8, 32, None, None, name="b")
        )
        a_only = compute_tco(0, report_for(provider, server(8, 32, 50, 50)))
        b_only = compute_tco(0, report_for(provider, server(8, 32, None, None)))
        total = compute_tco("1000", report)
        expected = (
            b_only.aws_on_demand_monthly
            / (a_only.aws_on_demand_monthly + b_only.aws_on_demand_monthly)
            * 100
        ).quantize(Decimal("0.01"))
        assert total.low_confidence_share_pct == expected
        assert Decimal("0") < total.low_confidence_share_pct < Decimal("100")

    def test_fully_measured_estates_have_no_low_confidence_share(
        self, provider: StaticProvider
    ) -> None:
        result = compute_tco("1000", report_for(provider, server()))
        assert result.low_confidence is False
        assert result.servers_sized_on_allocated == 0
        assert result.low_confidence_share_pct == Decimal("0.00")

    def test_an_unsized_flagged_server_still_counts_as_low_confidence(
        self, provider: StaticProvider
    ) -> None:
        result = compute_tco("1", report_for(provider, server(512, 512, None, None)))
        assert result.servers_sized_on_allocated == 1
        assert result.low_confidence is True


class TestCustomerPresentable:
    """CLAUDE.md rule 13: nothing derived from the test fixture may be shown to a customer."""

    def test_fixture_derived_figures_are_never_presentable(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "pricing_fixture.json"
        report = size_servers([server()], JsonPricingProvider.from_path(fixture))
        result = compute_tco("1000", report)
        assert result.pricing_source == "fixture"
        assert result.customer_presentable is False

    def test_unknown_sources_are_not_presentable_either(self, provider: StaticProvider) -> None:
        result = compute_tco("1000", report_for(provider, server()))
        assert result.pricing_source == "test-static"
        assert result.customer_presentable is False

    def test_a_duck_typed_stub_claiming_the_price_list_source_is_not_presentable(self) -> None:
        result = compute_tco("1000", report_for(StaticProvider(source="aws-price-list"), server()))
        assert result.pricing_source == "aws-price-list"
        assert result.customer_presentable is False

    def test_a_stub_that_sets_presentable_itself_is_still_not_presentable(self) -> None:
        stub = StaticProvider(source="aws-price-list")
        stub.presentable = True  # type: ignore[attr-defined]
        assert compute_tco("1000", report_for(stub, server())).customer_presentable is False


class TestCostValidation:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (0, "0.00"),
            (5, "5.00"),
            ("1234.5", "1234.50"),
            ("0.01", "0.01"),
            (Decimal("99.999"), "100.00"),
            (Decimal("0.005"), "0.01"),
            (MAX_MONTHLY_COST, f"{MAX_MONTHLY_COST}.00"),
        ],
    )
    def test_valid_costs(self, raw: Any, expected: str) -> None:
        assert parse_monthly_cost(raw) == Decimal(expected)

    @pytest.mark.parametrize(
        "raw",
        [
            -1,
            "-1",
            "-0.01",
            "+5",
            "1e3",
            "1_000",
            "1,000",
            " 5",
            "5 ",
            "",
            "abc",
            "5 USD",
            "$5",
            "NaN",
            "Infinity",
            "-Infinity",
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal("-5"),
            MAX_MONTHLY_COST + 1,
            "99999999999999999999999999",
            1e3,
            12.5,
            float("nan"),
            float("inf"),
            True,
            False,
            None,
            [],
            {},
            b"5",
            "٥",
            "５",
            "1.234567891234567891234567",
        ],
    )
    def test_invalid_costs_are_rejected(self, raw: Any) -> None:
        with pytest.raises(InvalidCostError):
            parse_monthly_cost(raw)

    def test_compute_tco_validates_the_cost(self, provider: StaticProvider) -> None:
        with pytest.raises(InvalidCostError):
            compute_tco(-5, report_for(provider, server()))

    def test_the_error_does_not_echo_the_input(self) -> None:
        with pytest.raises(InvalidCostError) as excinfo:
            parse_monthly_cost("SECRET-MARKER-123")
        assert "SECRET-MARKER-123" not in str(excinfo.value)


class TestScale:
    def test_a_large_estate_completes_quickly(self, provider: StaticProvider) -> None:
        import time

        servers = [
            server(
                vcpu=2 ** (n % 5),
                memory_gb=4 * (1 + n % 7),
                cpu=n % 100,
                memory=(n * 7) % 100,
                name=f"s{n}",
                os=LINUX,
            )
            for n in range(5000)
        ]
        started = time.perf_counter()
        result = compute_tco("5000000", report_for(provider, *servers))
        assert time.perf_counter() - started < 10
        assert result.servers_total == 5000
