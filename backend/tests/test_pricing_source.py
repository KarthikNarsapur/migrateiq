"""Deployed pricing selection: real snapshot when valid, 503 otherwise (CLAUDE.md rule 13)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core.price_snapshot import seal
from migrateiq.services import pricing_source
from snapshot_helpers import stamp, unsealed


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing_source, "_cached", None)


def _use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, document: object) -> None:
    path = tmp_path / "price_snapshot.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(pricing_source, "SNAPSHOT_PATH", path)


def _fresh(**overrides: object) -> dict[str, object]:
    document = unsealed(datetime.now(UTC) - timedelta(days=1))
    document.update(overrides)
    return seal(document)


def test_no_snapshot_in_the_package_means_503() -> None:
    # The real snapshot is added by a human; until then (or if removed) pricing is unavailable.
    if pricing_source.SNAPSHOT_PATH.exists():
        pytest.skip("a real snapshot is committed")
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider()


def test_valid_snapshot_gives_the_real_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use(monkeypatch, tmp_path, _fresh())
    provider = pricing_source.get_pricing_provider()
    assert provider.source == "aws-price-list"
    assert pricing_source.get_pricing_provider() is provider  # cached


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
        monkeypatch.setattr(pricing_source, "SNAPSHOT_PATH", tmp_path / "absent.json")
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider()


def test_cached_provider_is_rechecked_for_age(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use(monkeypatch, tmp_path, _fresh())
    provider = pricing_source.get_pricing_provider()

    class _Later(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return datetime.now(UTC) + timedelta(days=60)

    monkeypatch.setattr(pricing_source, "datetime", _Later)
    with pytest.raises(ServiceUnavailableError):
        pricing_source.get_pricing_provider()
    assert provider is not None
    assert pricing_source._cached is None
