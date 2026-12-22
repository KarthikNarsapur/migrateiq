"""The snapshot provider is the only route to a presentable result (CLAUDE.md rule 13)."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.price_snapshot import (
    HASH_KEY,
    MAX_SNAPSHOT_AGE,
    SnapshotPricingProvider,
    SnapshotRefusedError,
    content_hash,
    load_snapshot,
    parse_snapshot,
    seal,
)
from migrateiq.core.pricing import (
    JsonPricingProvider,
    OsFamily,
    PricingProvider,
)
from migrateiq.core.sizing import size_servers
from migrateiq.core.tco import compute_tco
from snapshot_helpers import NOW, sealed, stamp, unsealed
from test_sizing import server

FIXTURE = Path(__file__).parent / "fixtures" / "pricing_fixture.json"
SRC = Path(__file__).resolve().parents[1] / "src"


def _write(tmp_path: Path, document: object) -> Path:
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _realtime_fresh() -> dict[str, Any]:
    return seal(unsealed(datetime.now(UTC) - timedelta(days=1)))


class TestValidSnapshot:
    def test_loads_and_satisfies_the_provider_protocol(self, tmp_path: Path) -> None:
        provider = load_snapshot(_write(tmp_path, sealed()), now=NOW)
        assert isinstance(provider, PricingProvider)
        assert provider.source == "aws-price-list"
        assert provider.region == "ap-south-1"
        assert provider.storage_gb_month() == Decimal("0.5")
        price = provider.instance_price("m.large", OsFamily.LINUX)
        assert price is not None and price.on_demand_hourly == Decimal("0.11")

    def test_unpriced_instance_and_os_return_none(self) -> None:
        provider = parse_snapshot(sealed(), now=NOW)
        assert provider.instance_price("nope.large", OsFamily.LINUX) is None
        assert provider.instance_price("c.large", OsFamily.WINDOWS) is None

    def test_coverage_gaps_are_exposed(self) -> None:
        provider = parse_snapshot(sealed(), now=NOW)
        assert provider.coverage_gaps() == (("x.test", "SYNTHETIC TEST GAP"),)

    def test_tco_from_a_valid_snapshot_is_presentable(self) -> None:
        provider = parse_snapshot(_realtime_fresh())
        assert provider.presentable is True
        result = compute_tco("1000", size_servers([server(2, 4)], provider))
        assert result.pricing_source == "aws-price-list"
        assert result.customer_presentable is True


class TestHash:
    def test_hash_is_over_canonical_content_not_formatting(self) -> None:
        document = sealed()
        reordered = dict(reversed(list(document.items())))
        assert content_hash(reordered) == document[HASH_KEY]

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda d: d["instance_types"][0]["prices"]["linux"].update(on_demand_hourly="0.01"),
            lambda d: d.update(storage_gp3_gb_month="0.01"),
            lambda d: d.update(generated_at=stamp(NOW)),
            lambda d: d.update(region="us-east-1"),
            lambda d: d["coverage_gaps"].clear(),
            lambda d: d["instance_types"].pop(),
        ],
    )
    def test_any_edit_after_sealing_is_refused(self, mutate: Any) -> None:
        document = sealed()
        mutate(document)
        with pytest.raises(SnapshotRefusedError, match="hash mismatch"):
            parse_snapshot(document, now=NOW)

    @pytest.mark.parametrize("value", [None, 5, "", "abc", "G" * 64, "A" * 64, "0" * 64])
    def test_bad_or_wrong_hash_is_refused(self, value: object) -> None:
        document = sealed()
        document[HASH_KEY] = value
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(document, now=NOW)

    def test_missing_hash_is_refused(self) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(unsealed(), now=NOW)


class TestAge:
    def test_stale_snapshot_is_refused(self) -> None:
        old = NOW - MAX_SNAPSHOT_AGE - timedelta(seconds=1)
        document = seal({**unsealed(), "generated_at": stamp(old)})
        with pytest.raises(SnapshotRefusedError, match="stale"):
            parse_snapshot(document, now=NOW)

    def test_snapshot_at_the_limit_is_accepted(self) -> None:
        edge = NOW - MAX_SNAPSHOT_AGE
        parse_snapshot(seal({**unsealed(), "generated_at": stamp(edge)}), now=NOW)

    def test_future_dated_snapshot_is_refused(self) -> None:
        future = NOW + timedelta(hours=1)
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(seal({**unsealed(), "generated_at": stamp(future)}), now=NOW)

    def test_a_loaded_provider_goes_stale_later(self) -> None:
        provider = parse_snapshot(sealed(), now=NOW)
        provider.assert_fresh(NOW)
        with pytest.raises(SnapshotRefusedError, match="stale"):
            provider.assert_fresh(NOW + MAX_SNAPSHOT_AGE + timedelta(days=2))

    def test_naive_clock_is_refused(self) -> None:
        provider = parse_snapshot(sealed(), now=NOW)
        with pytest.raises(SnapshotRefusedError):
            provider.assert_fresh(datetime(2026, 12, 17))  # noqa: DTZ001

    @pytest.mark.parametrize("value", ["2026-12-16", "2026-12-16T00:00:00+00:00", 5, None, "x"])
    def test_malformed_timestamp_is_refused(self, value: object) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(seal({**unsealed(), "generated_at": value}), now=NOW)


class TestPresentableGating:
    """Only a snapshot with the real source and a valid hash made by `seal` can load at all."""

    def test_fixture_provider_can_never_report_the_real_source(self) -> None:
        provider = JsonPricingProvider.from_path(FIXTURE)
        assert provider.source == "fixture"
        with pytest.raises(AttributeError):
            provider.source = "aws-price-list"  # type: ignore[misc]
        with pytest.raises(AttributeError):
            provider.__dict__  # noqa: B018 - slots: no instance dict to smuggle a source into

    def test_fixture_provider_cannot_be_subclassed_to_change_source(self) -> None:
        with pytest.raises(TypeError):

            class Sneaky(JsonPricingProvider):  # noqa: B903
                source = "aws-price-list"

    def test_snapshot_provider_cannot_be_subclassed_or_built_directly(self) -> None:
        with pytest.raises(TypeError):

            class Sub(SnapshotPricingProvider):
                pass

        with pytest.raises(TypeError):
            SnapshotPricingProvider(object(), region="ap-south-1")

    def test_fixture_tco_is_not_presentable(self) -> None:
        report = size_servers([server()], JsonPricingProvider.from_path(FIXTURE))
        assert compute_tco("1000", report).customer_presentable is False

    def test_fixture_data_relabelled_as_a_snapshot_is_refused_without_a_valid_hash(self) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        document = {
            "schema_version": 1,
            "source": "aws-price-list",
            "generated_at": stamp(NOW),
            "price_list_version": "x",
            "coverage_gaps": [],
            **{k: v for k, v in fixture.items() if k != "notice"},
        }
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(document, now=NOW)  # no hash
        document[HASH_KEY] = "0" * 64
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(document, now=NOW)  # wrong hash

    def test_fixture_notice_key_is_not_allowed_in_a_snapshot(self) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        document = seal(
            {
                "schema_version": 1,
                "source": "aws-price-list",
                "generated_at": stamp(NOW),
                "price_list_version": "x",
                "coverage_gaps": [],
                **fixture,
            }
        )
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(document, now=NOW)

    @pytest.mark.parametrize("source", ["fixture", "test-static", "AWS-PRICE-LIST", "", None, 1])
    def test_a_sealed_snapshot_with_any_other_source_is_refused(self, source: object) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(sealed(source=source), now=NOW)

    def test_no_sealed_real_source_snapshot_is_committed_under_src_or_fixtures(self) -> None:
        # Only the real files that the build scripts write may exist; no test data may look real.
        core = SRC / "migrateiq" / "core"
        allowed = {core / "price_snapshots", core / "service_prices"}
        roots = [SRC, Path(__file__).parent]
        for root in roots:
            for path in root.rglob("*.json"):
                if path.parent in allowed:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                assert "aws-price-list" not in text, path


class TestMalformed:
    @pytest.mark.parametrize("document", [None, [], "x", 5, {}, {"source": "aws-price-list"}])
    def test_wrong_shape_is_refused(self, document: object) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(document, now=NOW)

    def test_unknown_top_level_key_is_refused_even_when_sealed(self) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(seal({**unsealed(), "extra": 1}), now=NOW)

    def test_missing_key_is_refused_even_when_sealed(self) -> None:
        document = unsealed()
        del document["coverage_gaps"]
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(seal(document), now=NOW)

    @pytest.mark.parametrize("version", [0, 2, True, "1", None])
    def test_schema_version_must_match(self, version: object) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(sealed(schema_version=version), now=NOW)

    def test_instance_with_no_linux_price_is_refused(self) -> None:
        document = unsealed()
        document["instance_types"][1]["prices"] = {"windows": {"on_demand_hourly": "0.2"}}
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(seal(document), now=NOW)

    @pytest.mark.parametrize("price", ["0", "0.0", "-1", "1e3", 1, None, ""])
    def test_zero_or_malformed_price_is_refused(self, price: object) -> None:
        document = unsealed()
        document["instance_types"][0]["prices"]["linux"]["on_demand_hourly"] = price
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(seal(document), now=NOW)

    def test_zero_storage_price_is_refused(self) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(sealed(storage_gp3_gb_month="0"), now=NOW)

    def test_no_instances_is_refused(self) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(sealed(instance_types=[]), now=NOW)

    @pytest.mark.parametrize(
        "gaps",
        [
            "x",
            [{"item": "a"}],
            [{"item": "a", "reason": "b", "extra": "c"}],
            [{"item": "a<script>", "reason": "b"}],
            [{"item": 1, "reason": "b"}],
            ["a"],
        ],
    )
    def test_malformed_gaps_are_refused(self, gaps: object) -> None:
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(sealed(coverage_gaps=gaps), now=NOW)

    def test_nan_cannot_be_sealed_or_loaded(self) -> None:
        document = unsealed()
        document["instance_types"][0]["memory_gb"] = float("nan")
        with pytest.raises(ValueError):
            seal(document)

    def test_errors_are_generic_and_leak_no_content(self) -> None:
        document = sealed()
        document["instance_types"][0]["name"] = "SECRET-NAME"
        with pytest.raises(SnapshotRefusedError) as info:
            parse_snapshot(document, now=NOW)
        assert "SECRET-NAME" not in str(info.value)


class TestLoadFile:
    def test_missing_file_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(SnapshotRefusedError, match="missing"):
            load_snapshot(tmp_path / "absent.json", now=NOW)

    @pytest.mark.parametrize("text", ["", "{", "[1,2]", "null", "\x00", "NaN"])
    def test_garbage_file_is_refused(self, tmp_path: Path, text: str) -> None:
        path = tmp_path / "s.json"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(SnapshotRefusedError):
            load_snapshot(path, now=NOW)

    def test_oversize_file_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "big.json"
        path.write_text(" " * 5_000_001, encoding="utf-8")
        with pytest.raises(SnapshotRefusedError):
            load_snapshot(path, now=NOW)

    def test_directory_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(SnapshotRefusedError):
            load_snapshot(tmp_path, now=NOW)

    def test_loading_does_not_mutate_inputs(self) -> None:
        document = sealed()
        before = copy.deepcopy(document)
        parse_snapshot(document, now=NOW)
        assert document == before


class TestPresentableProperty:
    def test_a_snapshot_that_expires_stops_being_presentable(self) -> None:
        old = datetime.now(UTC) - MAX_SNAPSHOT_AGE + timedelta(seconds=1)
        provider = parse_snapshot(seal(unsealed(old)))
        assert provider.presentable is True
        import time

        time.sleep(1.2)
        assert provider.presentable is False

    def test_the_fixture_provider_is_never_presentable_and_cannot_say_otherwise(self) -> None:
        provider = JsonPricingProvider.from_path(FIXTURE)
        assert provider.presentable is False
        with pytest.raises(AttributeError):
            provider.presentable = True  # type: ignore[misc]
        with pytest.raises(TypeError):

            class Sneaky(JsonPricingProvider):
                presentable = True


class TestDeepNesting:
    def test_deeply_nested_json_is_a_generic_refusal(self, tmp_path: Path) -> None:
        path = tmp_path / "deep.json"
        path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
        with pytest.raises(SnapshotRefusedError):
            load_snapshot(path, now=NOW)

    def test_deeply_nested_document_is_a_generic_refusal(self) -> None:
        deep: Any = []
        for _ in range(50_000):
            deep = [deep]
        document = sealed()
        document["coverage_gaps"] = deep
        with pytest.raises(SnapshotRefusedError):
            parse_snapshot(document, now=NOW)
