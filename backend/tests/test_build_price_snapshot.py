"""The snapshot builder (a human-run script): its output must pass the production loader."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.price_snapshot import HASH_KEY, SnapshotRefusedError, parse_snapshot, seal

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_price_snapshot.py"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def builder() -> Any:
    spec = importlib.util.spec_from_file_location("build_price_snapshot", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_price_snapshot"] = module
    spec.loader.exec_module(module)
    return module


def product(name: str, os: str, usd: str, *, vcpu: str = "2", memory: str = "8 GiB", **extra: str):
    attributes = {
        "instanceType": name,
        "operatingSystem": os,
        "tenancy": "Shared",
        "preInstalledSw": "NA",
        "capacitystatus": "Used",
        "vcpu": vcpu,
        "memory": memory,
        "physicalProcessor": "SYNTHETIC",
        "regionCode": "ap-south-1",
        **extra,
    }
    return {
        "product": {"attributes": attributes},
        "version": "20261201000000",
        "terms": {"OnDemand": {"A": {"priceDimensions": {"B": {"pricePerUnit": {"USD": usd}}}}}},
    }


STORAGE = {
    "product": {"attributes": {"volumeApiName": "gp3", "usagetype": "APS3-EBS:VolumeUsage.gp3"}},
    "terms": {"OnDemand": {"A": {"priceDimensions": {"B": {"pricePerUnit": {"USD": "0.0912"}}}}}},
}


def build(
    builder: Any, products: list[dict[str, Any]], storage: list[dict[str, Any]] | None = None
):
    return builder.build_document(
        products, [STORAGE] if storage is None else storage, price_list_version="v1", now=NOW
    )


def test_output_passes_the_production_loader(builder: Any) -> None:
    document = build(
        builder,
        [
            product("m6i.large", "Linux", "0.1010"),
            product("m6i.large", "Windows", "0.2000"),
            product("c7g.large", "Linux", "0.07", physicalProcessor="AWS Graviton3"),
        ],
    )
    provider = parse_snapshot(json.loads(json.dumps(document)), now=NOW)
    assert provider.source == "aws-price-list"
    assert provider.storage_gb_month() == provider.storage_gb_month().__class__("0.0912")
    arm = [t for t in provider.instance_types() if t.name == "c7g.large"][0]
    assert arm.architecture.value == "arm64"
    assert HASH_KEY in document


def test_gaps_are_recorded_not_silent(builder: Any) -> None:
    document = build(
        builder,
        [
            product("m6i.large", "Linux", "0.1"),
            product("p4d.24xlarge", "Linux", "30"),  # unsupported family
            product("m6i.xlarge", "Windows", "0.4"),  # no Linux price
            product("r6i.large", "Linux", "0"),  # zero price
        ],
    )
    gaps = {g["item"]: g["reason"] for g in document["coverage_gaps"]}
    assert "p4d.24xlarge" in gaps and "m6i.xlarge" in gaps and "r6i.large" in gaps
    assert "savings_plan_rates" in gaps
    assert [t["name"] for t in document["instance_types"]] == ["m6i.large"]


def test_dedicated_spot_and_licensed_products_are_ignored(builder: Any) -> None:
    document = build(
        builder,
        [
            product("m6i.large", "Linux", "0.1"),
            product("m6i.xlarge", "Linux", "9", tenancy="Dedicated"),
            product("m6i.2xlarge", "Linux", "9", preInstalledSw="SQL Std"),
            product("m6i.4xlarge", "Linux", "9", capacitystatus="AllocatedCapacityReservation"),
            product("m6i.8xlarge", "Linux", "9", regionCode="us-east-1"),
        ],
    )
    assert [t["name"] for t in document["instance_types"]] == ["m6i.large"]


def test_nothing_is_written_when_prices_are_missing(builder: Any) -> None:
    with pytest.raises(SystemExit):
        build(builder, [product("m6i.large", "Linux", "0.1")], storage=[])
    with pytest.raises(SystemExit):
        build(builder, [])


def test_ambiguous_prices_are_not_guessed(builder: Any) -> None:
    ambiguous = product("m6i.large", "Linux", "0.1")
    ambiguous["terms"]["OnDemand"]["C"] = {
        "priceDimensions": {"D": {"pricePerUnit": {"USD": "0.2"}}}
    }
    document = build(builder, [ambiguous, product("m6i.xlarge", "Linux", "0.2", vcpu="4")])
    assert [t["name"] for t in document["instance_types"]] == ["m6i.xlarge"]


def test_builder_output_is_sealed_by_the_production_seal(builder: Any) -> None:
    document = build(builder, [product("m6i.large", "Linux", "0.1")])
    assert seal(document) == document


def test_script_holds_no_secret_or_account_id() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    import re

    assert not re.search(r"\b[0-9]{12}\b", text)
    assert "AKIA" not in text and "aws_secret" not in text.lower()


def test_pure_import_needs_no_boto3(builder: Any) -> None:
    with pytest.raises(SnapshotRefusedError):
        parse_snapshot({}, now=NOW)
