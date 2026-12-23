"""Shared fixtures. Tests never call real AWS: moto only, with fake credentials."""

from __future__ import annotations

import os

# openpyxl must parse through defusedxml, as in the Lambda package, where lxml is absent (see
# test_xml_backend.py). A developer machine may have lxml installed for other tools; this makes
# the tests match production there too. It has to run before openpyxl is first imported.
os.environ["OPENPYXL_LXML"] = "False"

import io
import json
import socket
import uuid
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

from api_helpers import ENVIRONMENT, QUEUE_NAME, REPORTS_BUCKET, UPLOAD_BUCKET, S3Calls
from migrateiq.common.auth import TenantContext
from migrateiq.common.logging import get_logger
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE

TABLE_NAME = "migrateiq-test-table"


@pytest.fixture(autouse=True)
def _isolated_aws_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake credentials, and no reads of the developer's real AWS configuration."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent/credentials")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/config")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must never open a network connection. moto and the core logic do not need one."""

    def blocked(*_: Any, **__: Any) -> None:
        raise AssertionError("network access is not allowed in tests")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def table() -> Iterator[Any]:
    """A single DynamoDB table with pk and sk, backed by moto."""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-south-1")
        created = resource.create_table(
            TableName=TABLE_NAME,
            KeySchema=[
                {"AttributeName": PK_ATTRIBUTE, "KeyType": "HASH"},
                {"AttributeName": SK_ATTRIBUTE, "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": PK_ATTRIBUTE, "AttributeType": "S"},
                {"AttributeName": SK_ATTRIBUTE, "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        created.wait_until_exists()
        yield created


@pytest.fixture
def tenant_a() -> TenantContext:
    return TenantContext("tenant-a")


@pytest.fixture
def tenant_b() -> TenantContext:
    return TenantContext("tenant-b")


def make_event(
    claims: dict[str, Any] | None = None,
    *,
    request_id: str | None = "c6af9ac6-7b61-11e6-9a41-93e8deadbeef",
    **extra: Any,
) -> dict[str, Any]:
    """Build an API Gateway REST proxy event with Cognito authorizer claims."""
    request_context: dict[str, Any] = {"authorizer": {"claims": claims or {}}}
    if request_id is not None:
        request_context["requestId"] = request_id
    event: dict[str, Any] = {
        "httpMethod": "GET",
        "resource": "/assessments/{id}",
        "requestContext": request_context,
    }
    event.update(extra)
    return event


@pytest.fixture
def event_factory() -> Callable[..., dict[str, Any]]:
    return make_event


class LogCapture:
    """A logger writing JSON lines into memory."""

    def __init__(self) -> None:
        self.stream = io.StringIO()
        self.logger = get_logger(f"test-{uuid.uuid4().hex}", stream=self.stream)

    @property
    def text(self) -> str:
        return self.stream.getvalue()

    @property
    def records(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.text.splitlines() if line.strip()]


@pytest.fixture
def log_capture() -> LogCapture:
    return LogCapture()


@pytest.fixture
def api_env(table: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """moto DynamoDB table plus a versioned upload bucket and a reports bucket, with settings."""
    from migrateiq.common import aws
    from migrateiq.common.settings import load_settings

    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    aws.clear_caches()
    sqs = boto3.client("sqs", region_name="ap-south-1")
    queue_url = sqs.create_queue(QueueName=QUEUE_NAME)["QueueUrl"]
    monkeypatch.setenv("QUEUE_URL", queue_url)
    reads_queue_url = sqs.create_queue(QueueName="migrateiq-test-account-reads")["QueueUrl"]
    tests_queue_url = sqs.create_queue(QueueName="migrateiq-test-connection-tests")["QueueUrl"]
    monkeypatch.setenv("READS_QUEUE_URL", reads_queue_url)
    monkeypatch.setenv("TESTS_QUEUE_URL", tests_queue_url)
    settings = load_settings()
    s3 = aws.s3_client(settings)
    location = {"LocationConstraint": "ap-south-1"}
    s3.create_bucket(Bucket=UPLOAD_BUCKET, CreateBucketConfiguration=location)
    s3.put_bucket_versioning(Bucket=UPLOAD_BUCKET, VersioningConfiguration={"Status": "Enabled"})
    s3.create_bucket(Bucket=REPORTS_BUCKET, CreateBucketConfiguration=location)
    yield SimpleNamespace(
        settings=settings,
        s3=s3,
        table=table,
        calls=S3Calls(s3),
        sqs=sqs,
        queue_url=queue_url,
        reads_queue_url=reads_queue_url,
        tests_queue_url=tests_queue_url,
    )
    aws.clear_caches()
