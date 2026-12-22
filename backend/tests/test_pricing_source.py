"""Deployed pricing selection: real snapshot when valid, 503 otherwise (CLAUDE.md rule 13)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core.price_snapshot import load_snapshot, seal
from migrateiq.core.regions import LEGACY_REGION, REGION_NAMES, region_label
from migrateiq.services import pricing_source
from snapshot_helpers import stamp, unsealed


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing_source, "_cached", {})


def _use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, document: object) -> None:
    path = tmp_path / "ap-south-1.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path)


def _fresh(**overrides: object) -> dict[str, object]:
    document = unsealed(datetime.now(UTC) - timedelta(days=1))
    document.update(overrides)
    return seal(document)


def test_valid_snapshot_gives_the_real_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use(monkeypatch, tmp_path, _fresh())
    provider = pricing_source.get_pricing_provider("ap-south-1")
    assert provider.source == "aws-price-list"
    assert pricing_source.get_pricing_provider("ap-south-1") is provider  # cached


@pytest.mark.parametrize("case", ["tampered", "stale", "malformed", "missing"])
def test_bad_snapshot_means_503(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str) -> None:
    if case == "tampered":
        document = _fresh()
        document["storage_gp3_gb_month"] = "0.0001"
        _use(monkeypatch, tmp_path, document)
    elif case == "stale":
        old = datetime.now(UTC) - timedelta(days=90)
        _use(monkeypatch, tmp_path, seal({**unsealed(old), "generated_at": stamp(old)}))
    elif case == "malformed":
        _use(monkeypatch, tmp_path, ["not", "a", "snapshot"])
    else:
        monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path / "absent")
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider("ap-south-1")


def test_cached_provider_is_rechecked_for_age(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use(monkeypatch, tmp_path, _fresh())
    provider = pricing_source.get_pricing_provider("ap-south-1")

    class _Later(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return datetime.now(UTC) + timedelta(days=60)

    monkeypatch.setattr(pricing_source, "datetime", _Later)
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider("ap-south-1")
    assert provider is not None
    assert pricing_source._cached == {}


# -- One snapshot per Region ------------------------------------------------------------------


def _put(directory: Path, region: str, **overrides: object) -> None:
    text = json.dumps(_fresh(**{"region": region, **overrides}))
    (directory / f"{region}.json").write_text(text, encoding="utf-8")


def test_only_the_region_asked_for_is_read_and_each_is_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for region, price in (("ap-south-1", "0.5"), ("us-east-1", "0.25"), ("eu-west-1", "0.75")):
        _put(tmp_path, region, storage_gp3_gb_month=price)
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path)
    read: list[str] = []

    def spy(path: Path, **kwargs: object) -> object:
        read.append(path.name)
        return load_snapshot(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pricing_source, "load_snapshot", spy)
    first = pricing_source.get_pricing_provider("us-east-1")
    assert (first.region, str(first.storage_gb_month())) == ("us-east-1", "0.25")
    assert pricing_source.get_pricing_provider("us-east-1") is first
    assert read == ["us-east-1.json"]
    other = pricing_source.get_pricing_provider("ap-south-1")
    assert (other.region, str(other.storage_gb_month())) == ("ap-south-1", "0.5")
    assert read == ["us-east-1.json", "ap-south-1.json"]
    assert pricing_source.get_pricing_provider("us-east-1") is first


def test_a_file_that_holds_another_regions_prices_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "us-east-1.json").write_text(json.dumps(_fresh()), encoding="utf-8")  # Mumbai's
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path)
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider("us-east-1")


def test_a_refused_region_does_not_take_the_others_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _put(tmp_path, "ap-south-1")
    _put(tmp_path, "us-east-1", generated_at=stamp(datetime.now(UTC) - timedelta(days=90)))
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path)
    good = pricing_source.get_pricing_provider("ap-south-1")
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider("us-east-1")
    assert pricing_source.get_pricing_provider("ap-south-1") is good


def test_only_named_regions_with_a_file_are_available(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ap-south-1.json", "zz-nowhere-1.json", "notes.json", "us-east-1.txt"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path)
    assert pricing_source.available_regions() == {"ap-south-1"}


@pytest.mark.parametrize("region", ["", "../ap-south-1", "AP-SOUTH-1", "/etc/passwd"])
def test_an_unchecked_region_never_reaches_the_file_system(
    monkeypatch: pytest.MonkeyPatch, region: str
) -> None:
    def must_not_load(*_: object, **__: object) -> None:
        raise AssertionError("no file may be opened")

    monkeypatch.setattr(pricing_source, "load_snapshot", must_not_load)
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider(region)


def test_no_snapshot_at_all_is_a_503_and_raises_the_alarm_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
) -> None:
    monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path / "absent")
    with pytest.raises(ServiceUnavailableError):
        pricing_source.available_regions()
    assert [r["message"] for r in log_capture.records] == ["price_snapshot_refused"]


def test_the_names_the_snapshots_and_the_frontend_list_are_the_same_regions() -> None:
    assert pricing_source.available_regions() == REGION_NAMES.keys()
    assert LEGACY_REGION in REGION_NAMES
    source = Path(__file__).resolve().parents[2] / "frontend" / "src" / "regions.ts"
    listed = re.findall(
        r'\{ code: "([^"]+)", name: "([^"]+)" \}', source.read_text(encoding="utf-8")
    )
    assert len(listed) == len(REGION_NAMES)
    assert dict(listed) == dict(REGION_NAMES)


def test_every_committed_snapshot_is_valid_and_for_the_region_in_its_name() -> None:
    files = sorted(pricing_source.SNAPSHOT_DIR.iterdir())
    assert [f.name for f in files] == [f"{r}.json" for r in sorted(REGION_NAMES)]
    for file in files:
        generated = json.loads(file.read_text(encoding="utf-8"))["generated_at"]
        provider = load_snapshot(file, now=datetime.fromisoformat(generated) + timedelta(days=1))
        assert provider.region == file.stem
        assert provider.source == "aws-price-list"


def test_the_label_has_the_name_and_the_code() -> None:
    assert region_label("ap-south-1") == "Asia Pacific (Mumbai), ap-south-1"
    assert region_label("zz-nowhere-1") == "zz-nowhere-1"
