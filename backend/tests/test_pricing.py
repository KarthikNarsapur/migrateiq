from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.pricing import (
    Architecture,
    Category,
    JsonPricingProvider,
    OsFamily,
    PricingDataError,
    PricingProvider,
)

FIXTURE = Path(__file__).parent / "fixtures" / "pricing_fixture.json"


def _valid() -> dict[str, Any]:
    return {
        "notice": "SYNTHETIC TEST DATA",
        "region": "ap-south-1",
        "currency": "USD",
        "storage_gp3_gb_month": "0.0900",
        "instance_types": [
            {
                "name": "m.large",
                "family": "m",
                "category": "general",
                "architecture": "x86_64",
                "vcpu": 2,
                "memory_gb": 8,
                "prices": {
                    "linux": {"on_demand_hourly": "0.1", "savings_plan_1yr_hourly": "0.07"},
                    "windows": {"on_demand_hourly": "0.2"},
                },
            }
        ],
    }


class TestTheBundledFixture:
    def test_it_loads_and_is_labelled_synthetic(self) -> None:
        provider = JsonPricingProvider.from_path(FIXTURE)
        assert provider.source == "fixture"
        assert provider.region == "ap-south-1"
        assert provider.storage_gb_month() == Decimal("0.0900")
        raw = json.loads(FIXTURE.read_text())
        assert "SYNTHETIC" in raw["notice"]
        assert "NOT AWS prices" in raw["notice"]

    def test_it_covers_every_category_and_both_architectures(self) -> None:
        types = JsonPricingProvider.from_path(FIXTURE).instance_types()
        assert {t.category for t in types} == set(Category)
        assert {t.architecture for t in types} == set(Architecture)
        assert len({t.name for t in types}) == len(types)

    def test_lookups(self) -> None:
        provider = JsonPricingProvider.from_path(FIXTURE)
        linux = provider.instance_price("m7i.large", OsFamily.LINUX)
        windows = provider.instance_price("m7i.large", OsFamily.WINDOWS)
        assert linux is not None
        assert windows is not None
        assert windows.on_demand_hourly > linux.on_demand_hourly
        assert linux.savings_plan_1yr_hourly is not None
        assert linux.savings_plan_1yr_hourly < linux.on_demand_hourly
        assert provider.instance_price("nope.large", OsFamily.LINUX) is None

    def test_graviton_has_no_windows_price(self) -> None:
        provider = JsonPricingProvider.from_path(FIXTURE)
        assert provider.instance_price("m7g.large", OsFamily.WINDOWS) is None

    def test_it_satisfies_the_provider_interface(self) -> None:
        assert isinstance(JsonPricingProvider.from_path(FIXTURE), PricingProvider)

    def test_the_fixture_is_not_a_production_source(self) -> None:
        # Rule 13 in CLAUDE.md: fixture figures must never reach a customer.
        assert JsonPricingProvider.from_path(FIXTURE).source != "aws-price-list"


class TestValidation:
    def test_a_minimal_valid_document(self) -> None:
        provider = JsonPricingProvider.from_mapping(_valid())
        assert [t.name for t in provider.instance_types()] == ["m.large"]
        price = provider.instance_price("m.large", OsFamily.WINDOWS)
        assert price is not None
        assert price.savings_plan_1yr_hourly is None

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda d: d.pop("region"),
            lambda d: d.pop("instance_types"),
            lambda d: d.pop("storage_gp3_gb_month"),
            lambda d: d.update(currency="EUR"),
            lambda d: d.update(unknown_key=1),
            lambda d: d.update(storage_gp3_gb_month="-0.1"),
            lambda d: d.update(storage_gp3_gb_month="abc"),
            lambda d: d.update(instance_types=[]),
            lambda d: d.update(instance_types="x"),
            lambda d: d["instance_types"][0].pop("vcpu"),
            lambda d: d["instance_types"][0].update(vcpu=0),
            lambda d: d["instance_types"][0].update(vcpu=True),
            lambda d: d["instance_types"][0].update(vcpu=2.5),
            lambda d: d["instance_types"][0].update(memory_gb=0),
            lambda d: d["instance_types"][0].update(category="gpu"),
            lambda d: d["instance_types"][0].update(architecture="riscv"),
            lambda d: d["instance_types"][0].update(name=""),
            lambda d: d["instance_types"][0].update(name="has space"),
            lambda d: d["instance_types"][0].update(extra="x"),
            lambda d: d["instance_types"].append(copy.deepcopy(d["instance_types"][0])),
            lambda d: d["instance_types"][0]["prices"].update(solaris={"on_demand_hourly": "1"}),
            lambda d: d["instance_types"][0]["prices"].clear(),
            lambda d: d["instance_types"][0]["prices"]["linux"].update(on_demand_hourly="-1"),
            lambda d: d["instance_types"][0]["prices"]["linux"].update(on_demand_hourly=0.1),
            lambda d: d["instance_types"][0]["prices"]["linux"].update(on_demand_hourly="NaN"),
            lambda d: d["instance_types"][0]["prices"]["linux"].update(on_demand_hourly="Infinity"),
            lambda d: d["instance_types"][0]["prices"]["linux"].update(
                savings_plan_1yr_hourly="0.5"
            ),
            lambda d: d["instance_types"][0]["prices"]["linux"].pop("on_demand_hourly"),
            lambda d: d["instance_types"][0]["prices"]["linux"].update(unknown="1"),
        ],
    )
    def test_invalid_documents_are_rejected(self, mutate: Any) -> None:
        document = _valid()
        mutate(document)
        with pytest.raises(PricingDataError):
            JsonPricingProvider.from_mapping(document)

    def test_a_non_mapping_is_rejected(self) -> None:
        for value in (None, [], "x", 1):
            with pytest.raises(PricingDataError):
                JsonPricingProvider.from_mapping(value)  # type: ignore[arg-type]

    def test_invalid_json_and_missing_files(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        with pytest.raises(PricingDataError):
            JsonPricingProvider.from_path(bad)
        with pytest.raises(PricingDataError):
            JsonPricingProvider.from_path(tmp_path / "missing.json")
