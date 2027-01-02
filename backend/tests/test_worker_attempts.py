"""A file that ends the whole worker is given up after a few attempts, and polling the start call
does not send its message without an end."""

from __future__ import annotations

import contextlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api_helpers import (
    FakeContext,
    api_event,
    put_object,
    response_body,
    run_worker,
    seed_queued,
)
from core_helpers import csv_row, to_csv
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.handlers import assessment_start, assessment_worker
from migrateiq.services import models, processing, starting
from pricing_stub import StaticProvider

OK = {"batchItemFailures": []}
API = Path(__file__).resolve().parents[2] / "infra" / "modules" / "api"


class Killed(BaseException):
    """Ends the worker as a lack of memory or the time limit does: no handler sees it."""


class Clock(datetime):
    current = datetime(2027, 1, 1, tzinfo=UTC)

    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return cls.current


@pytest.fixture(autouse=True)
def provider(monkeypatch: pytest.MonkeyPatch) -> None:
    for handler in (assessment_start, assessment_worker):
        monkeypatch.setattr(handler, "get_pricing_provider", lambda _region: StaticProvider())


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> type[Clock]:
    Clock.current = datetime(2027, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(processing, "datetime", Clock)
    monkeypatch.setattr(starting, "datetime", Clock)
    return Clock


def item_of(env: Any, assessment: SimpleNamespace) -> dict[str, Any]:
    item = TenantRepository(env.table, TenantContext("tenant-a")).get_item(assessment.sk)
    assert item is not None
    return item


def queued(env: Any) -> SimpleNamespace:
    assessment = seed_queued(env, "tenant-a", extra={"queued_at": "2027-01-01T00:00:00Z"})
    put_object(env, assessment.key, to_csv([csv_row("srv-1")]))
    return assessment


def start(assessment: SimpleNamespace) -> dict[str, Any]:
    event = api_event(
        tenant="tenant-a",
        body={"current_monthly_cost": "1000", "region": "ap-south-1"},
        path={"assessment_id": assessment.assessment_id},
    )
    return assessment_start.handler(event, FakeContext())


def killer(calls: list[int]) -> Any:
    def parse(*_: Any, **__: Any) -> Any:
        calls.append(1)
        raise Killed

    return parse


def test_a_file_that_kills_the_worker_is_given_up_without_a_third_parse(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    assessment, calls = queued(api_env), []
    monkeypatch.setattr(inventory, "parse_csv", killer(calls))
    for attempt in (1, 2):
        with pytest.raises(Killed):
            run_worker("tenant-a", assessment.assessment_id, receive_count=attempt)
        assert item_of(api_env, assessment)["attempts"] == attempt
        clock.current += timedelta(minutes=30)  # the visibility time of the queue
    assert run_worker("tenant-a", assessment.assessment_id, receive_count=3) == OK
    item = item_of(api_env, assessment)
    assert (item["status"], item["failed_reason"], len(calls)) == ("FAILED", "gave_up", 2)
    assert response_body(start(assessment)) == {
        "status": "FAILED",
        "message": models.GENERIC_FAILURE,
    }


def test_an_inventory_file_of_an_account_is_given_up_too(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    for source, parser, extra in (
        (None, "parse_aws_inventory", {}),
        ("azure", "parse_azure_inventory", {"move": {"target_region": "ap-south-1"}}),
        ("gcp", "parse_gcp_inventory", {"move": {"target_region": "ap-south-1"}}),
    ):
        monkeypatch.setattr(processing, parser, killer(calls))
        calls.clear()
        kind = {"source": source} if source else {}
        assessment = seed_queued(
            api_env, "tenant-a", content_type=models.JSON_TYPE, extra={**kind, **extra}
        )
        put_object(api_env, assessment.key, b"{}", content_type=models.JSON_TYPE)
        for _ in (1, 2):
            with pytest.raises(Killed):
                run_worker("tenant-a", assessment.assessment_id)
            clock.current += timedelta(minutes=6)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, assessment)["status"] == "FAILED"
        assert len(calls) == 2


def test_a_second_message_does_not_begin_while_an_attempt_may_be_running(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    assessment, calls = queued(api_env), []
    with monkeypatch.context() as patch:
        patch.setattr(inventory, "parse_csv", killer(calls))
        with pytest.raises(Killed):
            run_worker("tenant-a", assessment.assessment_id)
        clock.current += timedelta(seconds=models.ATTEMPT_SECONDS - 1)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert len(calls) == 1
        item = item_of(api_env, assessment)
        assert (item["status"], item["attempts"]) == ("QUEUED", 1)
    clock.current += timedelta(seconds=1)
    assert run_worker("tenant-a", assessment.assessment_id) == OK
    assert item_of(api_env, assessment)["status"] == "COMPLETED"


def test_of_two_deliveries_at_the_same_moment_one_parses(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    assessment = queued(api_env)
    repo = TenantRepository(api_env.table, TenantContext("tenant-a"))
    item = item_of(api_env, assessment)
    assert processing._begin_attempt(repo, assessment.sk, item) == 1
    assert processing._begin_attempt(repo, assessment.sk, item) is None
    assert item_of(api_env, assessment)["attempts"] == 1


def test_an_attempt_that_raised_may_be_followed_at_once(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    assessment = queued(api_env)
    with monkeypatch.context() as patch:
        patch.setattr(inventory, "parse_csv", lambda *_, **__: 1 / 0)
        assert run_worker("tenant-a", assessment.assessment_id) != OK
    assert run_worker("tenant-a", assessment.assessment_id, receive_count=2) == OK
    assert item_of(api_env, assessment)["status"] == "COMPLETED"


@pytest.mark.parametrize(("reason", "spent"), [(processing.PRICES_MISSING, 0), ("other", 1)])
def test_only_missing_prices_give_the_attempt_back(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch, reason: str, spent: int
) -> None:
    from migrateiq.common.errors import ServiceUnavailableError

    def unavailable(*_: Any, **__: Any) -> Any:
        raise ServiceUnavailableError(reason)

    assessment = queued(api_env)
    monkeypatch.setattr(inventory, "parse_csv", unavailable)
    assert run_worker("tenant-a", assessment.assessment_id) != OK
    assert item_of(api_env, assessment)["attempts"] == spent


def test_polling_all_day_sends_a_fixed_number_of_messages(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[int] = []
    real = starting.WorkQueue.send_process
    monkeypatch.setattr(starting.WorkQueue, "send_process", lambda *a: sent.append(1) or real(*a))
    assessment = queued(api_env)
    for _ in range(24 * 60):
        clock.current += timedelta(minutes=1)
        assert response_body(start(assessment))["status"] == "QUEUED"
    assert len(sent) == models.MAX_REQUEUES == item_of(api_env, assessment)["requeues"]


def test_a_client_that_polls_sees_the_failure_within_the_re_sends(
    api_env: Any, clock: type[Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every re-sent message is delivered at once, and each parse ends the worker."""
    assessment, calls = queued(api_env), []
    monkeypatch.setattr(inventory, "parse_csv", killer(calls))
    with pytest.raises(Killed):
        run_worker("tenant-a", assessment.assessment_id)
    delivered = 0
    for _ in range(30):
        clock.current += timedelta(minutes=1)
        if response_body(start(assessment))["status"] == "FAILED":
            break
        if int(item_of(api_env, assessment).get("requeues", 0)) > delivered:
            delivered += 1
            with contextlib.suppress(Killed):
                run_worker("tenant-a", assessment.assessment_id)
    assert item_of(api_env, assessment)["status"] == "FAILED"
    assert len(calls) == 2


def test_the_numbers_fit_the_queue() -> None:
    def default(name: str) -> int:
        text = (API / "variables.tf").read_text(encoding="utf-8")
        found = re.search(rf'variable "{name}" {{.*?default\s*=\s*(\d+)', text, re.S)
        assert found is not None
        return int(found.group(1))

    assert default("worker_timeout_seconds") <= models.ATTEMPT_SECONDS
    assert default("queue_max_receive_count") > models.MAX_ATTEMPTS
    for stack in (API.parents[1] / "envs").rglob("*.tf"):
        text = stack.read_text(encoding="utf-8")
        assert "worker_timeout_seconds" not in text and "queue_max_receive_count" not in text
