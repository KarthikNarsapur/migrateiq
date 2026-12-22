"""Report generation in the worker and the report download handler (T1-4)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from api_helpers import (
    REPORTS_BUCKET,
    FakeContext,
    api_event,
    put_object,
    response_body,
    run_worker,
    seed_assessment,
    seed_queued,
)
from core_helpers import csv_row, to_csv
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.handlers import assessment_worker, report_url
from migrateiq.services import reports
from pricing_stub import StaticProvider, make_presentable
from report_helpers import csv_cells, pdf_text

PRICE_LIST = "aws-price-list"


def download(tenant: str | None, assessment_id: str, report_format: str = "pdf") -> dict[str, Any]:
    event = api_event(
        tenant=tenant, path={"assessment_id": assessment_id, "report_format": report_format}
    )
    event["httpMethod"] = "GET"
    event["resource"] = "/assessments/{assessment_id}/report/{report_format}"
    return report_url.handler(event, FakeContext())


def complete(
    env: Any,
    monkeypatch: pytest.MonkeyPatch,
    tenant: str = "tenant-a",
    *,
    source: str = PRICE_LIST,
    presentable: bool = True,
    cost: str = "1000.00",
    servers: int = 3,
) -> SimpleNamespace:
    """Run a real worker delivery so the stored objects are exactly what production writes."""
    provider = (
        make_presentable(monkeypatch, source) if presentable else StaticProvider(source=source)
    )
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: provider)
    assessment = seed_queued(env, tenant, cost=cost)
    put_object(env, assessment.key, to_csv([csv_row(f"srv-{n}") for n in range(servers)]))
    assert run_worker(tenant, assessment.assessment_id) == {"batchItemFailures": []}
    return assessment


def item_of(env: Any, tenant: str, assessment: SimpleNamespace) -> dict[str, Any]:
    item = TenantRepository(env.table, TenantContext(tenant)).get_item(assessment.sk)
    assert item is not None
    return item


def raw_update(env: Any, tenant: str, assessment: SimpleNamespace, **attributes: Any) -> None:
    """Change an item behind the repository's back, as only a tampering or a bug could."""
    names = {f"#a{i}": name for i, name in enumerate(attributes)}
    values = {f":v{i}": value for i, value in enumerate(attributes.values())}
    env.table.update_item(
        Key={"pk": f"TENANT#{tenant}", "sk": assessment.sk},
        UpdateExpression="SET " + ", ".join(f"#a{i} = :v{i}" for i in range(len(attributes))),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def fetch(env: Any, key: str) -> dict[str, Any]:
    return env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)


# ---------------------------------------------------------------------------
# The worker writes the reports


class TestWorkerWritesReports:
    def test_a_presentable_result_gets_a_pdf_and_a_csv_next_to_it(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        item = item_of(api_env, "tenant-a", assessment)
        prefix = f"results/tenant-a/{assessment.assessment_id}/"
        stem = item["result_key"].removesuffix(".json")
        assert stem.startswith(prefix)
        assert item["report_pdf_key"] == f"{stem}.pdf"
        assert item["report_csv_key"] == f"{stem}.csv"

        puts = {p["Key"]: p for p in api_env.calls.params("PutObject")}
        for key, content_type in (
            (item["report_pdf_key"], "application/pdf"),
            (item["report_csv_key"], "text/csv; charset=utf-8"),
        ):
            put = puts[key]
            assert put["Bucket"] == REPORTS_BUCKET
            assert put["ServerSideEncryption"] == "aws:kms"
            assert put["SSEKMSKeyId"] == api_env.settings.data_kms_key_arn
            assert put["ContentType"] == content_type
            extension = key.rsplit(".", 1)[1]
            name = f"migrateiq-assessment-{assessment.assessment_id}.{extension}"
            assert put["ContentDisposition"] == f'attachment; filename="{name}"'

        pdf = fetch(api_env, item["report_pdf_key"])["Body"].read()
        text = pdf_text(pdf)
        assert "srv-2" in text and assessment.assessment_id in text
        cells = csv_cells(fetch(api_env, item["report_csv_key"])["Body"].read())
        assert ["Current monthly cost", "1000.00 USD"] in cells

    @pytest.mark.parametrize("source", ["fixture", PRICE_LIST, "test-static"])
    def test_a_result_that_is_not_presentable_gets_no_report(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, source: str
    ) -> None:
        assessment = complete(api_env, monkeypatch, source=source, presentable=False)
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "COMPLETED"
        assert item["customer_presentable"] is False
        assert "report_pdf_key" not in item and "report_csv_key" not in item
        keys = [p["Key"] for p in api_env.calls.params("PutObject")]
        assert not [k for k in keys if k.endswith((".pdf", ".csv"))]

    def test_a_negative_saving_is_escaped_in_the_stored_csv(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, cost="1.00")
        item = item_of(api_env, "tenant-a", assessment)
        cells = csv_cells(fetch(api_env, item["report_csv_key"])["Body"].read())
        values = {row[0]: row[1] for row in cells if len(row) == 2}
        assert values["Monthly saving, On-Demand"].startswith("'-")
        for row in cells:
            for cell in row:
                assert cell.lstrip()[:1] not in {"=", "+", "-", "@"}, cell


class TestWorkerReportFailure:
    def test_bad_report_data_fails_fast_without_writing_anything(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        from migrateiq.core.report import ReportDataError
        from migrateiq.services import processing

        def broken(*_: Any, **__: Any) -> Any:
            raise ReportDataError("invalid_amount")

        monkeypatch.setattr(processing, "build_reports", broken)
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        monkeypatch.setattr(
            assessment_worker, "get_pricing_provider", lambda _region: make_presentable(monkeypatch)
        )
        assessment = seed_queued(api_env, "tenant-a")
        put_object(api_env, assessment.key, to_csv([csv_row("secret-host-name")]))
        api_env.calls.clear()
        # First delivery: no retry is requested, the assessment ends FAILED at once.
        assert run_worker("tenant-a", assessment.assessment_id) == {"batchItemFailures": []}
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "FAILED"
        assert item["failed_reason"] == "report_data"
        assert "result_key" not in item and "report_pdf_key" not in item
        assert api_env.calls.params("PutObject") == []
        events = [r for r in log_capture.records if r["message"] == "report_build_failed"]
        assert events and events[0]["reason"] == "invalid_amount"
        assert "secret-host-name" not in log_capture.text
        assert download("tenant-a", assessment.assessment_id)["statusCode"] == 409


# ---------------------------------------------------------------------------
# Download


class TestDownload:
    @pytest.mark.parametrize(
        ("report_format", "content_type"),
        [("pdf", "application/pdf"), ("csv", "text/csv; charset=utf-8")],
    )
    def test_a_short_lived_link_to_exactly_one_object(
        self,
        api_env: Any,
        monkeypatch: pytest.MonkeyPatch,
        report_format: str,
        content_type: str,
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        item = item_of(api_env, "tenant-a", assessment)
        response = download("tenant-a", assessment.assessment_id, report_format)
        assert response["statusCode"] == 200
        body = response_body(response)
        assert set(body) == {"assessment_id", "format", "url", "expires_in"}
        assert body["assessment_id"] == assessment.assessment_id
        assert body["format"] == report_format
        assert body["expires_in"] == 300

        url = urlsplit(body["url"])
        query = parse_qs(url.query)
        assert url.scheme == "https"
        assert url.netloc.startswith(f"{REPORTS_BUCKET}.s3.")
        assert unquote(url.path) == "/" + item[f"report_{report_format}_key"]
        assert query["X-Amz-Expires"] == ["300"]
        assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
        assert query["X-Amz-SignedHeaders"] == ["host"]
        assert query["response-content-type"] == [content_type]
        assert query["response-content-disposition"] == [
            f'attachment; filename="migrateiq-assessment-{assessment.assessment_id}.'
            f'{report_format}"'
        ]
        assert query["response-cache-control"] == ["no-store"]

        headers = response["headers"]
        assert headers["Cache-Control"] == "no-store"
        assert headers["Access-Control-Allow-Origin"] == "https://app.example.test"

    def test_the_link_is_never_logged(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(report_url, "logger", log_capture.logger)
        assessment = complete(api_env, monkeypatch)
        assert download("tenant-a", assessment.assessment_id)["statusCode"] == 200
        assert any(r["message"] == "report_url_issued" for r in log_capture.records)
        assert "X-Amz-Signature" not in log_capture.text
        assert "X-Amz-Security-Token" not in log_capture.text
        assert "https://" not in log_capture.text

    def test_the_object_is_checked_and_nothing_is_read_or_written(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        api_env.calls.clear()
        download("tenant-a", assessment.assessment_id)
        assert "HeadObject" in api_env.calls.operations
        for operation in ("PutObject", "DeleteObject", "ListObjects", "ListObjectsV2"):
            assert operation not in api_env.calls.operations


class TestIsolation:
    def test_another_tenants_assessment_is_a_404_like_an_unknown_one(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        victim = complete(api_env, monkeypatch, tenant="tenant-a")
        api_env.calls.clear()
        foreign = download("tenant-b", victim.assessment_id)
        unknown = download("tenant-b", str(uuid.uuid4()))
        assert foreign["statusCode"] == unknown["statusCode"] == 404
        assert api_env.calls.operations == []

        def without_correlation(response: dict[str, Any]) -> dict[str, Any]:
            body = response_body(response)
            body["error"].pop("correlation_id")
            return body

        assert without_correlation(foreign) == without_correlation(unknown)
        assert victim.assessment_id not in foreign["body"]
        assert "srv-" not in foreign["body"]

    def test_the_tenant_comes_only_from_the_token(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        victim = complete(api_env, monkeypatch, tenant="tenant-a")
        event = api_event(
            tenant="tenant-b",
            path={"assessment_id": victim.assessment_id, "report_format": "pdf"},
            query={"tenant_id": "tenant-a"},
            headers={"X-Tenant-Id": "tenant-a"},
        )
        assert report_url.handler(event, FakeContext())["statusCode"] == 404

    def test_no_tenant_claim_is_a_403(self, api_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        assessment = complete(api_env, monkeypatch)
        assert download(None, assessment.assessment_id)["statusCode"] == 403

    def test_a_report_key_in_another_tenants_prefix_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(report_url, "logger", log_capture.logger)
        victim = complete(api_env, monkeypatch, tenant="tenant-b")
        victim_key = item_of(api_env, "tenant-b", victim)["report_pdf_key"]
        mine = complete(api_env, monkeypatch, tenant="tenant-a")
        raw_update(api_env, "tenant-a", mine, report_pdf_key=victim_key)
        api_env.calls.clear()
        response = download("tenant-a", mine.assessment_id)
        assert response["statusCode"] == 500
        assert response_body(response)["error"]["code"] == "internal_error"
        assert api_env.calls.operations == []
        assert "url" not in response_body(response)
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)

    @pytest.mark.parametrize(
        "make_key",
        [
            lambda a: f"results/tenant-a/{uuid.uuid4()}/x.pdf",  # another assessment
            lambda a: f"results/tenant-a/{a}/",  # the bare prefix
            lambda a: f"results/tenant-a/{a}/x.csv",  # the other format
            lambda a: f"incoming/tenant-a/{a}/x.pdf",
            lambda a: 7,
        ],
    )
    def test_any_key_outside_this_assessment_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, make_key: Any
    ) -> None:
        mine = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", mine, report_pdf_key=make_key(mine.assessment_id))
        api_env.calls.clear()
        assert download("tenant-a", mine.assessment_id)["statusCode"] == 500
        assert api_env.calls.operations == []


class TestRefusals:
    @pytest.mark.parametrize("source", ["fixture", PRICE_LIST])
    def test_a_fixture_priced_result_cannot_be_downloaded(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, source: str
    ) -> None:
        assessment = complete(api_env, monkeypatch, source=source, presentable=False)
        api_env.calls.clear()
        for report_format in ("pdf", "csv"):
            response = download("tenant-a", assessment.assessment_id, report_format)
            assert response["statusCode"] == 503
            assert response_body(response)["error"]["code"] == "service_unavailable"
        assert api_env.calls.operations == []

    @pytest.mark.parametrize(
        "tampered",
        [
            {"customer_presentable": False},
            {"customer_presentable": "true"},
            {"pricing_source": "fixture"},
            {"pricing_source": "AWS-PRICE-LIST"},
        ],
    )
    def test_tampered_flags_are_refused_before_any_s3_call(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, tampered: dict[str, Any]
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, **tampered)
        api_env.calls.clear()
        assert download("tenant-a", assessment.assessment_id)["statusCode"] == 503
        assert api_env.calls.operations == []

    @pytest.mark.parametrize(
        "status", ["UPLOAD_PENDING", "QUEUED", "REJECTED", "INVALID", "FAILED", "EXPIRED"]
    )
    def test_an_assessment_without_a_result_is_a_409(self, api_env: Any, status: str) -> None:
        assessment = seed_assessment(api_env, "tenant-a", status=status)
        api_env.calls.clear()
        response = download("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 409
        assert response_body(response)["error"]["code"] == "conflict"
        assert api_env.calls.operations == []

    def test_an_expired_report_is_a_410(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(report_url, "logger", log_capture.logger)
        assessment = complete(api_env, monkeypatch)
        key = item_of(api_env, "tenant-a", assessment)["report_csv_key"]
        api_env.s3.delete_object(Bucket=REPORTS_BUCKET, Key=key)
        response = download("tenant-a", assessment.assessment_id, "csv")
        assert response["statusCode"] == 410
        assert response_body(response)["error"]["code"] == "result_expired"
        assert any(r["message"] == "result_expired" for r in log_capture.records)
        # The other format is still there and still downloads.
        assert download("tenant-a", assessment.assessment_id, "pdf")["statusCode"] == 200

    def test_a_completed_result_without_a_report_key_is_a_409(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(report_url, "logger", log_capture.logger)
        assessment = complete(api_env, monkeypatch)
        api_env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": assessment.sk},
            UpdateExpression="REMOVE report_pdf_key",
        )
        api_env.calls.clear()
        response = download("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 409
        assert response_body(response)["error"]["code"] == "conflict"
        assert api_env.calls.operations == []
        warnings = [r for r in log_capture.records if r["message"] == "report_not_available"]
        assert warnings and warnings[0]["level"] == "WARNING"
        # The other format still downloads.
        assert download("tenant-a", assessment.assessment_id, "csv")["statusCode"] == 200

    def test_unexpected_object_metadata_is_a_500(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        key = item_of(api_env, "tenant-a", assessment)["report_pdf_key"]
        api_env.s3.put_object(
            Bucket=REPORTS_BUCKET, Key=key, Body=b"<html>", ContentType="text/html"
        )
        response = download("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "url" not in response_body(response)

    def test_other_s3_errors_are_a_generic_500(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from botocore.exceptions import ClientError

        assessment = complete(api_env, monkeypatch)

        def denied(**_: Any) -> Any:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "SECRET"}}, "Head")

        monkeypatch.setattr(api_env.s3, "head_object", denied)
        response = download("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "SECRET" not in response["body"]

    @pytest.mark.parametrize("report_format", ["PDF", "xlsx", "", "pdf ", "../pdf", "json"])
    def test_an_unknown_format_is_a_400(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, report_format: str
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        api_env.calls.clear()
        response = download("tenant-a", assessment.assessment_id, report_format)
        assert response["statusCode"] == 400
        assert api_env.calls.operations == []

    @pytest.mark.parametrize("assessment_id", ["x", "../etc", "ASSESSMENT#1", ""])
    def test_a_bad_assessment_id_is_a_400(self, api_env: Any, assessment_id: str) -> None:
        assert download("tenant-a", assessment_id)["statusCode"] == 400


# ---------------------------------------------------------------------------
# Past TTL and past retention: decided from the item, before any S3 call

FROZEN = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
NOW = int(FROZEN.timestamp())
DAY = 86400


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class TestRetention:
    """As for the result itself (services/results.py): once the lifecycle has removed a report's
    delete marker a HeadObject answers AccessDenied, so age decides and S3 is never asked."""

    @pytest.fixture(autouse=True)
    def _frozen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(reports, "utc_now", lambda: FROZEN)

    def _completed(
        self, env: Any, monkeypatch: pytest.MonkeyPatch, *, completed: datetime, expires: int
    ) -> SimpleNamespace:
        assessment = complete(env, monkeypatch)
        raw_update(env, "tenant-a", assessment, completed_at=_stamp(completed), expires_at=expires)
        env.calls.clear()
        return assessment

    @pytest.mark.parametrize("report_format", ["pdf", "csv"])
    def test_ttl_equal_to_now_is_a_404_without_s3(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, report_format: str
    ) -> None:
        gone = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=1), expires=NOW
        )
        assert download("tenant-a", gone.assessment_id, report_format)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_ttl_one_second_ahead_still_downloads(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fresh = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=1), expires=NOW + 1
        )
        assert download("tenant-a", fresh.assessment_id)["statusCode"] == 200

    @pytest.mark.parametrize("status", ["UPLOAD_PENDING", "REJECTED", "EXPIRED"])
    def test_any_status_past_its_ttl_is_a_404_not_a_409(self, api_env: Any, status: str) -> None:
        gone = seed_assessment(api_env, "tenant-a", status=status, extra={"expires_at": NOW - 60})
        api_env.calls.clear()
        assert download("tenant-a", gone.assessment_id)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_past_ttl_looks_exactly_like_an_unknown_assessment(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        gone = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=1), expires=NOW - 60
        )
        monkeypatch.setattr(report_url, "logger", log_capture.logger)
        unknown = download("tenant-a", str(uuid.uuid4()))
        unknown_logs = list(log_capture.records)
        expired = download("tenant-a", gone.assessment_id)
        expired_logs = log_capture.records[len(unknown_logs) :]

        assert expired["statusCode"] == unknown["statusCode"] == 404
        assert set(expired["headers"]) == set(unknown["headers"])
        strip = {"correlation_id"}
        expired_error = {k: v for k, v in response_body(expired)["error"].items() if k not in strip}
        unknown_error = {k: v for k, v in response_body(unknown)["error"].items() if k not in strip}
        assert expired_error == unknown_error
        assert expired_error["code"] == "not_found"

        def failures(records: list[dict[str, Any]]) -> list[tuple[str, str]]:
            return [
                (r["level"], r["error_code"]) for r in records if r["message"] == "request_failed"
            ]

        assert failures(expired_logs) == failures(unknown_logs) == [("WARNING", "not_found")]
        assert api_env.calls.operations == []

    @pytest.mark.parametrize("report_format", ["pdf", "csv"])
    def test_completed_exactly_retention_ago_is_a_410_without_s3(
        self,
        api_env: Any,
        monkeypatch: pytest.MonkeyPatch,
        log_capture: Any,
        report_format: str,
    ) -> None:
        old = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=30), expires=NOW + DAY
        )
        monkeypatch.setattr(report_url, "logger", log_capture.logger)
        response = download("tenant-a", old.assessment_id, report_format)
        assert response["statusCode"] == 410
        assert response_body(response)["error"]["code"] == "result_expired"
        assert api_env.calls.operations == []
        assert any(r["message"] == "result_expired" for r in log_capture.records)
        assert not any(r["level"] == "ERROR" for r in log_capture.records)

    def test_one_second_inside_retention_still_downloads(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        inside = self._completed(
            api_env,
            monkeypatch,
            completed=FROZEN - timedelta(days=30) + timedelta(seconds=1),
            expires=NOW + DAY,
        )
        assert download("tenant-a", inside.assessment_id)["statusCode"] == 200

    def test_retention_follows_the_configured_days(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=11), expires=NOW + 30 * DAY
        )
        assert download("tenant-a", old.assessment_id)["statusCode"] == 200
        monkeypatch.setenv("RETENTION_DAYS", "10")
        api_env.calls.clear()
        assert download("tenant-a", old.assessment_id)["statusCode"] == 410
        assert api_env.calls.operations == []

    def test_an_item_without_a_ttl_is_still_ended_by_retention(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        legacy = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=31), expires=NOW + DAY
        )
        api_env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": legacy.sk}, UpdateExpression="REMOVE expires_at"
        )
        assert download("tenant-a", legacy.assessment_id)["statusCode"] == 410
        assert api_env.calls.operations == []

    def test_the_ttl_check_comes_before_the_retention_check(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        both = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=40), expires=NOW - DAY
        )
        assert download("tenant-a", both.assessment_id)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_retention_is_decided_before_the_presentable_check(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=31), expires=NOW + DAY
        )
        raw_update(api_env, "tenant-a", old, customer_presentable=False)
        assert download("tenant-a", old.assessment_id)["statusCode"] == 410

    @pytest.mark.parametrize("completed_at", ["", "yesterday", 5])
    def test_an_unreadable_completion_time_fails_closed_without_s3(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, completed_at: Any
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, completed_at=completed_at)
        api_env.calls.clear()
        response = download("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "url" not in response_body(response)
        assert api_env.calls.operations == []
