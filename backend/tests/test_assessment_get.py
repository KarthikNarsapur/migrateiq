from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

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
from migrateiq.handlers import assessment_get, assessment_worker
from migrateiq.services import results
from pricing_stub import StaticProvider, make_presentable

PRICE_LIST = "aws-price-list"


def get(tenant: str, assessment_id: str, **event_kwargs: Any) -> dict[str, Any]:
    event = api_event(tenant=tenant, path={"assessment_id": assessment_id}, **event_kwargs)
    event["httpMethod"] = "GET"
    return assessment_get.handler(event, FakeContext())


def complete(
    env: Any,
    monkeypatch: pytest.MonkeyPatch,
    tenant: str = "tenant-a",
    *,
    source: str = PRICE_LIST,
    servers: int = 3,
    savings_plan: bool = True,
) -> SimpleNamespace:
    """Run a real worker delivery so the stored result is exactly what production code writes."""
    provider = (
        make_presentable(monkeypatch, source)
        if source == PRICE_LIST
        else StaticProvider(source=source)
    )
    provider._savings_plan = savings_plan
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: provider)
    assessment = seed_queued(env, tenant)
    put_object(env, assessment.key, to_csv([csv_row(f"srv-{n}") for n in range(servers)]))
    assert run_worker(tenant, assessment.assessment_id) == {"batchItemFailures": []}
    return assessment


def raw_update(env: Any, tenant: str, assessment: SimpleNamespace, **attributes: Any) -> None:
    """Change an item behind the repository's back, as only a tampering or a bug could."""
    names = {f"#a{i}": name for i, name in enumerate(attributes)}
    values = {f":v{i}": value for i, value in enumerate(attributes.values())}
    expression = "SET " + ", ".join(f"#a{i} = :v{i}" for i in range(len(attributes)))
    env.table.update_item(
        Key={"pk": f"TENANT#{tenant}", "sk": assessment.sk},
        UpdateExpression=expression,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


class TestCompleted:
    def test_a_presentable_result_is_returned_in_full(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=3)
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        body = response_body(response)
        assert body["status"] == "COMPLETED"
        assert body["assessment_id"] == assessment.assessment_id
        assert body["summary"]["servers_total"] == 3
        assert body["tco"]["current_monthly"] == "1000.00"
        assert body["tco"]["customer_presentable"] is True
        assert body["tco"]["pricing_source"] == PRICE_LIST
        assert [s["name"] for s in body["servers"]] == ["srv-0", "srv-1", "srv-2"]
        assert body["servers"][0]["instance_type"]

    def test_no_savings_plan_rates_means_no_savings_plan_figures(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=3, savings_plan=False)
        body = response_body(get("tenant-a", assessment.assessment_id))
        tco = body["tco"]
        assert tco["savings_plan_available"] is False
        assert "Price List API" in tco["savings_plan_unavailable_reason"]
        for name in (
            "aws_one_year_sp_monthly",
            "saving_one_year_sp_monthly",
            "saving_one_year_sp_pct",
            "saving_one_year_sp_annual",
            "cheaper_on_aws_one_year_sp",
        ):
            assert tco[name] is None, name
        assert tco["servers_without_sp_rate"] == 3
        assert body["summary"]["servers_without_sp_rate"] == 3
        assert tco["aws_on_demand_monthly"]
        assert all(s["one_year_sp_monthly"] is None for s in body["servers"])

    def test_savings_plan_figures_are_kept_when_every_server_has_a_rate(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=2)
        body = response_body(get("tenant-a", assessment.assessment_id))
        assert body["tco"]["savings_plan_available"] is True
        assert body["tco"]["aws_one_year_sp_monthly"] is not None
        assert all(s["one_year_sp_monthly"] for s in body["servers"])

    def test_a_result_stored_with_the_old_fallback_figures_is_suppressed(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=2, savings_plan=False)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        assert item is not None
        stored = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])["Body"].read()
        document = json.loads(stored)
        tco = document["tco"]
        for name in ("savings_plan_available", "savings_plan_unavailable_reason"):
            tco.pop(name)
        tco["aws_one_year_sp_monthly"] = tco["aws_on_demand_monthly"]
        tco["saving_one_year_sp_pct"] = tco["saving_on_demand_pct"]
        for entry in document["servers"]:
            entry["one_year_sp_monthly"] = entry["on_demand_monthly"]
        api_env.s3.put_object(
            Bucket=REPORTS_BUCKET, Key=item["result_key"], Body=json.dumps(document).encode()
        )
        body = response_body(get("tenant-a", assessment.assessment_id))
        assert body["tco"]["aws_one_year_sp_monthly"] is None
        assert body["tco"]["saving_one_year_sp_pct"] is None
        assert body["tco"]["savings_plan_available"] is False
        assert all(s["one_year_sp_monthly"] is None for s in body["servers"])

    def test_response_headers(self, api_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        assessment = complete(api_env, monkeypatch)
        headers = get("tenant-a", assessment.assessment_id)["headers"]
        assert headers["Cache-Control"] == "no-store"
        assert headers["Access-Control-Allow-Origin"] == "https://app.example.test"
        assert headers["X-Correlation-Id"]

    def test_a_five_thousand_server_result_fits_the_response_limit(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=5000)
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        size = len(response["body"].encode())
        assert len(response_body(response)["servers"]) == 5000
        assert size < 5_000_000, f"response is {size} bytes"


class TestRuleThirteen:
    """No figure derived from a non-production price source may reach a customer."""

    def test_fixture_or_unknown_sources_are_refused_and_nothing_is_read(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, source="test-static")
        api_env.calls.clear()
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert response_body(response)["error"]["code"] == "service_unavailable"
        assert api_env.calls.operations == []  # the stored result was never even read
        for word in ("tco", "monthly", "servers", "1000"):
            assert word not in response["body"]

    def test_the_fixture_source_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, source="fixture")
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 503

    @pytest.mark.parametrize(
        "tampered",
        [
            {"customer_presentable": False},
            {"customer_presentable": "true"},
            {"customer_presentable": 1},
            {"pricing_source": "fixture"},
            {"pricing_source": "AWS-PRICE-LIST"},
            {"pricing_source": "aws-price-list "},
        ],
    )
    def test_tampered_or_mismatched_flags_are_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, tampered: dict[str, Any]
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, **tampered)
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 503

    @pytest.mark.parametrize("missing", ["customer_presentable", "pricing_source"])
    def test_a_missing_flag_is_a_refusal_not_a_default(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, missing: str
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        api_env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": assessment.sk},
            UpdateExpression="REMOVE #a",
            ExpressionAttributeNames={"#a": missing},
        )
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 503

    def test_a_stored_document_that_disagrees_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        assert item is not None
        stored = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])["Body"].read()
        document = json.loads(stored)
        document["tco"]["customer_presentable"] = False
        api_env.s3.put_object(
            Bucket=REPORTS_BUCKET, Key=item["result_key"], Body=json.dumps(document).encode()
        )
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 503


class TestCrossTenant:
    def test_another_tenants_result_is_a_404_and_nothing_is_read(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        theirs = complete(api_env, monkeypatch, tenant="tenant-b")
        api_env.calls.clear()
        response = get("tenant-a", theirs.assessment_id)
        assert response["statusCode"] == 404
        assert api_env.calls.operations == []
        assert "srv-0" not in response["body"]

    def test_a_spoofed_tenant_elsewhere_does_not_reach_another_tenants_data(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        theirs = complete(api_env, monkeypatch, tenant="tenant-b")
        response = get(
            "tenant-a", theirs.assessment_id,
            headers={"X-Tenant-Id": "tenant-b"}, query={"tenant_id": "tenant-b"},
        )  # fmt: skip
        assert response["statusCode"] == 404

    def test_a_result_key_pointing_into_another_tenants_prefix_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        victim = complete(api_env, monkeypatch, tenant="tenant-b")
        victim_item = TenantRepository(api_env.table, TenantContext("tenant-b")).get_item(victim.sk)
        mine = complete(api_env, monkeypatch, tenant="tenant-a")
        raw_update(api_env, "tenant-a", mine, result_key=victim_item["result_key"])  # type: ignore[index]
        api_env.calls.clear()
        response = get("tenant-a", mine.assessment_id)
        assert response["statusCode"] == 500
        assert api_env.calls.operations == []
        assert "srv-0" not in response["body"]
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)

    def test_a_result_for_a_different_assessment_of_the_same_tenant_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = complete(api_env, monkeypatch)
        second = complete(api_env, monkeypatch)
        first_item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(first.sk)
        raw_update(api_env, "tenant-a", second, result_key=first_item["result_key"])  # type: ignore[index]
        assert get("tenant-a", second.assessment_id)["statusCode"] == 500


class TestOtherStatuses:
    def test_unknown_and_malformed_ids(self, api_env: Any) -> None:
        assert get("tenant-a", str(uuid.uuid4()))["statusCode"] == 404
        assert get("tenant-a", "not-a-uuid")["statusCode"] == 400

    def test_pending(self, api_env: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a")
        assert response_body(get("tenant-a", assessment.assessment_id)) == {"status": "PENDING"}

    def test_rejected_is_generic(self, api_env: Any) -> None:
        assessment = seed_assessment(
            api_env, "tenant-a", status="REJECTED", extra={"rejected_reason": "scan_not_clean"}
        )
        body = response_body(get("tenant-a", assessment.assessment_id))
        assert body == {"status": "REJECTED", "message": "The file could not be accepted."}

    def test_invalid_returns_codes_only(self, api_env: Any) -> None:
        assessment = seed_assessment(
            api_env, "tenant-a", status="INVALID", extra={"error_codes": ["3:vcpu:out_of_range"]}
        )
        body = response_body(get("tenant-a", assessment.assessment_id))
        assert body == {"status": "INVALID", "errors": ["3:vcpu:out_of_range"]}

    @pytest.mark.parametrize("status", ["PROCESSING", "weird", "", "completed"])
    def test_an_unknown_status_is_a_generic_500(self, api_env: Any, status: str) -> None:
        assessment = seed_assessment(api_env, "tenant-a", status="UPLOAD_PENDING")
        raw_update(api_env, "tenant-a", assessment, status=status)
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert status not in response["body"] or status == ""


def _days_ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _no_result_reads(env: Any, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record every reports-bucket read so a test can assert that none happened."""
    reads: list[dict[str, Any]] = []
    real = env.s3.get_object

    def recording(**kwargs: Any) -> Any:
        if kwargs.get("Bucket") == REPORTS_BUCKET:
            reads.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(env.s3, "get_object", recording)
    return reads


class TestRetention:
    """Past retention the result is gone on purpose. S3 is not asked, because about 30 days after
    the lifecycle expires a result its delete marker is removed too, and without ListBucket a read
    then answers AccessDenied, which must stay a 500 and so cannot be the signal."""

    def test_inside_retention_the_result_is_returned(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(
            api_env,
            "tenant-a",
            assessment,
            completed_at=_days_ago(29),
            expires_at=int(time.time()) + 86400,
        )
        reads = _no_result_reads(api_env, monkeypatch)
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        assert response_body(response)["status"] == "COMPLETED"
        assert len(reads) == 1

    @pytest.mark.parametrize("expires_in_days", [None, 30])
    def test_past_retention_is_410_without_reading_s3(
        self,
        api_env: Any,
        monkeypatch: pytest.MonkeyPatch,
        log_capture: Any,
        expires_in_days: int | None,
    ) -> None:
        """None: an item whose TTL attribute is missing (written before the attribute was fixed).
        30: TTL still in the future, for example after RETENTION_DAYS was shortened."""
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, completed_at=_days_ago(31))
        if expires_in_days is None:
            api_env.table.update_item(
                Key={"pk": "TENANT#tenant-a", "sk": assessment.sk},
                UpdateExpression="REMOVE expires_at",
            )
        else:
            raw_update(
                api_env,
                "tenant-a",
                assessment,
                expires_at=int(time.time()) + expires_in_days * 86400,
            )
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        reads = _no_result_reads(api_env, monkeypatch)

        response = get("tenant-a", assessment.assessment_id)

        assert response["statusCode"] == 410
        assert response_body(response)["error"]["code"] == "result_expired"
        assert reads == []
        assert any(r["message"] == "result_expired" for r in log_capture.records)
        assert not any(r["level"] == "ERROR" for r in log_capture.records)

    def test_retention_follows_the_configured_days(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, completed_at=_days_ago(11))
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 200
        monkeypatch.setenv("RETENTION_DAYS", "10")
        reads = _no_result_reads(api_env, monkeypatch)
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 410
        assert reads == []

    def test_past_retention_never_presentable_is_still_a_503(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, source="test-static")
        raw_update(api_env, "tenant-a", assessment, completed_at=_days_ago(31))
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 503

    @pytest.mark.parametrize("completed_at", ["", "yesterday", 5])
    def test_an_unreadable_completion_time_is_a_500_and_nothing_is_read(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, completed_at: Any
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, completed_at=completed_at)
        reads = _no_result_reads(api_env, monkeypatch)
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 500
        assert reads == []

    def test_access_denied_inside_retention_is_not_reported_as_expired(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)

        def denied(**kwargs: Any) -> Any:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "GetObject")

        monkeypatch.setattr(api_env.s3, "get_object", denied)
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 500
        assert not any(r["message"] == "result_expired" for r in log_capture.records)


class TestTtlLag:
    """DynamoDB deletes expired items within a few days, not at once. AWS recommends treating an
    item whose TTL has passed as gone, so it reads as an unknown assessment."""

    @pytest.mark.parametrize("seconds_ago", [1, 86400 * 3])
    def test_a_completed_item_past_its_ttl_is_404_and_nothing_is_read(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, seconds_ago: int
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        raw_update(api_env, "tenant-a", assessment, expires_at=int(time.time()) - seconds_ago)
        reads = _no_result_reads(api_env, monkeypatch)
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 404
        assert response_body(response)["error"]["code"] == "not_found"
        assert reads == []

    @pytest.mark.parametrize("status", ["UPLOAD_PENDING", "QUEUED", "REJECTED", "EXPIRED"])
    def test_any_status_past_its_ttl_is_404(self, api_env: Any, status: str) -> None:
        assessment = seed_assessment(
            api_env, "tenant-a", status=status, extra={"expires_at": int(time.time()) - 60}
        )
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 404

    def test_past_ttl_looks_exactly_like_an_unknown_assessment(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        gone = seed_assessment(
            api_env, "tenant-a", status="REJECTED", extra={"expires_at": int(time.time()) - 60}
        )
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        unknown = get("tenant-a", str(uuid.uuid4()))
        unknown_logs = list(log_capture.records)
        expired = get("tenant-a", gone.assessment_id)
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

    def test_a_future_ttl_is_still_readable(self, api_env: Any) -> None:
        assessment = seed_assessment(
            api_env, "tenant-a", extra={"expires_at": int(time.time()) + 3600}
        )
        assert response_body(get("tenant-a", assessment.assessment_id)) == {"status": "PENDING"}


FROZEN = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
DAY = 86400


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class TestBoundaries:
    """The clock is frozen so the exact second of expiry can be tested."""

    @pytest.fixture(autouse=True)
    def _frozen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(results, "utc_now", lambda: FROZEN)

    def _completed(
        self, env: Any, monkeypatch: pytest.MonkeyPatch, *, completed: datetime, expires: int
    ) -> SimpleNamespace:
        assessment = complete(env, monkeypatch)
        raw_update(env, "tenant-a", assessment, completed_at=_stamp(completed), expires_at=expires)
        return assessment

    def test_ttl_equal_to_now_is_gone(self, api_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        now = int(FROZEN.timestamp())
        fresh = FROZEN - timedelta(days=1)
        at_ttl = self._completed(api_env, monkeypatch, completed=fresh, expires=now)
        assert get("tenant-a", at_ttl.assessment_id)["statusCode"] == 404

    def test_ttl_one_second_ahead_is_readable(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = int(FROZEN.timestamp())
        fresh = FROZEN - timedelta(days=1)
        before = self._completed(api_env, monkeypatch, completed=fresh, expires=now + 1)
        assert get("tenant-a", before.assessment_id)["statusCode"] == 200

    def test_completed_exactly_retention_ago_is_410(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        far = int(FROZEN.timestamp()) + DAY
        at_limit = self._completed(
            api_env, monkeypatch, completed=FROZEN - timedelta(days=30), expires=far
        )
        assert get("tenant-a", at_limit.assessment_id)["statusCode"] == 410

    def test_one_second_inside_retention_is_readable(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        far = int(FROZEN.timestamp()) + DAY
        inside = self._completed(
            api_env,
            monkeypatch,
            completed=FROZEN - timedelta(days=30) + timedelta(seconds=1),
            expires=far,
        )
        assert get("tenant-a", inside.assessment_id)["statusCode"] == 200

    def test_the_ttl_check_comes_before_the_retention_check(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        both = self._completed(
            api_env,
            monkeypatch,
            completed=FROZEN - timedelta(days=40),
            expires=int(FROZEN.timestamp()) - DAY,
        )
        reads = _no_result_reads(api_env, monkeypatch)
        assert get("tenant-a", both.assessment_id)["statusCode"] == 404
        assert reads == []


class TestStoredResultProblems:
    def test_a_result_that_has_expired_is_gone_not_broken(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        """A correctly prefixed key that no longer exists: the lifecycle removed it."""
        assessment = complete(api_env, monkeypatch)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        key = item["result_key"]  # type: ignore[index]
        api_env.s3.delete_object(Bucket=REPORTS_BUCKET, Key=key)
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)

        response = get("tenant-a", assessment.assessment_id)

        assert response["statusCode"] == 410
        error = response_body(response)["error"]
        assert error["code"] == "result_expired"
        assert "no longer available" in error["message"]
        assert error["correlation_id"]
        assert "Retry-After" not in response["headers"]  # retrying cannot bring it back
        assert response["headers"]["Cache-Control"] == "no-store"
        events = [r for r in log_capture.records if r["message"] == "result_expired"]
        assert len(events) == 1
        assert events[0]["tenant_id"] == "tenant-a"
        assert events[0]["assessment_id"] == assessment.assessment_id
        assert key not in log_capture.text
        assert key not in response["body"]
        assert not any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)

    def test_expired_is_not_reported_as_a_server_error_to_the_error_log(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        api_env.s3.delete_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])  # type: ignore[index]
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        get("tenant-a", assessment.assessment_id)
        assert not any(r["level"] == "ERROR" for r in log_capture.records)

    @pytest.mark.parametrize("code", ["AccessDenied", "InternalError", "SlowDown", "NoSuchBucket"])
    def test_other_storage_errors_stay_a_generic_500(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any, code: str
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        real = api_env.s3.get_object

        def failing(**kwargs: Any) -> Any:
            if kwargs.get("Bucket") == REPORTS_BUCKET:
                raise ClientError(
                    {"Error": {"Code": code, "Message": "SECRET-MARKER"}}, "GetObject"
                )
            return real(**kwargs)

        monkeypatch.setattr(api_env.s3, "get_object", failing)
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert response_body(response)["error"]["code"] == "internal_error"
        assert "SECRET-MARKER" not in response["body"]
        assert not any(r["message"] == "result_expired" for r in log_capture.records)

    def test_a_foreign_prefixed_key_is_never_reported_as_expired(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        mine = complete(api_env, monkeypatch, tenant="tenant-a")
        raw_update(api_env, "tenant-a", mine, result_key="results/tenant-b/x/gone.json")
        response = get("tenant-a", mine.assessment_id)
        assert response["statusCode"] == 500
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)
        assert not any(r["message"] == "result_expired" for r in log_capture.records)

    def test_an_expired_result_that_was_never_presentable_is_still_a_503(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, source="test-static")
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        api_env.s3.delete_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])  # type: ignore[index]
        assert get("tenant-a", assessment.assessment_id)["statusCode"] == 503

    def test_an_otherwise_valid_document_for_another_assessment_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        assert item is not None
        stored = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])["Body"].read()
        document = json.loads(stored)
        document["assessment_id"] = str(uuid.uuid4())  # everything else is valid and presentable
        api_env.s3.put_object(
            Bucket=REPORTS_BUCKET, Key=item["result_key"], Body=json.dumps(document).encode()
        )
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "srv-0" not in response["body"]

    @pytest.mark.parametrize("payload", [b"not json", b"[]", b'{"assessment_id": "other"}', b""])
    def test_a_corrupt_result_object(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, payload: bytes
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        api_env.s3.put_object(Bucket=REPORTS_BUCKET, Key=item["result_key"], Body=payload)  # type: ignore[index]
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 500
        assert payload.decode() not in response["body"] or payload == b""


class TestLogs:
    def test_one_invocation_does_not_leak_its_tenant_into_the_next(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        first = complete(api_env, monkeypatch, tenant="tenant-a")
        second = complete(api_env, monkeypatch, tenant="tenant-b")
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        get("tenant-a", first.assessment_id)
        seen = len(log_capture.records)
        get("tenant-b", second.assessment_id)
        assert {r["tenant_id"] for r in log_capture.records[:seen]} == {"tenant-a"}
        assert {r["tenant_id"] for r in log_capture.records[seen:]} == {"tenant-b"}
        # A request that fails before authentication inherits nothing.
        seen = len(log_capture.records)
        assessment_get.handler(
            api_event(claims={}, path={"assessment_id": first.assessment_id}), FakeContext()
        )
        assert all(r.get("tenant_id") is None for r in log_capture.records[seen:])

    def test_logs_have_ids_and_no_result_content(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any
    ) -> None:
        assessment = complete(api_env, monkeypatch)
        monkeypatch.setattr(assessment_get, "logger", log_capture.logger)
        get("tenant-a", assessment.assessment_id)
        assert log_capture.records
        assert all(r["tenant_id"] == "tenant-a" for r in log_capture.records)
        assert "srv-0" not in log_capture.text
        assert "1000.00" not in log_capture.text
