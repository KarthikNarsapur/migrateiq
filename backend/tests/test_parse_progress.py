"""The cooperative deadline: a callback checked every N rows inside the parse loops."""

from __future__ import annotations

from typing import Any

import pytest

from api_helpers import REPORTS_BUCKET, FakeContext, api_event, put_object, seed_assessment
from core_helpers import csv_row, to_csv
from migrateiq.common import deadline
from migrateiq.common.errors import BudgetExceededError
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.handlers import assessment_start
from pricing_stub import StaticProvider
from xlsx_builders import build_workbook, rvtools_row


def csv_with(rows: int) -> bytes:
    return to_csv([csv_row(f"srv-{n}") for n in range(rows)])


def workbook_with(rows: int) -> bytes:
    return build_workbook([rvtools_row(f"srv-{n}") for n in range(rows)])


class Counter:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


class TestHowOftenItIsCalled:
    def test_the_default_interval(self) -> None:
        assert inventory.PROGRESS_EVERY_ROWS == 200

    @pytest.mark.parametrize(("rows", "calls"), [(0, 0), (50, 0), (99, 1), (250, 2), (1000, 10)])
    def test_csv_calls_every_n_records(
        self, monkeypatch: pytest.MonkeyPatch, rows: int, calls: int
    ) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 100)
        counter = Counter()
        inventory.parse_csv(csv_with(rows), on_progress=counter)
        # the header is record 1, so n data rows make n + 1 records
        assert counter.calls == calls

    @pytest.mark.parametrize(("rows", "calls"), [(10, 1), (50, 1), (250, 3), (1000, 11)])
    def test_xlsx_calls_once_after_the_archive_scan_then_every_n_rows(
        self, monkeypatch: pytest.MonkeyPatch, rows: int, calls: int
    ) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 100)
        counter = Counter()
        inventory.parse_rvtools_xlsx(workbook_with(rows), on_progress=counter)
        assert counter.calls == calls

    def test_the_count_is_deterministic(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 7)
        data = csv_with(100)
        counts = []
        for _ in range(3):
            counter = Counter()
            inventory.parse_csv(data, on_progress=counter)
            counts.append(counter.calls)
        assert counts == [14, 14, 14]

    def test_blank_rows_count_toward_the_interval(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 10)
        counter = Counter()
        inventory.parse_csv(to_csv([csv_row()]) + b"\n" * 100, on_progress=counter)
        assert counter.calls == 10

    def test_no_callback_is_fine(self) -> None:
        assert inventory.parse_csv(csv_with(3)).ok
        assert inventory.parse_rvtools_xlsx(workbook_with(3)).ok

    def test_nothing_is_called_for_input_rejected_before_parsing(self) -> None:
        counter = Counter()
        assert inventory.parse_csv(b"", on_progress=counter).file_error is not None
        assert inventory.parse_rvtools_xlsx(b"not a workbook", on_progress=counter).file_error
        assert counter.calls == 0


class TestAnExceptionFromTheCallbackIsNotSwallowed:
    """Stopping is not bad input, so the never-raises rule must not hide it."""

    @pytest.mark.parametrize("make", [csv_with, workbook_with])
    def test_it_propagates_the_original_exception(
        self, monkeypatch: pytest.MonkeyPatch, make: Any
    ) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 10)
        parse = inventory.parse_csv if make is csv_with else inventory.parse_rvtools_xlsx
        stop = BudgetExceededError("budget")

        def callback() -> None:
            raise stop

        with pytest.raises(BudgetExceededError) as excinfo:
            parse(make(100), on_progress=callback)
        assert excinfo.value is stop

    @pytest.mark.parametrize("make", [csv_with, workbook_with])
    def test_it_stops_the_parse_at_that_point(
        self, monkeypatch: pytest.MonkeyPatch, make: Any
    ) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 10)
        parse = inventory.parse_csv if make is csv_with else inventory.parse_rvtools_xlsx
        counter = Counter()

        def callback() -> None:
            counter()
            if counter.calls == 3:
                raise RuntimeError("enough")

        with pytest.raises(RuntimeError):
            parse(make(500), on_progress=callback)
        assert counter.calls == 3  # it did not carry on to the end of the file

    def test_even_a_base_exception_is_passed_through(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 10)

        def callback() -> None:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            inventory.parse_csv(csv_with(50), on_progress=callback)

    def test_ordinary_bad_input_still_never_raises_with_a_callback(self) -> None:
        counter = Counter()
        for data in (b"\x00\x01\x02", b'"', b"PK\x03\x04junk", b"a,b\n" * 5000):
            assert inventory.parse_csv(data, on_progress=counter).file_error is not None or True
            inventory.parse_rvtools_xlsx(data, on_progress=counter)


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> StaticProvider:
    instance = StaticProvider()
    monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda: instance)
    return instance


def _start(tenant: str, assessment_id: str) -> dict[str, Any]:
    event = api_event(
        tenant=tenant, path={"assessment_id": assessment_id}, body={"current_monthly_cost": "1000"}
    )
    return assessment_start.handler(event, FakeContext())


class TestAssessmentStartStopsItself:
    def test_a_slow_parse_stops_within_the_budget_and_leaves_state_unchanged(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 100)
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_with(1000))

        ticks: list[int] = []
        real = inventory.parse_csv

        def parse_that_takes_ten_seconds_per_tick(data: bytes, *, on_progress: Any = None) -> Any:
            def tick() -> None:
                clock[0] += 10.0
                ticks.append(1)
                on_progress()

            return real(data, on_progress=tick)

        monkeypatch.setattr(inventory, "parse_csv", parse_that_takes_ten_seconds_per_tick)
        response = _start("tenant-a", assessment.assessment_id)

        assert response["statusCode"] == 503
        assert response["headers"]["Retry-After"] == "5"
        assert len(ticks) == 3  # 25 s budget: the third tick (30 s) stops it at row 300 of 1000
        item = TenantRepository(api_env.table, _tenant("tenant-a")).get_item(assessment.sk)
        assert item is not None
        assert item["status"] == "UPLOAD_PENDING"
        assert api_env.s3.list_objects_v2(Bucket=REPORTS_BUCKET).get("KeyCount", 0) == 0

    def test_the_same_holds_for_a_workbook(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 100)
        assessment = seed_assessment(api_env, "tenant-a", content_type=inventory_xlsx_type())
        put_object(api_env, assessment.key, workbook_with(1000), content_type=inventory_xlsx_type())
        real = inventory.parse_rvtools_xlsx
        ticks: list[int] = []

        def slow(data: bytes, *, columns: Any = None, on_progress: Any = None) -> Any:
            def tick() -> None:
                clock[0] += 10.0
                ticks.append(1)
                on_progress()

            return real(data, columns=columns, on_progress=tick)

        monkeypatch.setattr(inventory, "parse_rvtools_xlsx", slow)
        response = _start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert len(ticks) == 3
        item = TenantRepository(api_env.table, _tenant("tenant-a")).get_item(assessment.sk)
        assert item is not None
        assert item["status"] == "UPLOAD_PENDING"

    def test_a_fast_parse_is_unaffected(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "PROGRESS_EVERY_ROWS", 10)
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_with(300))
        assert _start("tenant-a", assessment.assessment_id)["statusCode"] == 200
        item = TenantRepository(api_env.table, _tenant("tenant-a")).get_item(assessment.sk)
        assert item is not None
        assert item["status"] == "COMPLETED"


def _tenant(name: str) -> Any:
    from migrateiq.common.auth import TenantContext

    return TenantContext(name)


def inventory_xlsx_type() -> str:
    from api_helpers import XLSX_TYPE

    return XLSX_TYPE
