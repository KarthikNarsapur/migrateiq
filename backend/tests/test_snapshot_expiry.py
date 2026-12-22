"""Warning before the price snapshot is refused (FTR gap G-PRC-3).

`days_until_refusal` is pure; `get_pricing_provider` logs `price_snapshot_expiring` while the
snapshot is within EXPIRY_WARNING_DAYS of MAX_SNAPSHOT_AGE, and `price_snapshot_refused` once it
is refused. A metric filter in infra/modules/alarms alarms on each.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core.price_snapshot import (
    EXPIRY_WARNING_DAYS,
    MAX_SNAPSHOT_AGE,
    days_until_refusal,
    parse_snapshot,
    seal,
)
from migrateiq.services import pricing_source
from snapshot_helpers import NOW, unsealed

DAY = timedelta(days=1)


class TestDaysUntilRefusal:
    def test_a_new_snapshot_has_the_full_age_left(self) -> None:
        assert days_until_refusal(NOW, NOW) == MAX_SNAPSHOT_AGE // DAY

    def test_partial_days_round_down(self) -> None:
        generated = NOW - (MAX_SNAPSHOT_AGE - DAY * 7) - timedelta(hours=1)
        assert days_until_refusal(generated, NOW) == 6

    def test_exactly_at_the_maximum_age_is_zero_and_still_accepted(self) -> None:
        generated = NOW - MAX_SNAPSHOT_AGE
        assert days_until_refusal(generated, NOW) == 0
        parse_snapshot(seal(unsealed(generated)), now=NOW)  # not refused

    def test_past_the_maximum_age_is_negative(self) -> None:
        generated = NOW - MAX_SNAPSHOT_AGE - timedelta(seconds=1)
        assert days_until_refusal(generated, NOW) == -1
        assert days_until_refusal(NOW - DAY * 90, NOW) == -55

    @pytest.mark.parametrize("naive", ["generated", "now"])
    def test_naive_datetimes_are_refused(self, naive: str) -> None:
        bare = NOW.replace(tzinfo=None)
        with pytest.raises(ValueError):
            if naive == "generated":
                days_until_refusal(bare, NOW)
            else:
                days_until_refusal(NOW, bare)

    def test_the_provider_reports_its_own_days_left(self) -> None:
        provider = parse_snapshot(seal(unsealed(NOW - DAY * 30)), now=NOW)
        assert provider.days_until_refusal(NOW) == 5

    def test_the_warning_threshold_is_a_week(self) -> None:
        assert EXPIRY_WARNING_DAYS == 7
        assert timedelta(days=EXPIRY_WARNING_DAYS) < MAX_SNAPSHOT_AGE


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing_source, "_cached", {})


def _use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, age: timedelta) -> None:
    path = tmp_path / "ap-south-1.json"
    document = seal(unsealed(datetime.now(UTC) - age))
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path)


def _events(log_capture: Any, name: str) -> list[dict[str, Any]]:
    return [r for r in log_capture.records if r["message"] == name]


class TestLoggedEvents:
    def test_the_event_names_are_stable(self) -> None:
        # The alarm metric filters match these strings exactly.
        assert pricing_source.EXPIRING_EVENT == "price_snapshot_expiring"
        assert pricing_source.REFUSED_EVENT == "price_snapshot_refused"

    def test_a_fresh_snapshot_logs_no_warning(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        _use(monkeypatch, tmp_path, DAY * 2)
        pricing_source.get_pricing_provider("ap-south-1")
        assert log_capture.records == []

    def test_one_day_before_the_window_logs_no_warning(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        # days_left is EXPIRY_WARNING_DAYS + 1 (minus a few seconds of test runtime: rounds down
        # to EXPIRY_WARNING_DAYS, so leave an hour of margin).
        age = MAX_SNAPSHOT_AGE - DAY * (EXPIRY_WARNING_DAYS + 1) - timedelta(hours=1)
        _use(monkeypatch, tmp_path, age)
        pricing_source.get_pricing_provider("ap-south-1")
        assert _events(log_capture, "price_snapshot_expiring") == []

    def test_inside_the_window_one_warning_per_call_with_days_left(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        _use(monkeypatch, tmp_path, MAX_SNAPSHOT_AGE - DAY * 3 - timedelta(hours=1))
        provider = pricing_source.get_pricing_provider("ap-south-1")
        assert provider.source == "aws-price-list"  # still usable: a warning, not a refusal
        (event,) = _events(log_capture, "price_snapshot_expiring")
        assert event["days_left"] == 3
        assert event["level"] == "WARNING"
        assert set(event) >= {"generated_at", "price_list_version"}
        assert event["region"] == "ap-south-1"
        pricing_source.get_pricing_provider("ap-south-1")
        assert len(_events(log_capture, "price_snapshot_expiring")) == 2
        assert _events(log_capture, "price_snapshot_refused") == []

    def test_the_last_day_still_warns(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        _use(monkeypatch, tmp_path, MAX_SNAPSHOT_AGE - timedelta(hours=1))
        pricing_source.get_pricing_provider("ap-south-1")
        (event,) = _events(log_capture, "price_snapshot_expiring")
        assert event["days_left"] == 0

    def test_a_stale_snapshot_logs_refused_and_no_warning(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        _use(monkeypatch, tmp_path, MAX_SNAPSHOT_AGE + DAY)
        with pytest.raises(ServiceUnavailableError):
            pricing_source.get_pricing_provider("ap-south-1")
        (event,) = _events(log_capture, "price_snapshot_refused")
        assert event["level"] == "ERROR"
        assert event["reason"] == "pricing snapshot is stale"
        assert event["region"] == "ap-south-1"
        assert _events(log_capture, "price_snapshot_expiring") == []

    def test_a_missing_snapshot_logs_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path / "absent")
        with pytest.raises(ServiceUnavailableError):
            pricing_source.get_pricing_provider("ap-south-1")
        assert len(_events(log_capture, "price_snapshot_refused")) == 1

    def test_a_warm_cache_crossing_into_the_window_starts_warning(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        _use(monkeypatch, tmp_path, DAY)
        pricing_source.get_pricing_provider("ap-south-1")
        assert log_capture.records == []

        class _Later(datetime):
            @classmethod
            def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
                return datetime.now(UTC) + DAY * 30

        monkeypatch.setattr(pricing_source, "datetime", _Later)
        pricing_source.get_pricing_provider("ap-south-1")
        (event,) = _events(log_capture, "price_snapshot_expiring")
        assert event["days_left"] == 3

    def test_the_events_carry_no_path_or_file_content(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: Any
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        _use(monkeypatch, tmp_path, MAX_SNAPSHOT_AGE - DAY)
        pricing_source.get_pricing_provider("ap-south-1")
        assert str(tmp_path) not in log_capture.text
        assert "on_demand_hourly" not in log_capture.text
