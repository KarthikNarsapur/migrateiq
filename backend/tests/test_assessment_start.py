from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    CSV_TYPE,
    GUARDDUTY_TAG,
    REPORTS_BUCKET,
    UPLOAD_BUCKET,
    XLSX_TYPE,
    FakeContext,
    SpyBody,
    after_call,
    api_event,
    put_object,
    response_body,
    seed_assessment,
)
from core_helpers import csv_row, to_csv
from migrateiq.common import deadline
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.handlers import assessment_start
from pricing_stub import StaticProvider
from xlsx_builders import build_workbook, rvtools_row

GENERIC_REJECTION = "The file could not be accepted."
NOT_CLEAN = ["THREATS_FOUND", "UNSUPPORTED", "ACCESS_DENIED", "FAILED", "no_threats_found",
             "clean", "0"]  # fmt: skip


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> StaticProvider:
    instance = StaticProvider()
    monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda: instance)
    return instance


def start(
    tenant: str,
    assessment_id: str,
    *,
    cost: Any = "1000.00",
    context: Any = None,
    body: Any = "default",
    **event_kwargs: Any,
) -> dict[str, Any]:
    payload = {"current_monthly_cost": cost} if body == "default" else body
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
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)
        assert item_of(api_env, "tenant-a", tampered)["status"] == "UPLOAD_PENDING"


class TestPending:
    def test_an_object_that_has_not_been_uploaded_is_pending(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 202
        assert response_body(response) == {"status": "PENDING"}
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.calls.operations == ["GetObjectTagging"]

    def test_an_object_without_the_scan_tag_is_pending(self, api_env: Any, provider: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), tag=None)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 202
        assert "GetObject" not in api_env.calls.operations
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    def test_a_newer_unscanned_version_makes_it_pending_again(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        put_object(api_env, assessment.key, b"replacement", tag=None)  # latest version is untagged
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 202
        assert "GetObject" not in api_env.calls.operations

    def test_a_delete_marker_is_pending(self, api_env: Any, provider: Any) -> None:
        assessment = pending_csv(api_env)
        api_env.s3.delete_object(Bucket=UPLOAD_BUCKET, Key=assessment.key)
        assert start("tenant-a", assessment.assessment_id)["statusCode"] == 202


class TestNotClean:
    @pytest.mark.parametrize("value", NOT_CLEAN)
    def test_anything_but_the_exact_clean_value_is_rejected(
        self, api_env: Any, provider: Any, value: str
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        content = csv_bytes()
        api_env.s3.put_object(
            Bucket=UPLOAD_BUCKET, Key=assessment.key, Body=content, ContentType=CSV_TYPE
        )
        version = api_env.s3.list_object_versions(Bucket=UPLOAD_BUCKET, Prefix=assessment.key)[
            "Versions"
        ][0]["VersionId"]
        api_env.s3.put_object_tagging(
            Bucket=UPLOAD_BUCKET, Key=assessment.key, VersionId=version,
            Tagging={"TagSet": [{"Key": "GuardDutyMalwareScanStatus", "Value": value}]},
        )  # fmt: skip
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        assert response_body(response) == {"status": "REJECTED", "message": GENERIC_REJECTION}
        assert "GetObject" not in api_env.calls.operations  # the object was never read
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"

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
            parsed["TagSet"] = [{"Key": "GuardDutyMalwareScanStatus", "Value": value}]

        after_call(api_env.s3, "GetObjectTagging", near_miss)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response) == {"status": "REJECTED", "message": GENERIC_REJECTION}
        assert "GetObject" not in api_env.calls.operations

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
        assert api_env.calls.operations == []  # the second call answered from the stored state

    def test_a_rejected_assessment_never_becomes_completed(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        version = put_object(api_env, assessment.key, csv_bytes(), tag="THREATS_FOUND")
        start("tenant-a", assessment.assessment_id)
        api_env.s3.put_object_tagging(
            Bucket=UPLOAD_BUCKET, Key=assessment.key, VersionId=version,
            Tagging={"TagSet": [{"Key": GUARDDUTY_TAG, "Value": "NO_THREATS_FOUND"}]},
        )  # fmt: skip
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response)["status"] == "REJECTED"
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"


class TestVersionPinning:
    def test_the_flow_uses_tagging_then_get_object_by_version_and_never_head(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response)["status"] == "COMPLETED"
        operations = api_env.calls.operations
        assert operations[:2] == ["GetObjectTagging", "GetObject"]
        assert "HeadObject" not in operations
        (tagging,) = api_env.calls.params("GetObjectTagging")
        assert "VersionId" not in tagging  # latest version, so its response names the version
        (read,) = api_env.calls.params("GetObject")
        assert read["VersionId"] == assessment.version
        assert read["Bucket"] == UPLOAD_BUCKET
        assert read["Key"] == assessment.key

    def test_a_version_uploaded_after_the_tag_read_is_never_read(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env, content=csv_bytes(2))
        replaced = {"done": False}

        def swap_in_a_new_version(parsed: dict[str, Any]) -> None:
            if not replaced["done"]:
                replaced["done"] = True
                api_env.s3.put_object(
                    Bucket=UPLOAD_BUCKET, Key=assessment.key, Body=csv_bytes(9, os="swapped"),
                    ContentType=CSV_TYPE,
                )  # fmt: skip

        after_call(api_env.s3, "GetObjectTagging", swap_in_a_new_version)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response)["status"] == "COMPLETED"
        (read,) = api_env.calls.params("GetObject")
        assert read["VersionId"] == assessment.version
        assert item_of(api_env, "tenant-a", assessment)["summary"]["servers_total"] == 2

    @pytest.mark.parametrize("bad_version", ["null", "", None])
    def test_a_missing_or_null_version_id_is_a_refusal(
        self, api_env: Any, provider: Any, bad_version: str | None, log_capture: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        assessment = pending_csv(api_env)

        def corrupt(parsed: dict[str, Any]) -> None:
            if bad_version is None:
                parsed.pop("VersionId", None)
            else:
                parsed["VersionId"] = bad_version

        after_call(api_env.s3, "GetObjectTagging", corrupt)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "GetObject" not in api_env.calls.operations
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert any(r["message"] == "object_version_unavailable" for r in log_capture.records)

    def test_moto_reports_no_version_id_for_a_bucket_that_was_never_versioned(
        self, api_env: Any
    ) -> None:
        # The assumption behind the refusal above: S3 omits the version for such a bucket.
        other = "migrateiq-test-unversioned"
        api_env.s3.create_bucket(
            Bucket=other, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"}
        )
        api_env.s3.put_object(Bucket=other, Key="k", Body=b"x")
        api_env.s3.put_object_tagging(
            Bucket=other, Key="k",
            Tagging={"TagSet": [{"Key": GUARDDUTY_TAG, "Value": "NO_THREATS_FOUND"}]},
        )  # fmt: skip
        assert "VersionId" not in api_env.s3.get_object_tagging(Bucket=other, Key="k")

    def test_a_get_object_answer_for_a_different_version_is_a_refusal(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)

        def wrong_version(parsed: dict[str, Any]) -> None:
            parsed["VersionId"] = "some-other-version"

        after_call(api_env.s3, "GetObject", wrong_version)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"


class TestObjectMetadataIsCheckedBeforeReading:
    def test_the_body_is_read_once_with_a_hard_limit(self, api_env: Any, provider: Any) -> None:
        spies: list[SpyBody] = []

        def spy(parsed: dict[str, Any]) -> None:
            parsed["Body"] = SpyBody(parsed["Body"])
            spies.append(parsed["Body"])

        after_call(api_env.s3, "GetObject", spy)
        assessment = pending_csv(api_env)
        start("tenant-a", assessment.assessment_id)
        (body,) = spies
        assert body.reads == [inventory.MAX_CSV_BYTES + 1]

    def test_a_content_type_mismatch_is_rejected_unread(self, api_env: Any, provider: Any) -> None:
        spies: list[SpyBody] = []

        def spy(parsed: dict[str, Any]) -> None:
            parsed["Body"] = SpyBody(parsed["Body"])
            spies.append(parsed["Body"])

        after_call(api_env.s3, "GetObject", spy)
        assessment = seed_assessment(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), content_type="application/zip")
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response) == {"status": "REJECTED", "message": GENERIC_REJECTION}
        (body,) = spies
        assert body.reads == []
        assert body.closed

    def test_an_oversized_object_is_rejected_unread(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spies: list[SpyBody] = []

        def spy(parsed: dict[str, Any]) -> None:
            parsed["Body"] = SpyBody(parsed["Body"])
            spies.append(parsed["Body"])

        after_call(api_env.s3, "GetObject", spy)
        assessment = pending_csv(api_env)
        monkeypatch.setattr(inventory, "MAX_CSV_BYTES", 10)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response) == {"status": "REJECTED", "message": GENERIC_REJECTION}
        assert spies[0].reads == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"

    def test_an_object_that_outgrows_the_limit_while_streaming_is_rejected(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = pending_csv(api_env, content=csv_bytes(50))
        length = api_env.s3.get_object(Bucket=UPLOAD_BUCKET, Key=assessment.key)["ContentLength"]
        monkeypatch.setattr(inventory, "MAX_CSV_BYTES", length - 1)

        def understate(parsed: dict[str, Any]) -> None:
            parsed["ContentLength"] = 1  # a header that lies about the size

        after_call(api_env.s3, "GetObject", understate)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response)["status"] == "REJECTED"


class TestProcessing:
    def test_a_csv_completes_and_stores_a_result_under_the_tenant_prefix(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env, content=csv_bytes(4))
        response = start("tenant-a", assessment.assessment_id, cost="2500.50")
        assert response["statusCode"] == 200
        assert response_body(response) == {
            "status": "COMPLETED",
            "assessment_id": assessment.assessment_id,
        }
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "COMPLETED"
        prefix = f"results/tenant-a/{assessment.assessment_id}/"
        assert item["result_key"].startswith(prefix)
        assert item["result_key"].endswith(".json")
        assert item["summary"]["servers_total"] == 4
        assert item["summary"]["servers_priced"] == 4
        assert item["customer_presentable"] is False  # the test provider is not the price list
        assert item["pricing_source"] == "test-static"
        stored = json.loads(
            api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])["Body"].read()
        )
        assert stored["assessment_id"] == assessment.assessment_id
        assert stored["tco"]["current_monthly"] == "2500.50"
        assert len(stored["servers"]) == 4

    def test_the_start_response_never_carries_cost_figures(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        body = start("tenant-a", assessment.assessment_id)["body"]
        for word in ("tco", "monthly", "saving", "servers"):
            assert word not in body

    def test_an_rvtools_workbook_is_sized_on_allocated_capacity_and_flagged(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a", content_type=XLSX_TYPE)
        workbook = build_workbook([rvtools_row("a"), rvtools_row("b")])
        put_object(api_env, assessment.key, workbook, content_type=XLSX_TYPE)
        assert response_body(start("tenant-a", assessment.assessment_id))["status"] == "COMPLETED"
        item = item_of(api_env, "tenant-a", assessment)
        assert item["summary"]["servers_sized_on_allocated"] == 2
        assert item["summary"]["low_confidence"] is True

    @pytest.mark.parametrize(
        ("content", "content_type", "expected"),
        [
            (b"name,os\nweb,linux\n", CSV_TYPE, "file:missing_required_columns"),
            (build_workbook([rvtools_row(name="=1+1")]), XLSX_TYPE, "file:formulas_not_allowed"),
            (b"PK\x03\x04" + b"\x00" * 64, XLSX_TYPE, "file:not_an_xlsx"),
        ],
    )
    def test_unreadable_files_become_invalid_with_codes_only(
        self, api_env: Any, provider: Any, content: bytes, content_type: str, expected: str
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a", content_type=content_type)
        put_object(api_env, assessment.key, content, content_type=content_type)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        body = response_body(response)
        assert body["status"] == "INVALID"
        assert body["errors"] == [expected]
        assert item_of(api_env, "tenant-a", assessment)["status"] == "INVALID"

    def test_row_errors_make_the_whole_assessment_invalid_and_name_rows_and_columns(
        self, api_env: Any, provider: Any
    ) -> None:
        content = to_csv([csv_row("ok"), csv_row("bad", vcpu="0"), csv_row("=cmd", memory_gb="x")])
        assessment = pending_csv(api_env, content=content)
        body = response_body(start("tenant-a", assessment.assessment_id))
        assert body["status"] == "INVALID"
        assert body["errors"] == [
            "3:vcpu:out_of_range",
            "4:name:formula_like",
            "4:memory_gb:invalid_number",
        ]
        assert "=cmd" not in json.dumps(body)

    def test_error_lists_are_capped(self, api_env: Any, provider: Any) -> None:
        content = to_csv([csv_row(vcpu="x") for _ in range(500)])
        assessment = pending_csv(api_env, content=content)
        body = response_body(start("tenant-a", assessment.assessment_id))
        assert len(body["errors"]) <= 50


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
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    @pytest.mark.parametrize(
        "body",
        [None, {}, {"current_monthly_cost": "1", "extra": 1}, {"tenant_id": "tenant-b"}, [], "x"],
    )
    def test_the_body_shape_is_strict(self, api_env: Any, provider: Any, body: Any) -> None:
        assessment = pending_csv(api_env)
        assert start("tenant-a", assessment.assessment_id, body=body)["statusCode"] == 400

    def test_the_cost_is_never_logged(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        assessment = pending_csv(api_env)
        start("tenant-a", assessment.assessment_id, cost="7391.27")
        start("tenant-a", assessment.assessment_id, cost="not-a-cost-8472.19")
        assert log_capture.records
        for secret in ("7391", "8472", "7391.27", "not-a-cost"):
            assert secret not in log_capture.text

    def test_a_retry_may_carry_a_different_cost_but_the_first_result_counts(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        start("tenant-a", assessment.assessment_id, cost="1000.00")
        first = item_of(api_env, "tenant-a", assessment)
        api_env.calls.clear()
        start("tenant-a", assessment.assessment_id, cost="9999.00")
        second = item_of(api_env, "tenant-a", assessment)
        assert second["result_key"] == first["result_key"]
        stored = json.loads(
            api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=second["result_key"])["Body"].read()
        )
        assert stored["tco"]["current_monthly"] == "1000.00"


class TestIdempotency:
    def test_a_second_call_after_completion_does_no_work(self, api_env: Any, provider: Any) -> None:
        assessment = pending_csv(api_env)
        first = start("tenant-a", assessment.assessment_id)
        api_env.calls.clear()
        second = start("tenant-a", assessment.assessment_id)
        assert response_body(first) == response_body(second)
        assert api_env.calls.operations == []
        assert len(api_env.s3.list_objects_v2(Bucket=REPORTS_BUCKET).get("Contents", [])) == 1

    def test_the_conditional_transition_decides_which_result_counts(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = pending_csv(api_env)
        real = TenantRepository.transition_status

        def lose_the_race(self: TenantRepository, sk: str, **kwargs: Any) -> bool:
            # Another invocation completes first, with its own result object.
            real(
                self, sk, expected="UPLOAD_PENDING", new="COMPLETED",
                attributes={"result_key": "results/tenant-a/other/winner.json",
                            "customer_presentable": False, "pricing_source": "x"},
            )  # fmt: skip
            return real(self, sk, **kwargs)

        monkeypatch.setattr(TenantRepository, "transition_status", lose_the_race)
        response = start("tenant-a", assessment.assessment_id)
        assert response_body(response)["status"] == "COMPLETED"
        assert item_of(api_env, "tenant-a", assessment)["result_key"].endswith("winner.json")

    def test_a_failure_while_storing_the_result_leaves_the_assessment_pending(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = pending_csv(api_env)
        real_put = api_env.s3.put_object

        def failing_put(**kwargs: Any) -> Any:
            if kwargs.get("Bucket") == REPORTS_BUCKET:
                raise ClientError(
                    {"Error": {"Code": "InternalError", "Message": "SECRET"}}, "PutObject"
                )
            return real_put(**kwargs)

        monkeypatch.setattr(api_env.s3, "put_object", failing_put)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] in (500, 503)
        assert "SECRET" not in response["body"]
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        monkeypatch.setattr(api_env.s3, "put_object", real_put)
        assert response_body(start("tenant-a", assessment.assessment_id))["status"] == "COMPLETED"


class TestBudgetAndPricing:
    def test_too_little_lambda_time_is_a_503_before_any_work(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id, context=FakeContext(1500))
        assert response["statusCode"] == 503
        assert response["headers"]["Retry-After"] == "5"
        assert api_env.calls.operations == []

    @pytest.mark.parametrize("after_operation", ["GetObjectTagging", "GetObject"])
    def test_a_budget_that_runs_out_midway_changes_nothing(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch, after_operation: str
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        assessment = pending_csv(api_env)

        def burn_the_budget(parsed: dict[str, Any]) -> None:
            clock[0] += 30.0

        after_call(api_env.s3, after_operation, burn_the_budget)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.s3.list_objects_v2(Bucket=REPORTS_BUCKET).get("KeyCount", 0) == 0

    def test_a_budget_that_runs_out_after_parsing_stores_nothing(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        assessment = pending_csv(api_env)
        real_parse = inventory.parse_csv

        def slow_parse(data: Any, **kwargs: Any) -> Any:
            clock[0] += 30.0
            return real_parse(data, **kwargs)

        monkeypatch.setattr(inventory, "parse_csv", slow_parse)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.s3.list_objects_v2(Bucket=REPORTS_BUCKET).get("KeyCount", 0) == 0

    def test_without_a_pricing_provider_the_assessment_stays_pending(self, api_env: Any) -> None:
        assessment = pending_csv(api_env)
        api_env.calls.clear()
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert response_body(response)["error"]["code"] == "service_unavailable"
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert "GetObject" not in api_env.calls.operations

    def test_a_snapshot_that_expires_mid_request_is_a_503_and_stores_nothing(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from migrateiq.core.price_snapshot import SnapshotRefusedError

        class Expiring(StaticProvider):
            def assert_fresh(self) -> None:
                raise SnapshotRefusedError("pricing snapshot is stale")

        instance = Expiring()
        monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda: instance)
        assessment = pending_csv(api_env)
        response = start("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.s3.list_objects_v2(Bucket=REPORTS_BUCKET).get("KeyCount", 0) == 0

    def test_a_missing_price_for_every_server_still_completes_as_incomplete(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        windows = StaticProvider(windows=False)
        monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda: windows)
        assessment = pending_csv(api_env, content=to_csv([csv_row("w", os="Windows Server 2022")]))
        assert response_body(start("tenant-a", assessment.assessment_id))["status"] == "COMPLETED"
        summary = item_of(api_env, "tenant-a", assessment)["summary"]
        assert summary["is_complete"] is False
        assert summary["servers_unsized"] == 1


class TestSecretsAndLogs:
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
        start_event = api_event(
            claims={},
            path={"assessment_id": first.assessment_id},
            body={"current_monthly_cost": "1"},
        )
        assessment_start.handler(start_event, FakeContext())
        assert all(r.get("tenant_id") is None for r in log_capture.records[seen:])

    def test_no_content_or_tokens_in_logs(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        content = to_csv([csv_row("CONFIDENTIAL-HOST-NAME"), csv_row("=cmd|' /C calc'!A0")])
        assessment = pending_csv(api_env, content=content)
        start("tenant-a", assessment.assessment_id)
        assert log_capture.records
        for record in log_capture.records:
            assert record["tenant_id"] == "tenant-a"
            assert record["correlation_id"]
        assert "CONFIDENTIAL-HOST-NAME" not in log_capture.text
        assert "calc" not in log_capture.text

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
