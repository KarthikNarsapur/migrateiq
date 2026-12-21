"""DELETE /assessments/{assessment_id} (FTR gap G-DATA-6): the handler, the service and isolation.

Negative cross-tenant tests first: another tenant's assessment must be indistinguishable from a
missing one, and nothing of it may be deleted.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    REPORTS_BUCKET,
    UPLOAD_BUCKET,
    FakeContext,
    after_call,
    api_event,
    put_object,
    response_body,
    seed_assessment,
    seed_queued,
)
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.handlers import assessment_delete
from migrateiq.services import deletion
from test_report_url import complete, item_of, raw_update

RESULT_ATTRIBUTES = ("result_key", "report_pdf_key", "report_csv_key")


def delete(tenant: str | None, assessment_id: str, **kwargs: Any) -> dict[str, Any]:
    event = api_event(tenant=tenant, path={"assessment_id": assessment_id}, **kwargs)
    event["httpMethod"] = "DELETE"
    event["resource"] = "/assessments/{assessment_id}"
    return assessment_delete.handler(event, FakeContext())


def stored(env: Any, tenant: str, assessment: SimpleNamespace) -> dict[str, Any] | None:
    return TenantRepository(env.table, TenantContext(tenant)).get_item(assessment.sk)


def exists(env: Any, bucket: str, key: str) -> bool:
    try:
        env.s3.head_object(Bucket=bucket, Key=key)
    except ClientError:
        return False
    return True


def object_keys(env: Any, tenant: str, assessment: SimpleNamespace) -> list[tuple[str, str]]:
    item = item_of(env, tenant, assessment)
    keys = [(UPLOAD_BUCKET, item["upload_key"])]
    keys += [(REPORTS_BUCKET, item[name]) for name in RESULT_ATTRIBUTES if name in item]
    return keys


def without_correlation(body: dict[str, Any]) -> dict[str, Any]:
    error = dict(body["error"])
    error.pop("correlation_id")
    return error


def finished(env: Any, tenant: str, status: str) -> SimpleNamespace:
    """A terminal assessment whose upload window closed long ago, with its upload stored."""
    assessment = seed_assessment(env, tenant, status=status)
    put_object(env, assessment.key, b"vm,cpu\n")
    return assessment


# ---------------------------------------------------------------------------
# Cross-tenant: indistinguishable from missing, and nothing deleted


class TestCrossTenant:
    def test_another_tenants_assessment_is_a_404_like_a_missing_one(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        victim = complete(api_env, monkeypatch, "tenant-a")
        keys = object_keys(api_env, "tenant-a", victim)
        api_env.calls.clear()

        foreign = delete("tenant-b", victim.assessment_id)
        missing = delete("tenant-b", str(uuid.uuid4()))

        assert foreign["statusCode"] == missing["statusCode"] == 404
        assert without_correlation(response_body(foreign)) == without_correlation(
            response_body(missing)
        )
        assert set(foreign["headers"]) == set(missing["headers"])
        assert "DeleteObject" not in api_env.calls.operations
        assert stored(api_env, "tenant-a", victim) is not None
        assert all(exists(api_env, bucket, key) for bucket, key in keys)

    def test_the_same_id_in_two_tenants_deletes_only_the_callers(self, api_env: Any) -> None:
        shared_id = str(uuid.uuid4())
        a = seed_assessment(api_env, "tenant-a", status="FAILED", assessment_id=shared_id)
        b = seed_assessment(api_env, "tenant-b", status="FAILED", assessment_id=shared_id)
        put_object(api_env, a.key, b"a")
        put_object(api_env, b.key, b"b")

        assert delete("tenant-b", shared_id)["statusCode"] == 200

        assert stored(api_env, "tenant-b", b) is None
        assert not exists(api_env, UPLOAD_BUCKET, b.key)
        assert stored(api_env, "tenant-a", a) is not None
        assert exists(api_env, UPLOAD_BUCKET, a.key)

    def test_a_tenant_in_the_body_query_or_headers_is_ignored(self, api_env: Any) -> None:
        victim = finished(api_env, "tenant-a", "FAILED")
        response = delete(
            "tenant-b",
            victim.assessment_id,
            body={"tenant_id": "tenant-a"},
            query={"tenant_id": "tenant-a"},
            headers={"X-Tenant-Id": "tenant-a"},
        )
        assert response["statusCode"] == 404
        assert stored(api_env, "tenant-a", victim) is not None

    def test_a_stored_key_outside_the_assessment_prefix_deletes_nothing(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(assessment_delete, "logger", log_capture.logger)
        own = complete(api_env, monkeypatch, "tenant-a")
        other = complete(api_env, monkeypatch, "tenant-b")
        foreign_key = item_of(api_env, "tenant-b", other)["report_pdf_key"]
        raw_update(api_env, "tenant-a", own, report_pdf_key=foreign_key)
        api_env.calls.clear()

        response = delete("tenant-a", own.assessment_id)

        assert response["statusCode"] == 500
        assert "DeleteObject" not in api_env.calls.operations
        assert exists(api_env, REPORTS_BUCKET, foreign_key)
        assert stored(api_env, "tenant-a", own) is not None
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)
        assert foreign_key not in response["body"]

    @pytest.mark.parametrize("attribute", ["upload_key", *RESULT_ATTRIBUTES])
    def test_every_key_attribute_is_checked(self, api_env: Any, attribute: str) -> None:
        own = finished(api_env, "tenant-a", "COMPLETED")
        raw_update(api_env, "tenant-a", own, **{attribute: f"results/tenant-b/{uuid.uuid4()}/x"})
        api_env.calls.clear()
        assert delete("tenant-a", own.assessment_id)["statusCode"] == 500
        assert "DeleteObject" not in api_env.calls.operations


# ---------------------------------------------------------------------------
# The happy path


class TestDelete:
    def test_a_completed_assessment_loses_its_item_upload_result_and_reports(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(assessment_delete, "logger", log_capture.logger)
        assessment = complete(api_env, monkeypatch)
        keys = object_keys(api_env, "tenant-a", assessment)
        assert len(keys) == 4
        api_env.calls.clear()

        response = delete("tenant-a", assessment.assessment_id)

        assert response["statusCode"] == 200
        assert response_body(response) == {
            "assessment_id": assessment.assessment_id,
            "deleted": True,
        }
        assert response["headers"]["Access-Control-Allow-Origin"] == api_env.settings.allowed_origin
        assert stored(api_env, "tenant-a", assessment) is None
        # Only deletes: no listing, no reads of the content.
        assert set(api_env.calls.operations) == {"DeleteObject"}
        deleted = {(p["Bucket"], p["Key"]) for p in api_env.calls.params("DeleteObject")}
        assert deleted == set(keys)
        assert not any(exists(api_env, bucket, key) for bucket, key in keys)

        events = [r for r in log_capture.records if r["message"] == "assessment_deleted"]
        assert len(events) == 1
        assert events[0]["assessment_id"] == assessment.assessment_id
        assert events[0]["correlation_id"]
        for _bucket, key in keys:
            assert key not in log_capture.text
        assert "servers.csv" not in log_capture.text

    def test_the_upload_gets_a_delete_marker_in_the_versioned_bucket(self, api_env: Any) -> None:
        assessment = finished(api_env, "tenant-a", "INVALID")
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200
        versions = api_env.s3.list_object_versions(Bucket=UPLOAD_BUCKET, Prefix=assessment.key)
        assert [m["IsLatest"] for m in versions.get("DeleteMarkers", [])] == [True]

    @pytest.mark.parametrize("status", ["COMPLETED", "REJECTED", "INVALID", "FAILED", "EXPIRED"])
    def test_every_terminal_status_can_be_deleted(self, api_env: Any, status: str) -> None:
        assessment = finished(api_env, "tenant-a", status)
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200
        assert stored(api_env, "tenant-a", assessment) is None
        assert not exists(api_env, UPLOAD_BUCKET, assessment.key)

    def test_a_pending_upload_whose_form_has_expired_can_be_deleted(self, api_env: Any) -> None:
        # seed_assessment creates it days ago: the pre-signed form is long expired.
        assessment = finished(api_env, "tenant-a", "UPLOAD_PENDING")
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200
        assert stored(api_env, "tenant-a", assessment) is None

    def test_missing_objects_do_not_block_the_delete(self, api_env: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a", status="FAILED")  # never uploaded
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200
        assert stored(api_env, "tenant-a", assessment) is None

    def test_a_second_delete_is_a_404(self, api_env: Any) -> None:
        assessment = finished(api_env, "tenant-a", "FAILED")
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 404


# ---------------------------------------------------------------------------
# Refusals


class TestRefusals:
    def test_a_queued_assessment_is_a_409_and_nothing_is_deleted(self, api_env: Any) -> None:
        assessment = seed_queued(api_env, "tenant-a")
        put_object(api_env, assessment.key, b"x")
        api_env.calls.clear()
        response = delete("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 409
        assert response_body(response)["error"]["code"] == "conflict"
        assert "DeleteObject" not in api_env.calls.operations
        assert stored(api_env, "tenant-a", assessment) is not None
        assert exists(api_env, UPLOAD_BUCKET, assessment.key)

    def test_a_pending_upload_whose_form_is_still_valid_is_a_409(self, api_env: Any) -> None:
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        assessment = seed_assessment(api_env, "tenant-a", extra={"created_at": now})
        api_env.calls.clear()
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 409
        assert "DeleteObject" not in api_env.calls.operations
        assert stored(api_env, "tenant-a", assessment) is not None

    def test_a_pending_upload_with_an_unreadable_creation_time_is_a_409(self, api_env: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a", extra={"created_at": "yesterday"})
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 409

    def test_the_upload_window_ends_with_the_form_expiry_plus_a_margin(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)
        assessment = seed_assessment(
            api_env, "tenant-a", extra={"created_at": "2026-12-21T10:00:00Z"}
        )
        monkeypatch.setattr(deletion, "utc_now", lambda: created + timedelta(seconds=359))
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 409
        monkeypatch.setattr(deletion, "utc_now", lambda: created + timedelta(seconds=360))
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200

    def test_an_item_past_its_ttl_is_a_404(self, api_env: Any) -> None:
        assessment = finished(api_env, "tenant-a", "FAILED")
        raw_update(api_env, "tenant-a", assessment, expires_at=int(time.time()) - 1)
        api_env.calls.clear()
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 404
        assert "DeleteObject" not in api_env.calls.operations

    def test_an_unknown_status_is_a_500(self, api_env: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a", status="SOMETHING_ELSE")
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 500
        assert stored(api_env, "tenant-a", assessment) is not None

    @pytest.mark.parametrize(
        "bad", ["not-a-uuid", "../x", "0B9F1C1E-4A6E-4F37-9A43-5D5A2B1C9E10", ""]
    )
    def test_a_malformed_id_is_a_400(self, api_env: Any, bad: str) -> None:
        assert delete("tenant-a", bad)["statusCode"] == 400

    def test_no_tenant_claim_is_a_403(self, api_env: Any) -> None:
        assessment = finished(api_env, "tenant-a", "FAILED")
        response = delete(None, assessment.assessment_id)
        assert response["statusCode"] == 403
        assert stored(api_env, "tenant-a", assessment) is not None

    def test_errors_are_generic_with_a_correlation_id(self, api_env: Any) -> None:
        body = response_body(delete("tenant-a", str(uuid.uuid4())))
        assert set(body["error"]) == {"code", "message", "correlation_id"}
        assert body["error"]["message"] == "Resource not found"


# ---------------------------------------------------------------------------
# Partial failures stay retryable


class TestPartialFailure:
    def test_an_s3_failure_keeps_the_item_and_a_retry_finishes(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        keys = object_keys(api_env, "tenant-a", assessment)
        failures = {"left": 1}

        def fail_once(params: dict[str, Any], **_: Any) -> None:
            if failures["left"] and params["Bucket"] == REPORTS_BUCKET:
                failures["left"] -= 1
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject")

        api_env.s3.meta.events.register("provide-client-params.s3.DeleteObject", fail_once)

        response = delete("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "AccessDenied" not in response["body"]
        assert stored(api_env, "tenant-a", assessment) is not None

        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200
        assert stored(api_env, "tenant-a", assessment) is None
        assert not any(exists(api_env, bucket, key) for bucket, key in keys)

    def test_a_status_change_during_the_delete_is_a_409_and_keeps_the_item(
        self, api_env: Any
    ) -> None:
        assessment = finished(api_env, "tenant-a", "UPLOAD_PENDING")
        # A concurrent start moves it on after the objects are deleted.
        after_call(
            api_env.s3,
            "DeleteObject",
            lambda _: raw_update(api_env, "tenant-a", assessment, status="QUEUED"),
        )
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 409
        item = stored(api_env, "tenant-a", assessment)
        assert item is not None
        assert item["status"] == "QUEUED"

    def test_an_s3_failure_is_logged_with_the_error_code_only(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(assessment_delete, "logger", log_capture.logger)
        assessment = finished(api_env, "tenant-a", "FAILED")

        def deny(params: dict[str, Any], **_: Any) -> None:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "m"}}, "DeleteObject")

        api_env.s3.meta.events.register("provide-client-params.s3.DeleteObject", deny)
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 500
        (event,) = [r for r in log_capture.records if r["message"] == "object_delete_failed"]
        assert event["error_code"] == "AccessDenied"
        assert assessment.key not in log_capture.text
        assert UPLOAD_BUCKET not in log_capture.text

    def test_an_item_deleted_concurrently_is_a_404(self, api_env: Any) -> None:
        assessment = finished(api_env, "tenant-a", "FAILED")
        # A concurrent DELETE removes the item after this one deleted the objects.
        after_call(
            api_env.s3,
            "DeleteObject",
            lambda _: TenantRepository(api_env.table, TenantContext("tenant-a")).delete_item(
                assessment.sk
            ),
        )
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 404


# ---------------------------------------------------------------------------
# A fast terminal state while the upload form is still valid


class TestUploadWindowForEveryStatus:
    @pytest.mark.parametrize("status", ["COMPLETED", "REJECTED", "INVALID", "FAILED", "EXPIRED"])
    def test_a_recent_terminal_assessment_is_a_409_and_nothing_is_deleted(
        self, api_env: Any, status: str
    ) -> None:
        recent = (datetime.now(UTC) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        assessment = seed_assessment(
            api_env, "tenant-a", status=status, extra={"created_at": recent}
        )
        put_object(api_env, assessment.key, b"x")
        api_env.calls.clear()
        response = delete("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 409
        assert "DeleteObject" not in api_env.calls.operations
        assert stored(api_env, "tenant-a", assessment) is not None
        assert exists(api_env, UPLOAD_BUCKET, assessment.key)

    def test_a_completed_assessment_can_be_deleted_once_the_window_closes(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)
        assessment = seed_assessment(
            api_env, "tenant-a", status="COMPLETED", extra={"created_at": "2026-12-21T10:00:00Z"}
        )
        monkeypatch.setattr(deletion, "utc_now", lambda: created + timedelta(seconds=359))
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 409
        monkeypatch.setattr(deletion, "utc_now", lambda: created + timedelta(seconds=360))
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 200


# ---------------------------------------------------------------------------
# Stored keys must be exactly the shape the code writes


def _bad_keys(assessment_id: str) -> list[tuple[str, str]]:
    upload = f"incoming/tenant-a/{assessment_id}/"
    results = f"results/tenant-a/{assessment_id}/"
    u = str(uuid.uuid4())
    return [
        ("upload_key", f"{upload}../{u}"),
        ("upload_key", f"{upload}{u}/../../tenant-b/x"),
        ("upload_key", f"{upload}/{u}"),
        ("upload_key", f"/{upload}{u}"),
        ("upload_key", f"{upload}{u}/extra"),
        ("upload_key", f"{upload}{u.upper()}"),
        ("upload_key", f"{upload}{u}.csv"),
        ("upload_key", f"{upload}not-a-uuid"),
        ("result_key", f"{results}{u}.pdf"),
        ("result_key", f"{results}{u}"),
        ("result_key", f"{results}..{u}.json"),
        ("report_pdf_key", f"{results}{u}.csv"),
        ("report_csv_key", f"{results}{u}.pdf"),
        ("report_pdf_key", f"{results}sub/{u}.pdf"),
        ("report_csv_key", f"{upload}{u}.csv"),
        ("report_csv_key", f"{results}{u}.csv\n"),
    ]


class TestStrictKeyShapes:
    @pytest.mark.parametrize("index", range(16))
    def test_a_key_of_any_other_shape_deletes_nothing(self, api_env: Any, index: int) -> None:
        assessment = finished(api_env, "tenant-a", "COMPLETED")
        attribute, key = _bad_keys(assessment.assessment_id)[index]
        raw_update(api_env, "tenant-a", assessment, **{attribute: key})
        api_env.calls.clear()
        assert delete("tenant-a", assessment.assessment_id)["statusCode"] == 500
        assert "DeleteObject" not in api_env.calls.operations
        assert stored(api_env, "tenant-a", assessment) is not None

    def test_the_shapes_the_code_writes_are_accepted(self) -> None:
        aid, u = str(uuid.uuid4()), str(uuid.uuid4())
        upload = f"incoming/tenant-a/{aid}/"
        results = f"results/tenant-a/{aid}/"
        assert deletion._exact_key(f"{upload}{u}", upload, None)
        for extension in ("json", "pdf", "csv"):
            assert deletion._exact_key(f"{results}{u}.{extension}", results, extension)
        assert not deletion._exact_key(f"{results}{u}xjson", results, "json")
