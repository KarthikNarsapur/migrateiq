from __future__ import annotations

import base64
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    CSV_TYPE,
    KMS_ARN,
    ORIGIN,
    UPLOAD_BUCKET,
    XLSX_TYPE,
    FakeContext,
    api_event,
    response_body,
)
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.handlers import upload_url
from migrateiq.services import limits
from migrateiq.services.uploads import UPLOADS_PER_DAY

KEY_PATTERN = re.compile(
    r"incoming/(?P<tenant>[a-z0-9-]+)/(?P<assessment>[0-9a-f-]{36})/(?P<object>[0-9a-f-]{36})"
)
SIGNATURE_CONDITIONS = {"x-amz-algorithm", "x-amz-credential", "x-amz-date", "x-amz-security-token"}
EXPECTED_FIELDS = {
    "Content-Type", "key", "policy", "x-amz-algorithm", "x-amz-credential", "x-amz-date",
    "x-amz-security-token", "x-amz-server-side-encryption",
    "x-amz-server-side-encryption-aws-kms-key-id", "x-amz-signature",
}  # fmt: skip


def call(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    return upload_url.handler(event, context or FakeContext())


def valid_body(**overrides: Any) -> dict[str, Any]:
    return {"file_name": "servers.csv", "size": 2048, "content_type": CSV_TYPE, **overrides}


def policy_of(response: dict[str, Any]) -> dict[str, Any]:
    fields = response_body(response)["upload"]["fields"]
    return json.loads(base64.b64decode(fields["policy"]))


def stored_items(env: Any) -> list[dict[str, Any]]:
    return env.table.scan()["Items"]


class TestSuccess:
    def test_it_returns_a_presigned_post_and_creates_the_assessment(self, api_env: Any) -> None:
        response = call(api_event(body=valid_body()))
        assert response["statusCode"] == 200
        body = response_body(response)
        assert set(body) == {"assessment_id", "upload", "expires_in"}
        assert body["expires_in"] == 300
        assert body["upload"]["url"].startswith("https://")
        assert UPLOAD_BUCKET in body["upload"]["url"]

        key = body["upload"]["fields"]["key"]
        match = KEY_PATTERN.fullmatch(key)
        assert match
        assert match["tenant"] == "tenant-a"
        assert match["assessment"] == body["assessment_id"]

        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(
            f"ASSESSMENT#{body['assessment_id']}"
        )
        assert item is not None
        assert item["status"] == "UPLOAD_PENDING"
        assert item["upload_key"] == key
        assert item["content_type"] == CSV_TYPE
        assert item["file_name"] == "servers.csv"
        assert item["declared_size"] == 2048

    def test_the_form_has_exactly_the_expected_fields(self, api_env: Any) -> None:
        fields = response_body(call(api_event(body=valid_body())))["upload"]["fields"]
        assert set(fields) == EXPECTED_FIELDS
        assert fields["Content-Type"] == CSV_TYPE
        assert fields["x-amz-server-side-encryption"] == "aws:kms"
        assert fields["x-amz-server-side-encryption-aws-kms-key-id"] == KMS_ARN

    def test_the_policy_conditions_are_exact_with_no_wildcards(self, api_env: Any) -> None:
        response = call(api_event(body=valid_body(size=4096)))
        key = response_body(response)["upload"]["fields"]["key"]
        conditions = policy_of(response)["conditions"]
        remaining = [
            c for c in conditions
            if not (isinstance(c, dict) and set(c) <= SIGNATURE_CONDITIONS)
        ]  # fmt: skip
        assert sorted(json.dumps(c, sort_keys=True) for c in remaining) == sorted(
            json.dumps(c, sort_keys=True)
            for c in [
                {"bucket": UPLOAD_BUCKET},
                {"key": key},
                {"Content-Type": CSV_TYPE},
                {"x-amz-server-side-encryption": "aws:kms"},
                {"x-amz-server-side-encryption-aws-kms-key-id": KMS_ARN},
                ["content-length-range", 1, 4096],
            ]
        )
        assert "starts-with" not in json.dumps(conditions)

    def test_the_policy_expires_in_five_minutes(self, api_env: Any) -> None:
        response = call(api_event(body=valid_body()))
        expiry = datetime.strptime(policy_of(response)["expiration"], "%Y-%m-%dT%H:%M:%SZ")
        remaining = (expiry.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds()
        assert 280 <= remaining <= 305

    def test_xlsx_is_accepted(self, api_env: Any) -> None:
        body = valid_body(file_name="export.xlsx", content_type=XLSX_TYPE, size=5_000_000)
        response = call(api_event(body=body))
        assert response["statusCode"] == 200
        assert response_body(response)["upload"]["fields"]["Content-Type"] == XLSX_TYPE

    def test_each_call_gets_a_new_assessment_and_a_new_object_id(self, api_env: Any) -> None:
        first = response_body(call(api_event(body=valid_body())))
        second = response_body(call(api_event(body=valid_body())))
        assert first["assessment_id"] != second["assessment_id"]
        assert first["upload"]["fields"]["key"] != second["upload"]["fields"]["key"]

    def test_the_file_name_never_reaches_the_key(self, api_env: Any) -> None:
        response = call(api_event(body=valid_body(file_name="customer-secrets-2026.csv")))
        assert "customer-secrets" not in response_body(response)["upload"]["fields"]["key"]

    def test_response_headers(self, api_env: Any) -> None:
        headers = call(api_event(body=valid_body()))["headers"]
        assert headers["Cache-Control"] == "no-store"
        assert headers["Access-Control-Allow-Origin"] == ORIGIN
        assert headers["X-Correlation-Id"]


class TestValidation:
    @pytest.mark.parametrize(
        "body",
        [
            valid_body(content_type="application/zip"),
            valid_body(content_type="text/html"),
            valid_body(content_type="application/vnd.ms-excel"),
            valid_body(content_type="application/octet-stream"),
            valid_body(content_type="text/csv; charset=utf-8"),
            valid_body(content_type="TEXT/CSV"),
            valid_body(content_type=""),
            valid_body(content_type=None),
            valid_body(file_name="servers.xlsx"),  # extension does not match the type
            valid_body(file_name="export.csv", content_type=XLSX_TYPE),
            valid_body(file_name="servers.exe"),
            valid_body(file_name="servers"),
            valid_body(file_name="servers.csv.exe"),
        ],
    )
    def test_type_and_extension(self, api_env: Any, body: dict[str, Any]) -> None:
        response = call(api_event(body=body))
        assert response["statusCode"] == 400
        assert stored_items(api_env) == []

    @pytest.mark.parametrize(
        "size",
        [
            0,
            -1,
            -(10**12),
            10 * 1024 * 1024 + 1,
            5 * 1024 * 1024 + 1,
            10**30,
            1.5,
            "2048",
            None,
            True,
            False,
            [],
            {},
        ],
    )
    def test_sizes(self, api_env: Any, size: Any) -> None:
        response = call(api_event(body=valid_body(size=size)))
        assert response["statusCode"] == 400
        assert stored_items(api_env) == []

    def test_the_size_limit_is_per_type(self, api_env: Any) -> None:
        csv_limit = inventory.MAX_CSV_BYTES
        xlsx_limit = inventory.MAX_XLSX_BYTES
        assert call(api_event(body=valid_body(size=csv_limit)))["statusCode"] == 200
        assert call(api_event(body=valid_body(size=csv_limit + 1)))["statusCode"] == 400
        xlsx = {"file_name": "a.xlsx", "content_type": XLSX_TYPE}
        assert call(api_event(body={**xlsx, "size": xlsx_limit}))["statusCode"] == 200
        assert call(api_event(body={**xlsx, "size": xlsx_limit + 1}))["statusCode"] == 400

    @pytest.mark.parametrize(
        "name",
        [
            "",
            ".csv",
            "a" * 252 + ".csv",
            "dir/servers.csv",
            "dir\\servers.csv",
            "../servers.csv",
            "..",
            "=cmd.csv",
            "+1.csv",
            "-1.csv",
            "@x.csv",
            "\tx.csv",
            "x\x00.csv",
            "x\n.csv",
            "x‮.csv",
            "x​.csv",
            "x\ud800.csv",
            7,
            None,
            ["a.csv"],
            "a" * 1000,
        ],
    )
    def test_file_names(self, api_env: Any, name: Any) -> None:
        response = call(api_event(body=valid_body(file_name=name)))
        assert response["statusCode"] == 400
        assert stored_items(api_env) == []

    def test_unicode_file_names_are_fine(self, api_env: Any) -> None:
        response = call(api_event(body=valid_body(file_name="サーバー一覧.csv")))
        assert response["statusCode"] == 200

    @pytest.mark.parametrize(
        "raw",
        [None, "", "{bad", "[]", '"x"', "null", '{"file_name": "a.csv"}',
         json.dumps({**valid_body(), "extra": 1}),
         json.dumps({**valid_body(), "tenant_id": "tenant-b"}),
         json.dumps({**valid_body(), "user_id": "u"}),
         json.dumps({**valid_body(), "key": "incoming/tenant-b/x/y"}),
         json.dumps({**valid_body(), "bucket": "other"}),
         "x" * 5000],
    )  # fmt: skip
    def test_bodies(self, api_env: Any, raw: str | None) -> None:
        response = call(api_event(raw_body=raw))
        assert response["statusCode"] == 400
        assert stored_items(api_env) == []

    def test_base64_bodies_are_refused(self, api_env: Any) -> None:
        raw = base64.b64encode(json.dumps(valid_body()).encode()).decode()
        assert call(api_event(raw_body=raw, base64=True))["statusCode"] == 400

    def test_validation_errors_are_generic(self, api_env: Any) -> None:
        response = call(api_event(body=valid_body(file_name="SECRET-MARKER.exe")))
        assert "SECRET-MARKER" not in response["body"]
        error = response_body(response)["error"]
        assert set(error) == {"code", "message", "correlation_id"}
        assert error["code"] == "validation_error"


class TestTenantComesOnlyFromTheAuthorizer:
    def test_a_spoofed_tenant_elsewhere_is_ignored(self, api_env: Any) -> None:
        event = api_event(
            tenant="tenant-a",
            body=valid_body(),
            path={"tenant_id": "tenant-b"},
            query={"tenant_id": "tenant-b", "custom:tenant_id": "tenant-b"},
            headers={"X-Tenant-Id": "tenant-b", "custom:tenant_id": "tenant-b"},
        )
        response = call(event)
        assert response["statusCode"] == 200
        key = response_body(response)["upload"]["fields"]["key"]
        assert key.startswith("incoming/tenant-a/")
        assert {i["pk"] for i in stored_items(api_env)} == {"TENANT#tenant-a"}

    @pytest.mark.parametrize(
        "claims",
        [{}, {"custom:tenant_id": ""}, {"custom:tenant_id": "A#B"}, {"custom:tenant_id": "x" * 65},
         {"custom:tenant_id": 7}, {"tenant_id": "tenant-a"}, {"sub": "u"}],
    )  # fmt: skip
    def test_a_missing_or_malformed_claim_is_refused_and_creates_nothing(
        self, api_env: Any, claims: dict[str, Any]
    ) -> None:
        response = call(api_event(claims=claims, body=valid_body()))
        assert response["statusCode"] == 403
        assert response_body(response)["error"]["code"] == "forbidden"
        assert stored_items(api_env) == []

    def test_two_tenants_never_share_a_partition_or_a_prefix(self, api_env: Any) -> None:
        a = response_body(call(api_event(tenant="tenant-a", body=valid_body())))
        b = response_body(call(api_event(tenant="tenant-b", body=valid_body())))
        assert a["upload"]["fields"]["key"].startswith("incoming/tenant-a/")
        assert b["upload"]["fields"]["key"].startswith("incoming/tenant-b/")
        assert {i["pk"] for i in stored_items(api_env)} == {"TENANT#tenant-a", "TENANT#tenant-b"}
        assert (
            TenantRepository(api_env.table, TenantContext("tenant-b")).get_item(
                f"ASSESSMENT#{a['assessment_id']}"
            )
            is None
        )


class TestFailures:
    def test_a_signing_failure_leaves_no_item(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_: Any, **__: Any) -> None:
            raise RuntimeError("SECRET-MARKER signing failed")

        monkeypatch.setattr(api_env.s3, "generate_presigned_post", boom)
        response = call(api_event(body=valid_body()))
        assert response["statusCode"] == 500
        assert "SECRET-MARKER" not in response["body"]
        assert stored_items(api_env) == []

    def test_a_database_failure_is_generic(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_: Any, **__: Any) -> None:
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "SECRET-MARKER arn"}},
                "PutItem",
            )

        monkeypatch.setattr(TenantRepository, "put_item", boom)
        response = call(api_event(body=valid_body()))
        assert response["statusCode"] == 500
        assert "SECRET-MARKER" not in response["body"]
        assert response_body(response)["error"]["code"] == "internal_error"

    def test_a_missing_setting_is_a_generic_500(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("UPLOAD_BUCKET")
        response = call(api_event(body=valid_body()))
        assert response["statusCode"] == 500
        assert "UPLOAD_BUCKET" not in response["body"]
        assert "Access-Control-Allow-Origin" in response["headers"]
        # The browser can read the correlation ID of an error from another origin.
        assert response["headers"]["Access-Control-Expose-Headers"] == (
            "X-Correlation-Id, Retry-After"
        )


class TestDailyLimit:
    """Each form lets its holder fill the bucket for five minutes, past the WAF."""

    @pytest.fixture(autouse=True)
    def noon(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = datetime.now(UTC).replace(hour=12)  # no test runs over midnight
        monkeypatch.setattr(limits, "utc_now", lambda: self.now)

    def use_up(self, count: int = UPLOADS_PER_DAY) -> None:
        for _ in range(count):
            assert call(api_event(body=valid_body()))["statusCode"] == 200

    def test_past_the_limit_there_is_no_form_and_no_assessment(self, api_env: Any) -> None:
        self.use_up()
        before = len(stored_items(api_env))
        response = call(api_event(body=valid_body()))
        assert response["statusCode"] == 429
        assert set(response_body(response)) == {"error"}
        assert response_body(response)["error"]["code"] == "limit_reached"
        assert len(stored_items(api_env)) == before

    def test_a_refused_call_reads_once_and_writes_nothing(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.use_up()
        calls: list[str] = []
        for name in ("get_item", "put_item"):
            real = getattr(TenantRepository, name)

            def counted(*args: Any, _name: str = name, _real: Any = real, **options: Any) -> Any:
                calls.append(_name)
                return _real(*args, **options)

            monkeypatch.setattr(TenantRepository, name, counted)
        assert call(api_event(body=valid_body()))["statusCode"] == 429
        assert calls == ["get_item"]

    def test_it_is_for_each_tenant_and_ends_with_the_day(self, api_env: Any) -> None:
        self.use_up()
        assert call(api_event(tenant="tenant-b", body=valid_body()))["statusCode"] == 200
        self.now += timedelta(days=1)
        assert call(api_event(body=valid_body()))["statusCode"] == 200

    def test_two_calls_at_once_cannot_both_get_the_last_form(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.use_up(UPLOADS_PER_DAY - 1)
        put = TenantRepository.put_item

        def rival_first(repo: TenantRepository, sk: str, item: Any, **options: Any) -> None:
            if sk.endswith(f"#{UPLOADS_PER_DAY - 1}"):
                monkeypatch.setattr(TenantRepository, "put_item", put)
                assert call(api_event(body=valid_body()))["statusCode"] == 200
            put(repo, sk, item, **options)

        monkeypatch.setattr(TenantRepository, "put_item", rival_first)
        assert call(api_event(body=valid_body()))["statusCode"] == 429

    def test_a_refused_request_uses_nothing(self, api_env: Any) -> None:
        assert call(api_event(body=valid_body(size=0)))["statusCode"] == 400
        assert stored_items(api_env) == []

    def test_the_site_names_the_same_number(self) -> None:
        words = (Path(__file__).parents[2] / "frontend/src/messages.ts").read_text("utf-8")
        assert f"limit of {UPLOADS_PER_DAY} uploads a day" in words


class TestLogging:
    def test_logs_carry_ids_but_not_the_file_name_or_the_form(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(upload_url, "logger", log_capture.logger)
        response = call(api_event(body=valid_body(file_name="customer-secrets-2026.csv")))
        fields = response_body(response)["upload"]["fields"]
        assert log_capture.records
        for record in log_capture.records:
            assert record["tenant_id"] == "tenant-a"
            assert record["correlation_id"]
        text = log_capture.text
        assert "customer-secrets" not in text
        assert fields["x-amz-signature"] not in text
        assert fields["policy"] not in text
        assert KMS_ARN not in text

    def test_one_invocation_does_not_leak_its_tenant_into_the_next(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(upload_url, "logger", log_capture.logger)
        call(api_event(tenant="tenant-a", body=valid_body()))
        first = len(log_capture.records)
        call(api_event(tenant="tenant-b", body=valid_body()))
        second = log_capture.records[first:]
        assert second
        assert {r["tenant_id"] for r in second} == {"tenant-b"}
        # A request that fails before authentication must not inherit a previous tenant either.
        call(api_event(claims={}, body=valid_body()))
        third = log_capture.records[first + len(second) :]
        assert third
        assert all(r.get("tenant_id") is None for r in third)

    def test_failures_are_logged_with_a_code_and_without_content(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(upload_url, "logger", log_capture.logger)
        call(api_event(body=valid_body(file_name="SECRET-MARKER.exe")))
        assert "SECRET-MARKER" not in log_capture.text
        assert any(r.get("error_code") == "validation_error" for r in log_capture.records)


def test_the_handler_is_fast_enough_to_be_measured(api_env: Any) -> None:
    started = time.perf_counter()
    call(api_event(body=valid_body()))
    assert time.perf_counter() - started < 5
