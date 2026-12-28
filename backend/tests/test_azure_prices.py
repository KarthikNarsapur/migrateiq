"""The reader of the Azure list price files. All prices here are invented."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.azure_prices import (
    FLAT_GROUPS,
    TIERED_GROUPS,
    AzurePrices,
    load_azure_prices,
    parse_azure_prices,
)
from migrateiq.core.price_snapshot import (
    HASH_KEY,
    MAX_SNAPSHOT_AGE,
    SCHEMA_VERSION,
    SnapshotRefusedError,
    parse_snapshot,
    seal,
)
from migrateiq.core.service_prices import parse_service_prices
from snapshot_helpers import NOW, sealed, stamp

HOT = [[0, "0.02"], [51200, "0.019"], [512000, "0.018"]]


def document(**overrides: Any) -> dict[str, Any]:
    """A sealed file. `overrides` replace top-level values."""
    prices: dict[str, Any] = {name: {} for name in (*FLAT_GROUPS, *TIERED_GROUPS)}
    prices["vm_linux"] = {"standard_d4s_v5": "0.2"}
    prices["vm_windows"] = {"standard_d4s_v5": "0.4"}
    prices["disk"] = {"p10 lrs": "20"}
    prices["blob"] = {"hot lrs": HOT, "cool lrs": [[0, "0.01"]]}
    raw = {
        "schema_version": SCHEMA_VERSION,
        "source": "azure-retail-prices",
        "generated_at": stamp(NOW - timedelta(days=1)),
        "price_list_version": "TEST-SYNTHETIC-1",
        "coverage_gaps": [{"item": "disk p20 lrs", "reason": "several prices"}],
        "region": "centralindia",
        "currency": "USD",
        "prices": prices,
    }
    return seal(copy.deepcopy({**raw, **overrides}))


def with_group(name: str, value: object) -> dict[str, Any]:
    return document(prices={**document()["prices"], name: value})


def refused(raw: object) -> None:
    with pytest.raises(SnapshotRefusedError):
        parse_azure_prices(raw, now=NOW)


def test_a_valid_file_is_read(tmp_path: Path) -> None:
    path = tmp_path / "centralindia.json"
    path.write_text(json.dumps(document()), encoding="ascii")
    prices = load_azure_prices(path, now=NOW)
    assert prices.source == "azure-retail-prices"
    assert prices.region == "centralindia"
    assert prices.price("vm_linux", "standard_d4s_v5") == Decimal("0.2")
    assert prices.price("vm_windows", "standard_d4s_v5") == Decimal("0.4")
    assert prices.coverage_gaps() == (("disk p20 lrs", "several prices"),)


def test_a_missing_price_is_none() -> None:
    prices = parse_azure_prices(document(), now=NOW)
    assert prices.price("vm_linux", "standard_d8s_v5") is None
    assert prices.price("sql", "database gp") is None
    assert prices.stored("blob", "hot zrs", Decimal(1)) is None
    assert prices.stored("lake", "hot lrs", Decimal(0)) is None


@pytest.mark.parametrize(
    ("gigabytes", "cost"),
    [
        ("0", "0"),
        ("0.5", "0.01"),
        ("51200", "1024"),
        ("51201", "1024.019"),
        ("512000", "9779.2"),  # 1024 + 460800 * 0.019
        ("512100", "9781"),
    ],
)
def test_each_step_has_its_own_price(gigabytes: str, cost: str) -> None:
    prices = parse_azure_prices(document(), now=NOW)
    assert prices.stored("blob", "hot lrs", Decimal(gigabytes)) == Decimal(cost)


def test_a_price_without_steps_is_for_any_size() -> None:
    prices = parse_azure_prices(document(), now=NOW)
    assert prices.stored("blob", "cool lrs", Decimal(1_000_000)) == Decimal(10_000)


def test_a_changed_file_or_a_wrong_hash_is_refused() -> None:
    changed = document()
    changed["prices"]["disk"]["p10 lrs"] = "1"
    with pytest.raises(SnapshotRefusedError, match="hash mismatch"):
        parse_azure_prices(changed, now=NOW)
    refused({**document(), HASH_KEY: "0" * 64})
    refused({key: value for key, value in document().items() if key != HASH_KEY})


@pytest.mark.parametrize("source", ["aws-price-list", "fixture", "", None])
def test_another_source_is_refused(source: object) -> None:
    refused(document(source=source))


def test_an_aws_file_is_not_an_azure_file_and_the_other_way_round() -> None:
    refused(sealed())
    refused(sealed(source="azure-retail-prices"))
    for parse in (parse_snapshot, parse_service_prices):
        for source in ("azure-retail-prices", "aws-price-list"):
            with pytest.raises(SnapshotRefusedError):
                parse(document(source=source), now=NOW)


def test_the_age_is_checked() -> None:
    edge = NOW - MAX_SNAPSHOT_AGE
    parse_azure_prices(document(generated_at=stamp(edge)), now=NOW)
    for moment in (edge - timedelta(seconds=1), NOW + timedelta(hours=1)):
        with pytest.raises(SnapshotRefusedError, match="stale"):
            parse_azure_prices(document(generated_at=stamp(moment)), now=NOW)


@pytest.mark.parametrize(
    "price",
    ["0", "0.000", "-1", "1e3", "", " 1", "1.", ".5", "NaN", "0.0000000001", "12345678", 1, None],
)
def test_a_zero_or_malformed_price_is_refused(price: object) -> None:
    refused(with_group("disk", {"p10 lrs": price}))
    refused(with_group("blob", {"hot lrs": [[0, price]]}))


@pytest.mark.parametrize(
    "steps",
    [
        [],
        "0.02",
        {"0": "0.02"},
        [[0]],
        [[0, "0.02", "0.01"]],
        [["0", "0.02"]],
        [[False, "0.02"]],
        [[0.0, "0.02"]],
        HOT[1:],  # no first step
        HOT[:2],  # no last step
        [HOT[0], HOT[2]],  # a gap
        [HOT[1], HOT[0], HOT[2]],
        [HOT[0], *HOT],
        [*HOT, [1_000_000, "0.01"]],
    ],
)
def test_a_table_with_a_missing_or_bad_step_is_refused(steps: object) -> None:
    refused(with_group("blob", {"hot lrs": steps}))


def test_the_groups_must_be_exactly_the_known_ones() -> None:
    refused(with_group("vm_other", {}))
    prices = document()["prices"]
    del prices["lake"]
    refused(document(prices=prices))
    prices_of = parse_azure_prices(document(), now=NOW)
    with pytest.raises(KeyError):
        prices_of.price("vm_other", "standard_d4s_v5")


@pytest.mark.parametrize(
    "overrides",
    [
        {"currency": "EUR"},
        {"region": "Central India"},
        {"region": "../centralindia"},
        {"region": None},
        {"prices": []},
        {"schema_version": 2},
        {"extra": 1},
    ],
)
def test_a_malformed_file_is_refused(overrides: dict[str, Any]) -> None:
    refused(document(**overrides))


@pytest.mark.parametrize("key", ["", "P10 LRS", "p10\n", "=p10", "é", "a" * 81])
def test_a_malformed_key_is_refused(key: str) -> None:
    refused(with_group("disk", {key: "1"}))


def test_a_group_that_is_too_large_or_no_table_is_refused() -> None:
    refused(with_group("disk", {f"p{n}": "1" for n in range(10_001)}))
    refused(with_group("disk", ["1"]))


def test_only_the_loader_makes_prices() -> None:
    with pytest.raises(TypeError):
        AzurePrices(object(), region="centralindia")
    with pytest.raises(TypeError):

        class Sub(AzurePrices):
            pass
