"""Helpers for handler tests: API Gateway events, a fake Lambda context, S3 call recording."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository

TABLE = "migrateiq-test-table"
UPLOAD_BUCKET = "migrateiq-test-uploads"
REPORTS_BUCKET = "migrateiq-test-reports"
KMS_ARN = "arn:aws:kms:ap-south-1:" + "0" * 12 + ":key/1234abcd-12ab-34cd-56ef-1234567890ab"
ORIGIN = "https://app.example.test"
REQUEST_ID = "c6af9ac6-7b61-11e6-9a41-93e8deadbeef"
GUARDDUTY_TAG = "GuardDutyMalwareScanStatus"
CSV_TYPE = "text/csv"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

ENVIRONMENT = {
    "TABLE_NAME": TABLE,
    "UPLOAD_BUCKET": UPLOAD_BUCKET,
    "REPORTS_BUCKET": REPORTS_BUCKET,
    "DATA_KMS_KEY_ARN": KMS_ARN,
    "ALLOWED_ORIGIN": ORIGIN,
}


class FakeContext:
    def __init__(self, remaining_ms: int = 29_000, request_id: str | None = None) -> None:
        self.aws_request_id = request_id or str(uuid.uuid4())
        self._remaining = remaining_ms

    def get_remaining_time_in_millis(self) -> int:
        return self._remaining


def api_event(
    *,
    tenant: str | None = "tenant-a",
    claims: dict[str, Any] | None = None,
    body: Any = None,
    raw_body: str | None = None,
    path: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    base64: bool = False,
    request_id: str = REQUEST_ID,
) -> dict[str, Any]:
    """An API Gateway REST proxy event whose authorizer claims carry the tenant."""
    resolved_claims = claims if claims is not None else {}
    if claims is None and tenant is not None:
        resolved_claims = {"custom:tenant_id": tenant}
    event: dict[str, Any] = {
        "resource": "/assessments",
        "httpMethod": "POST",
        "pathParameters": path,
        "queryStringParameters": query,
        "headers": headers or {},
        "isBase64Encoded": base64,
        "body": raw_body if raw_body is not None else (None if body is None else json.dumps(body)),
        "requestContext": {"requestId": request_id, "authorizer": {"claims": resolved_claims}},
    }
    return event


def response_body(response: dict[str, Any]) -> Any:
    return json.loads(response["body"])


def seed_assessment(
    env: Any,
    tenant: str,
    *,
    status: str = "UPLOAD_PENDING",
    content_type: str = CSV_TYPE,
    assessment_id: str | None = None,
    key: str | None = None,
    extra: dict[str, Any] | None = None,
) -> SimpleNamespace:
    """Create an assessment item (and the key its upload would use) directly."""
    assessment_id = assessment_id or str(uuid.uuid4())
    key = key or f"incoming/{tenant}/{assessment_id}/{uuid.uuid4()}"
    item = {
        "status": status,
        "file_name": "servers.csv",
        "content_type": content_type,
        "declared_size": 100,
        "upload_key": key,
        "created_at": "2026-12-16T00:00:00Z",
        **(extra or {}),
    }
    TenantRepository(env.table, TenantContext(tenant)).put_item(f"ASSESSMENT#{assessment_id}", item)
    return SimpleNamespace(assessment_id=assessment_id, key=key, sk=f"ASSESSMENT#{assessment_id}")


def put_object(
    env: Any,
    key: str,
    content: bytes,
    *,
    tag: str | None = "NO_THREATS_FOUND",
    content_type: str = CSV_TYPE,
) -> str:
    """Store an uploaded object, tag that version the way GuardDuty would, return its VersionId."""
    version = env.s3.put_object(
        Bucket=UPLOAD_BUCKET, Key=key, Body=content, ContentType=content_type
    )["VersionId"]
    if tag is not None:
        env.s3.put_object_tagging(
            Bucket=UPLOAD_BUCKET,
            Key=key,
            VersionId=version,
            Tagging={"TagSet": [{"Key": GUARDDUTY_TAG, "Value": tag}]},
        )
    return version


class S3Calls:
    """Records every S3 call with the parameters the code passed, through botocore events."""

    def __init__(self, client: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        client.meta.events.register("provide-client-params.s3.*", self._record)

    def _record(self, params: dict[str, Any], model: Any, **_: Any) -> None:
        self.calls.append((model.name, dict(params)))

    @property
    def operations(self) -> list[str]:
        return [name for name, _ in self.calls]

    def params(self, operation: str) -> list[dict[str, Any]]:
        return [p for name, p in self.calls if name == operation]

    def clear(self) -> None:
        self.calls.clear()


class SpyBody:
    """Wraps a streaming body to record how it is read."""

    def __init__(self, body: Any) -> None:
        self._body = body
        self.reads: list[Any] = []
        self.closed = False

    def read(self, amt: Any = None) -> bytes:
        self.reads.append(amt)
        return self._body.read(amt)

    def close(self) -> None:
        self.closed = True
        self._body.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._body, name)


def after_call(client: Any, operation: str, hook: Callable[[dict[str, Any]], None]) -> None:
    """Run `hook(parsed_response)` after every call to the S3 operation."""
    client.meta.events.register(f"after-call.s3.{operation}", lambda parsed, **_: hook(parsed))
