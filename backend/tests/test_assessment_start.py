"""POST /assessments/{id}/start: validate, check the scan tag, queue, return. Nothing is parsed."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    CSV_TYPE,
    GUARDDUTY_TAG,
    UPLOAD_BUCKET,
    FakeContext,
    after_call,
    api_event,
    put_object,
    queued_messages,
    response_body,
    seed_assessment,
    seed_queued,
)
from core_helpers import csv_row, to_csv
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.handlers import assessment_start
from migrateiq.services import pricing_source, starting
from migrateiq.services.validation import validate_start_request
from pricing_stub import StaticProvider

GENERIC_REJECTION = "The file could not be accepted."
NOT_CLEAN = ["THREATS_FOUND", "UNSUPPORTED", "ACCESS_DENIED", "FAILED", "no_threats_found",
             "clean", "0"]  # fmt: skip


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> StaticProvider:
    instance = StaticProvider()
    monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda _region: instance)
    return instance


def start(
    tenant: str,
    assessment_id: str,
    *,
    cost: Any = "1000.00",
    region: Any = "ap-south-1",
    context: Any = None,
    body: Any = "default",
    **event_kwargs: Any,
) -> dict[str, Any]:
    payload = {"current_monthly_cost": cost, "region": region} if body == "default" else body
    event = api_event(
        tenant=tenant, path={"assessment_id": assessment_id}, body=payload, **event_kwargs
    )
    return assessment_start.handler(event, context or FakeContext())


def item_of(env: Any, tenant: str, assessment: SimpleNamespace) -> dict[str, Any]:
    item = TenantRepository(env.table, TenantContext(tenant)).get_item(assessment.sk)
    assert item is not None
    return item


def csv_bytes(count: int = 3, **row: str) -> bytes:
    return to_csv([csv_row(f"srv-{n}", **row) for n in range(count)])


def pending_csv(
    env: Any, tenant: str = "tenant-a", content: bytes | None = None
) -> SimpleNamespace:
    assessment = seed_assessment(env, tenant)
    assessment.version = put_object(env, assessment.key, content or csv_bytes())
    return assessment


class TestQueuesAndReturns:
    def test_a_clean_upload_is_queued_and_the_answer_is_202_with_the_id(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        response = start("tenant-a", assessment.assessment_id, cost="2500.50")
        assert response["statusCode"] == 202
        assert response_body(response) == {
            "status": "QUEUED",
            "assessment_id": assessment.assessment_id,
        }
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "QUEUED"
        assert item["current_monthly_cost"] == "2500.50"
        assert item["pricing_region"] == "ap-south-1"
        assert item["requeued_at"] == item["queued_at"]
        assert queued_messages(api_env) == [
            {
                "v": 1,
                "kind": "process",
                "tenant_id": "tenant-a",
                "assessment_id": assessment.assessment_id,
            }
        ]

    def test_the_api_path_does_no_parsing_and_never_reads_the_object(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 5,000-row upload costs the API one tag read and two small writes, not a parse."""

        def forbidden(*_: Any, **__: Any) -> Any:
            raise AssertionError("the API path must not parse")

        monkeypatch.setattr(inventory, "parse_csv", forbidden)
        monkeypatch.setattr(inventory, "parse_rvtools_xlsx", forbidden)
        assessment = pending_csv(api_env, content=csv_bytes(5000))
        api_env.calls.clear()
        began = time.monotonic()
        response = start("tenant-a", assessment.assessment_id)
        elapsed = time.monotonic() - began
        assert response["statusCode"] == 202
        assert elapsed < 5.0
        assert api_env.calls.operations == ["GetObjectTagging"]  # no GetObject: bytes not read
        assert api_env.s3.list_objects_v2(Bucket="migrateiq-test-reports").get("KeyCount", 0) == 0

    def test_the_response_never_carries_cost_figures(self, api_env: Any, provider: Any) -> None:
        assessment = pending_csv(api_env)
        body = start("tenant-a", assessment.assessment_id)["body"]
        for word in ("tco", "monthly", "saving", "servers"):
            assert word not in body

    def test_a_repeat_call_returns_the_stored_state_and_queues_nothing_twice(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        start("tenant-a", assessment.assessment_id, cost="1000.00")
        api_env.calls.clear()
        second = start("tenant-a", assessment.assessment_id, cost="9999.00", region="eu-central-1")
        assert response_body(second)["status"] == "QUEUED"
        assert len(queued_messages(api_env)) == 1
        assert api_env.calls.operations == []
        # The first start decides both; a different repeat is not an error and changes neither.
        item = item_of(api_env, "tenant-a", assessment)
        assert (item["current_monthly_cost"], item["pricing_region"]) == ("1000.00", "ap-south-1")

    def test_a_lost_race_reports_what_is_stored_and_sends_nothing(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = pending_csv(api_env)
        real = TenantRepository.transition_status

        def other_start_wins(self: TenantRepository, sk: str, **kwargs: Any) -> bool:
            real(
                self,
                sk,
                expected="UPLOAD_PENDING",
                new="QUEUED",
                attributes={
                    "current_monthly_cost": "1.00",
                    "pricing_region": "us-east-1",
                    "queued_at": "2026-12-17T00:00:00Z",
                },
            )
            return real(self, sk, **kwargs)

        monkeypatch.setattr(TenantRepository, "transition_status", other_start_wins)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response)["status"] == "QUEUED"
        assert queued_messages(api_env) == []  # only the winner sends
        item = item_of(api_env, "tenant-a", assessment)
        assert (item["current_monthly_cost"], item["pricing_region"]) == ("1.00", "us-east-1")

    def test_a_failed_send_undoes_the_transition_and_asks_the_client_to_retry(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = pending_csv(api_env)
        broken = ClientError(
            {"Error": {"Code": "KMS.Disabled", "Message": "SECRET"}}, "SendMessage"
        )

        class BrokenQueue:
            def send_message(self, **_: Any) -> Any:
                raise broken

        real_client = assessment_start.aws.sqs_client
        monkeypatch.setattr(assessment_start.aws, "sqs_client", lambda _settings: BrokenQueue())
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert "SECRET" not in response["body"]
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        monkeypatch.setattr(assessment_start.aws, "sqs_client", real_client)
        assert start("tenant-a", assessment.assessment_id)["statusCode"] == 202

    def test_a_queued_item_whose_message_was_never_sent_is_resent_after_a_while(
        self, api_env: Any, provider: Any
    ) -> None:
        stuck = seed_queued(api_env, "tenant-a", extra={"queued_at": "2026-01-01T00:00:00Z"})
        response = start("tenant-a", stuck.assessment_id)
        assert response_body(response)["status"] == "QUEUED"
        assert [m["assessment_id"] for m in queued_messages(api_env)] == [stuck.assessment_id]

    def test_repeated_calls_on_a_stale_queued_item_send_exactly_one_message_per_window(
        self, api_env: Any, provider: Any
    ) -> None:
        stuck = seed_queued(api_env, "tenant-a", extra={"queued_at": "2026-01-01T00:00:00Z"})
        for _ in range(6):
            assert response_body(start("tenant-a", stuck.assessment_id))["status"] == "QUEUED"
        assert len(queued_messages(api_env)) == 1
        assert item_of(api_env, "tenant-a", stuck)["requeued_at"] != "2026-01-01T00:00:00Z"

    def test_re_sends_never_move_the_original_queue_time(self, api_env: Any, provider: Any) -> None:
        stuck = seed_queued(api_env, "tenant-a", extra={"queued_at": "2026-01-01T00:00:00Z"})
        start("tenant-a", stuck.assessment_id)
        item = item_of(api_env, "tenant-a", stuck)
        assert item["queued_at"] == "2026-01-01T00:00:00Z"
        assert item["requeued_at"] != "2026-01-01T00:00:00Z"

    def test_a_call_that_loses_the_resend_race_sends_nothing(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stuck = seed_queued(api_env, "tenant-a", extra={"queued_at": "2026-01-01T00:00:00Z"})
        real = TenantRepository.replace_attribute_if

        def another_call_wins_first(self: TenantRepository, sk: str, **kwargs: Any) -> bool:
            real(self, sk, **{**kwargs, "new": "2026-12-17T00:00:00Z"})
            return real(self, sk, **kwargs)

        monkeypatch.setattr(TenantRepository, "replace_attribute_if", another_call_wins_first)
        start("tenant-a", stuck.assessment_id)
        assert queued_messages(api_env) == []

    def test_a_failed_resend_gives_the_window_back(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stuck = seed_queued(api_env, "tenant-a", extra={"queued_at": "2026-01-01T00:00:00Z"})

        class BrokenQueue:
            def send_message(self, **_: Any) -> Any:
                raise RuntimeError("down")

        real_client = assessment_start.aws.sqs_client
        monkeypatch.setattr(assessment_start.aws, "sqs_client", lambda _s: BrokenQueue())
        assert start("tenant-a", stuck.assessment_id)["statusCode"] == 503
        assert item_of(api_env, "tenant-a", stuck)["requeued_at"] == "2026-01-01T00:00:00Z"
        monkeypatch.setattr(assessment_start.aws, "sqs_client", real_client)
        start("tenant-a", stuck.assessment_id)
        assert len(queued_messages(api_env)) == 1

    def test_a_recently_queued_item_is_not_resent(self, api_env: Any, provider: Any) -> None:
        recent = seed_queued(
            api_env,
            "tenant-a",
            extra={"queued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        )
        start("tenant-a", recent.assessment_id)
        assert queued_messages(api_env) == []


class TestNotFoundAndCrossTenant:
    def test_an_unknown_assessment_is_a_404(self, api_env: Any, provider: Any) -> None:
        response = start("tenant-a", str(uuid.uuid4()))
        assert response["statusCode"] == 404
        assert response_body(response)["error"]["code"] == "not_found"
        assert api_env.calls.operations == []

    def test_another_tenants_assessment_is_indistinguishable_from_unknown(
        self, api_env: Any, provider: Any
    ) -> None:
        theirs = pending_csv(api_env, tenant="tenant-b")
        api_env.calls.clear()
        response = start("tenant-a", theirs.assessment_id)
        assert response["statusCode"] == 404
        unknown = response_body(start("tenant-a", str(uuid.uuid4())))["error"]
        foreign = response_body(response)["error"]
        assert {k: v for k, v in foreign.items() if k != "correlation_id"} == {
            k: v for k, v in unknown.items() if k != "correlation_id"
        }
        assert api_env.calls.operations == []  # S3 was never touched for the foreign id
        assert queued_messages(api_env) == []
        assert item_of(api_env, "tenant-b", theirs)["status"] == "UPLOAD_PENDING"
        assert api_env.table.scan()["Count"] == 1

    def test_a_spoofed_tenant_in_the_request_changes_nothing(
        self, api_env: Any, provider: Any
    ) -> None:
        theirs = pending_csv(api_env, tenant="tenant-b")
        mine = pending_csv(api_env, tenant="tenant-a")
        response = start(
            "tenant-a",
            theirs.assessment_id,
            headers={"X-Tenant-Id": "tenant-b"},
            query={"tenant_id": "tenant-b"},
        )
        assert response["statusCode"] == 404
        assert item_of(api_env, "tenant-b", theirs)["status"] == "UPLOAD_PENDING"
        assert item_of(api_env, "tenant-a", mine)["status"] == "UPLOAD_PENDING"
        assert queued_messages(api_env) == []

    def test_a_foreign_upload_key_in_the_item_is_refused_without_touching_s3(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        victim = pending_csv(api_env, tenant="tenant-b")
        tampered = seed_assessment(api_env, "tenant-a", key=victim.key)
        api_env.calls.clear()
        response = start("tenant-a", tampered.assessment_id)
        assert response["statusCode"] == 500
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)
        assert item_of(api_env, "tenant-a", tampered)["status"] == "UPLOAD_PENDING"


class TestPastTtl:
    """An item past its TTL is gone even if DynamoDB has not deleted it yet: like an unknown id."""

    @pytest.mark.parametrize("seconds_ago", [0, 60, 86400 * 3])
    def test_a_pending_item_past_its_ttl_is_a_404_and_nothing_is_touched(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch, seconds_ago: int
    ) -> None:
        now = int(time.time())
        monkeypatch.setattr(starting, "utc_now", lambda: datetime.fromtimestamp(now, UTC))
        assessment = seed_assessment(api_env, "tenant-a", extra={"expires_at": now - seconds_ago})
        put_object(api_env, assessment.key, csv_bytes())
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id)
        unknown = start("tenant-a", str(uuid.uuid4()))
        assert response["statusCode"] == unknown["statusCode"] == 404
        strip = {"correlation_id"}
        assert {k: v for k, v in response_body(response)["error"].items() if k not in strip} == {
            k: v for k, v in response_body(unknown)["error"].items() if k not in strip
        }
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    def test_a_pending_item_one_second_before_its_ttl_is_still_queued(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = int(time.time())
        monkeypatch.setattr(starting, "utc_now", lambda: datetime.fromtimestamp(now, UTC))
        assessment = seed_assessment(api_env, "tenant-a", extra={"expires_at": now + 1})
        put_object(api_env, assessment.key, csv_bytes())
        assert start("tenant-a", assessment.assessment_id)["statusCode"] == 202

    def test_a_completed_item_past_its_ttl_is_a_404(self, api_env: Any, provider: Any) -> None:
        done = seed_assessment(
            api_env, "tenant-a", status="REJECTED", extra={"expires_at": int(time.time()) - 60}
        )
        assert start("tenant-a", done.assessment_id)["statusCode"] == 404


class TestPending:
    def test_an_object_that_has_not_been_uploaded_is_pending_and_not_queued(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 202
        assert response_body(response) == {"status": "PENDING"}
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.calls.operations == ["GetObjectTagging"]
        assert queued_messages(api_env) == []

    def test_an_object_without_the_scan_tag_is_pending(self, api_env: Any, provider: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), tag=None)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 202
        assert response_body(response) == {"status": "PENDING"}
        assert "GetObject" not in api_env.calls.operations
        assert queued_messages(api_env) == []

    def test_a_newer_unscanned_version_makes_it_pending_again(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        put_object(api_env, assessment.key, b"replacement", tag=None)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response) == {"status": "PENDING"}

    def test_a_delete_marker_is_pending(self, api_env: Any, provider: Any) -> None:
        assessment = pending_csv(api_env)
        api_env.s3.delete_object(Bucket=UPLOAD_BUCKET, Key=assessment.key)
        assert response_body(start("tenant-a", assessment.assessment_id)) == {"status": "PENDING"}


class TestNotClean:
    @pytest.mark.parametrize("value", NOT_CLEAN)
    def test_anything_but_the_exact_clean_value_is_rejected_and_never_queued(
        self, api_env: Any, provider: Any, value: str
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), tag=value)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        assert response_body(response) == {"status": "REJECTED", "message": GENERIC_REJECTION}
        assert "GetObject" not in api_env.calls.operations
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"
        assert queued_messages(api_env) == []

    @pytest.mark.parametrize(
        "value",
        ["NO_THREATS_FOUND ", " NO_THREATS_FOUND", "NO_THREATS_FOUND\n", "NO_THREATS_FOUND\u200b",
         "no_threats_found", "NO-THREATS-FOUND"],
    )  # fmt: skip
    def test_near_misses_of_the_clean_value_are_rejected(
        self, api_env: Any, provider: Any, value: str
    ) -> None:
        """moto strips whitespace from tag values, so the answer is altered after the call."""
        assessment = pending_csv(api_env)

        def near_miss(parsed: dict[str, Any]) -> None:
            parsed["TagSet"] = [{"Key": GUARDDUTY_TAG, "Value": value}]

        after_call(api_env.s3, "GetObjectTagging", near_miss)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response) == {"status": "REJECTED", "message": GENERIC_REJECTION}
        assert queued_messages(api_env) == []

    def test_the_scan_value_is_not_leaked_and_is_stable_on_retry(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), tag="THREATS_FOUND")
        first = start("tenant-a", assessment.assessment_id)
        api_env.calls.clear()
        second = start("tenant-a", assessment.assessment_id)
        assert "THREATS" not in first["body"]
        assert response_body(first) == response_body(second)
        assert api_env.calls.operations == []

    def test_a_rejected_assessment_never_becomes_queued(self, api_env: Any, provider: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        version = put_object(api_env, assessment.key, csv_bytes(), tag="THREATS_FOUND")
        start("tenant-a", assessment.assessment_id)
        api_env.s3.put_object_tagging(
            Bucket=UPLOAD_BUCKET, Key=assessment.key, VersionId=version,
            Tagging={"TagSet": [{"Key": GUARDDUTY_TAG, "Value": "NO_THREATS_FOUND"}]},
        )  # fmt: skip
        assert response_body(start("tenant-a", assessment.assessment_id))["status"] == "REJECTED"
        assert queued_messages(api_env) == []


class TestCurrentMonthlyCost:
    @pytest.mark.parametrize(
        "cost",
        ["-1", "1e3", "abc", "", "1,000", 100.5, True, None, [], {}, "9" * 40, "100000001", "٣"],
    )
    def test_bad_costs_are_a_400_before_anything_is_read(
        self, api_env: Any, provider: Any, cost: Any
    ) -> None:
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id, cost=cost)
        assert response["statusCode"] == 400
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    @pytest.mark.parametrize(
        "body",
        [
            None,
            {},
            {"current_monthly_cost": "1"},
            {"region": "ap-south-1"},
            {"current_monthly_cost": "1", "region": "ap-south-1", "extra": 1},
            {"current_monthly_cost": "1", "Region": "ap-south-1"},
            {"tenant_id": "tenant-b"},
            [],
            "x",
        ],
    )
    def test_the_body_shape_is_strict(self, api_env: Any, provider: Any, body: Any) -> None:
        assessment = pending_csv(api_env)
        assert start("tenant-a", assessment.assessment_id, body=body)["statusCode"] == 400
        assert queued_messages(api_env) == []

    def test_the_cost_is_never_logged_or_queued(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        assessment = pending_csv(api_env)
        start("tenant-a", assessment.assessment_id, cost="7391.27")
        start("tenant-a", assessment.assessment_id, cost="not-a-cost-8472.19")
        assert log_capture.records
        # Match on the decimal point: random hex service names, correlation ids and
        # timestamps can contain any four digits, but never "7391.2".
        for secret in ("7391.2", "8472.1", "not-a-cost"):
            assert secret not in log_capture.text
        for message in queued_messages(api_env):
            assert "7391.2" not in str(message)


class TestPricingRegion:
    @pytest.mark.parametrize(
        "region",
        [
            "ap-south-9",  # the right shape, but no such Region
            "us-gov-east-1",
            "cn-north-1",
            "us-east-1-bos-1",  # a Local Zone
            "AP-SOUTH-1",
            "Ap-South-1",
            " ap-south-1",
            "ap-south-1 ",
            "ap-south-1\n",
            "ap-south-1\x00",
            "ap-south-1.json",
            "../price_snapshots/ap-south-1",
            "./ap-south-1",
            "/etc/passwd",
            "..\\ap-south-1",
            "%2e%2e/ap-south-1",
            "ap\u2010south\u20101",
            "Asia Pacific (Mumbai)",
            "*",
            "",
            "a" * 5000,
            None,
            1,
            True,
            1.5,
            [],
            ["ap-south-1"],
            {"ap-south-1": 1},
        ],
    )
    def test_a_bad_region_is_a_generic_400_before_anything_is_read(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, region: Any
    ) -> None:
        def must_not_load(*_: Any, **__: Any) -> Any:
            raise AssertionError("no price file may be opened for a Region that was not checked")

        monkeypatch.setattr(pricing_source, "load_snapshot", must_not_load)
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id, region=region)
        assert response["statusCode"] == 400
        assert set(response_body(response)["error"]) == {"code", "message", "correlation_id"}
        if isinstance(region, str) and region:
            assert region not in response_body(response)["error"]["message"]
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "UPLOAD_PENDING" and "pricing_region" not in item

    def test_every_packaged_region_is_accepted(self) -> None:
        for region in pricing_source.available_regions():
            request = validate_start_request({"current_monthly_cost": "1", "region": region})
            assert request is not None and request.region == region

    def test_the_chosen_regions_prices_are_the_ones_checked_and_stored(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[str] = []

        def factory(region: str) -> StaticProvider:
            asked.append(region)
            return StaticProvider()

        monkeypatch.setattr(assessment_start, "get_pricing_provider", factory)
        assessment = pending_csv(api_env)
        response = start("tenant-a", assessment.assessment_id, region="eu-central-1")
        assert response["statusCode"] == 202
        assert asked == ["eu-central-1"]
        assert item_of(api_env, "tenant-a", assessment)["pricing_region"] == "eu-central-1"
        # The item decides, so the message does not carry the Region.
        assert "eu-central-1" not in str(queued_messages(api_env))

    def test_a_bad_region_for_another_tenants_assessment_looks_like_any_bad_region(
        self, api_env: Any, provider: Any
    ) -> None:
        theirs = pending_csv(api_env, tenant="tenant-b")
        foreign = start("tenant-a", theirs.assessment_id, region="nope")
        unknown = start("tenant-a", str(uuid.uuid4()), region="nope")
        assert foreign["statusCode"] == unknown["statusCode"] == 400
        assert item_of(api_env, "tenant-b", theirs)["status"] == "UPLOAD_PENDING"


def no_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Simulate a missing price snapshot whatever is committed (rule 13: no fallback)."""
    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path / "absent")
    monkeypatch.setattr(pricing_source, "_cached", {})


class TestPricingAndBudget:
    def test_without_a_pricing_provider_nothing_is_queued(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """Rule 13: work that could not produce a presentable result is not accepted."""
        no_snapshot(monkeypatch, tmp_path)
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert response_body(response)["error"]["code"] == "service_unavailable"
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []

    def test_a_stale_snapshot_is_a_503_before_anything_is_queued(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from migrateiq.core.price_snapshot import SnapshotRefusedError

        class Expired(StaticProvider):
            def assert_fresh(self) -> None:
                raise SnapshotRefusedError("pricing snapshot is stale")

        instance = Expired()
        monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda _region: instance)
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        assert start("tenant-a", assessment.assessment_id)["statusCode"] == 503
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    def test_too_little_lambda_time_is_a_503_before_any_work(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id, context=FakeContext(1500))
        assert response["statusCode"] == 503
        assert response["headers"]["Retry-After"] == "5"
        assert api_env.calls.operations == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    def test_a_missing_queue_setting_is_a_generic_500_and_changes_nothing(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("QUEUE_URL")
        assessment = pending_csv(api_env)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "QUEUE_URL" not in response["body"]
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"


class TestTerminalStatesAreReturnedUnchanged:
    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ("COMPLETED", {"status": "COMPLETED"}),
            ("FAILED", {"status": "FAILED"}),
            ("EXPIRED", {"status": "EXPIRED"}),
        ],
    )
    def test_a_finished_assessment_does_no_work(
        self, api_env: Any, provider: Any, status: str, expected: dict[str, Any]
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a", status=status)
        api_env.calls.clear()
        body = response_body(start("tenant-a", assessment.assessment_id))
        assert body["status"] == expected["status"]
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        assert "tco" not in body


class TestLogs:
    def test_one_invocation_does_not_leak_its_tenant_into_the_next(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        first = pending_csv(api_env, tenant="tenant-a")
        second = pending_csv(api_env, tenant="tenant-b")
        start("tenant-a", first.assessment_id)
        seen = len(log_capture.records)
        assert {r["tenant_id"] for r in log_capture.records} == {"tenant-a"}
        start("tenant-b", second.assessment_id)
        assert {r["tenant_id"] for r in log_capture.records[seen:]} == {"tenant-b"}
        seen = len(log_capture.records)
        event = api_event(
            claims={},
            path={"assessment_id": first.assessment_id},
            body={"current_monthly_cost": "1", "region": "ap-south-1"},
        )
        assessment_start.handler(event, FakeContext())
        assert all(r.get("tenant_id") is None for r in log_capture.records[seen:])

    def test_the_rejection_is_logged_as_an_event_without_the_object_key(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), tag="THREATS_FOUND")
        start("tenant-a", assessment.assessment_id)
        events = [r for r in log_capture.records if r["message"] == "assessment_rejected"]
        assert len(events) == 1
        assert assessment.key not in log_capture.text


def test_the_starting_module_has_no_parser_import() -> None:
    """The API side must stay cheap: it may not even import the parser or sizing code."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(starting))
    imported = {
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "migrateiq.core.inventory" not in imported
    assert "migrateiq.core.sizing" not in imported
    assert CSV_TYPE  # keep the helper import used
