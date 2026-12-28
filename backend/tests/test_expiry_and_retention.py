"""Expiry of assessments that wait too long, the TTL on every item, and the new settings."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import boto3
import pytest

from api_helpers import (
    CSV_TYPE,
    FakeContext,
    api_event,
    delayed_message_count,
    queued_messages,
    response_body,
    run_worker,
    seed_assessment,
    seed_queued,
)
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import InternalError
from migrateiq.common.settings import load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.handlers import assessment_start, upload_url
from migrateiq.services.models import AssessmentStatus
from migrateiq.services.processing import retention_attributes, settle


def _ago(**delta: float) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def item_of(env: Any, tenant: str, assessment: SimpleNamespace) -> dict[str, Any]:
    item = TenantRepository(env.table, TenantContext(tenant)).get_item(assessment.sk)
    assert item is not None
    return item


class TestExpiryCheck:
    @pytest.mark.parametrize("status", ["UPLOAD_PENDING", "QUEUED"])
    def test_an_old_waiting_assessment_is_marked_expired(self, api_env: Any, status: str) -> None:
        stale = seed_assessment(
            api_env, "tenant-a", status=status, extra={"created_at": _ago(hours=3)}
        )
        assert run_worker("tenant-a", stale.assessment_id, kind="expire") == {
            "batchItemFailures": []
        }
        item = item_of(api_env, "tenant-a", stale)
        assert item["status"] == "EXPIRED"
        assert int(item["expires_at"]) > time.time()
        assert delayed_message_count(api_env) == 0

    def test_a_young_assessment_is_left_and_the_check_reschedules_itself(
        self, api_env: Any
    ) -> None:
        young = seed_assessment(api_env, "tenant-a", extra={"created_at": _ago(minutes=20)})
        run_worker("tenant-a", young.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", young)["status"] == "UPLOAD_PENDING"
        assert delayed_message_count(api_env) == 1

    @pytest.mark.parametrize("status", ["COMPLETED", "REJECTED", "INVALID", "FAILED", "EXPIRED"])
    def test_a_finished_assessment_is_never_touched_and_the_chain_ends(
        self, api_env: Any, status: str
    ) -> None:
        done = seed_assessment(
            api_env, "tenant-a", status=status, extra={"created_at": _ago(days=2)}
        )
        run_worker("tenant-a", done.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", done)["status"] == status
        assert delayed_message_count(api_env) == 0

    def test_an_unknown_assessment_ends_the_chain(self, api_env: Any) -> None:
        run_worker("tenant-a", "00000000-0000-4000-8000-000000000000", kind="expire")
        assert delayed_message_count(api_env) == 0
        assert api_env.table.scan()["Count"] == 0

    def test_a_check_for_one_tenant_cannot_expire_another_tenants_assessment(
        self, api_env: Any
    ) -> None:
        theirs = seed_assessment(api_env, "tenant-b", extra={"created_at": _ago(days=2)})
        run_worker("tenant-a", theirs.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-b", theirs)["status"] == "UPLOAD_PENDING"

    def test_a_freshly_queued_item_is_not_expired_by_a_long_upload_wait(self, api_env: Any) -> None:
        item = seed_queued(
            api_env,
            "tenant-a",
            extra={"created_at": _ago(hours=3), "queued_at": _ago(minutes=2)},
        )
        run_worker("tenant-a", item.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", item)["status"] == "QUEUED"
        assert delayed_message_count(api_env) == 1

    def test_a_long_queued_item_is_expired_from_its_queued_time(self, api_env: Any) -> None:
        item = seed_queued(api_env, "tenant-a", extra={"queued_at": _ago(hours=3)})
        run_worker("tenant-a", item.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", item)["status"] == "EXPIRED"

    def test_polling_every_five_minutes_cannot_keep_a_queued_item_alive(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda _region: None)
        item = seed_queued(api_env, "tenant-a", extra={"queued_at": _ago(hours=3)})
        event = api_event(
            tenant="tenant-a",
            path={"assessment_id": item.assessment_id},
            body={"current_monthly_cost": "1", "region": "ap-south-1"},
        )
        for _ in range(3):  # each poll may re-send, and each re-send moves requeued_at only
            assessment_start.handler(event, FakeContext())
            api_env.table.update_item(
                Key={"pk": "TENANT#tenant-a", "sk": item.sk},
                UpdateExpression="SET requeued_at = :t",
                ExpressionAttributeValues={":t": _ago(minutes=6)},
            )
        run_worker("tenant-a", item.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", item)["status"] == "EXPIRED"

    def test_the_age_limit_is_a_setting(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PENDING_MAX_AGE_MINUTES", "30")
        old = seed_assessment(api_env, "tenant-a", extra={"created_at": _ago(minutes=31)})
        run_worker("tenant-a", old.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", old)["status"] == "EXPIRED"

    def test_an_item_without_a_usable_timestamp_is_expired_not_kept_forever(
        self, api_env: Any
    ) -> None:
        odd = seed_assessment(api_env, "tenant-a", extra={"created_at": "yesterday-ish"})
        run_worker("tenant-a", odd.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", odd)["status"] == "EXPIRED"

    def test_an_expired_assessment_stays_expired_for_the_worker_and_the_api(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stale = seed_queued(api_env, "tenant-a", extra={"created_at": _ago(hours=3)})
        run_worker("tenant-a", stale.assessment_id, kind="expire")
        assert run_worker("tenant-a", stale.assessment_id) == {"batchItemFailures": []}
        assert item_of(api_env, "tenant-a", stale)["status"] == "EXPIRED"
        monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda _region: None)
        event = api_event(
            tenant="tenant-a",
            path={"assessment_id": stale.assessment_id},
            body={"current_monthly_cost": "1", "region": "ap-south-1"},
        )
        body = response_body(assessment_start.handler(event, FakeContext()))
        assert body["status"] == "EXPIRED"
        assert "tco" not in body


class TestUploadCreation:
    def _create(self, tenant: str = "tenant-a") -> dict[str, Any]:
        event = api_event(
            tenant=tenant,
            body={"file_name": "servers.csv", "size": 1000, "content_type": CSV_TYPE},
        )
        response = upload_url.handler(event, FakeContext())
        assert response["statusCode"] == 200
        return response_body(response)

    def test_the_item_carries_a_ttl_and_the_retention_it_came_from(self, api_env: Any) -> None:
        created = self._create()
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(
            f"ASSESSMENT#{created['assessment_id']}"
        )
        assert item is not None
        assert item["retention_days"] == 30
        assert abs(int(item["expires_at"]) - (time.time() + 30 * 86400)) < 120

    def test_an_expiry_check_is_queued_for_that_assessment_only(self, api_env: Any) -> None:
        self._create()
        assert delayed_message_count(api_env) == 1
        assert queued_messages(api_env) == []  # delayed, so nothing runs now

    def test_creation_still_works_when_the_queue_is_not_configured(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("QUEUE_URL")
        self._create()

    def test_a_queue_failure_does_not_fail_the_upload(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Broken:
            def send_message(self, **_: Any) -> Any:
                raise RuntimeError("queue down")

        monkeypatch.setattr(upload_url.aws, "sqs_client", lambda _settings: Broken())
        self._create()


class TestSettings:
    ENV = {
        "TABLE_NAME": "migrateiq-test-table",
        "UPLOAD_BUCKET": "migrateiq-test-uploads",
        "REPORTS_BUCKET": "migrateiq-test-reports",
        "DATA_KMS_KEY_ARN": "arn:aws:kms:ap-south-1:"
        + "0" * 12
        + ":key/"
        + "a" * 8
        + "-aaaa-aaaa-aaaa-"
        + "a" * 12,
        "ALLOWED_ORIGIN": "https://app.example.test",
    }

    def test_defaults_are_conservative(self) -> None:
        settings = load_settings(self.ENV)
        assert settings.queue_url is None
        assert settings.retention_days == 30
        assert settings.pending_max_age_minutes == 60
        assert settings.queue_max_receives == 3

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("RETENTION_DAYS", "0"),
            ("RETENTION_DAYS", "-1"),
            ("RETENTION_DAYS", "99999"),
            ("RETENTION_DAYS", "abc"),
            ("RETENTION_DAYS", "30 "),
            ("PENDING_MAX_AGE_MINUTES", "1"),
            ("QUEUE_MAX_RECEIVES", "0"),
            ("QUEUE_MAX_RECEIVES", "11"),
            ("QUEUE_URL", "http://sqs.ap-south-1.amazonaws.com/123456789012/q"),
            ("QUEUE_URL", "https://evil.example.test/123456789012/q"),
            ("QUEUE_URL", ""),
        ],
    )
    def test_bad_values_are_deployment_errors_that_name_the_variable(
        self, name: str, value: str
    ) -> None:
        with pytest.raises(InternalError) as caught:
            load_settings({**self.ENV, name: value})
        assert caught.value.reason == f"invalid_setting:{name}"

    def test_the_azure_queues_are_both_set_or_neither(self) -> None:
        url = "https://sqs.ap-south-1.amazonaws.com/123456789012/q"
        names = ("AZURE_READS_QUEUE_URL", "AZURE_TESTS_QUEUE_URL")
        assert load_settings(self.ENV).azure_available is False
        assert load_settings({**self.ENV, **dict.fromkeys(names, url)}).azure_available is True
        for given, missing in (names, names[::-1]):
            with pytest.raises(InternalError) as caught:
                load_settings({**self.ENV, given: url})
            assert caught.value.reason == f"invalid_setting:{missing}"

    def test_good_values_are_read(self) -> None:
        url = "https://sqs.ap-south-1.amazonaws.com/123456789012/migrateiq-work"
        settings = load_settings(
            {**self.ENV, "QUEUE_URL": url, "RETENTION_DAYS": "90", "QUEUE_MAX_RECEIVES": "5"}
        )
        assert (settings.queue_url, settings.retention_days, settings.queue_max_receives) == (
            url,
            90,
            5,
        )


def _raw_ttl(env: Any, tenant: str, sk: str) -> dict[str, str]:
    """The TTL attribute as DynamoDB stores it, read with a plain client (no deserialiser)."""
    client = boto3.client("dynamodb", region_name="ap-south-1")
    item = client.get_item(
        TableName=env.table.name,
        Key={"pk": {"S": f"TENANT#{tenant}"}, "sk": {"S": sk}},
        ConsistentRead=True,
    )["Item"]
    return item["expires_at"]


class TestTtlIsANumber:
    """DynamoDB TTL ignores an attribute stored as a string, without any error."""

    def test_retention_attributes_hold_an_integer(self, api_env: Any) -> None:
        attributes = retention_attributes(load_settings())
        assert type(attributes["expires_at"]) is int

    def test_upload_creation_stores_a_number(self, api_env: Any) -> None:
        event = api_event(
            tenant="tenant-a",
            body={"file_name": "servers.csv", "size": 1000, "content_type": CSV_TYPE},
        )
        created = response_body(upload_url.handler(event, FakeContext()))
        stored = _raw_ttl(api_env, "tenant-a", f"ASSESSMENT#{created['assessment_id']}")
        assert list(stored) == ["N"]

    def test_the_expiry_check_stores_a_number(self, api_env: Any) -> None:
        stale = seed_assessment(api_env, "tenant-a", extra={"created_at": _ago(hours=3)})
        run_worker("tenant-a", stale.assessment_id, kind="expire")
        assert item_of(api_env, "tenant-a", stale)["status"] == "EXPIRED"
        assert list(_raw_ttl(api_env, "tenant-a", stale.sk)) == ["N"]

    def test_settle_stores_a_number(self, api_env: Any) -> None:
        queued = seed_queued(api_env, "tenant-a")
        repo = TenantRepository(api_env.table, TenantContext("tenant-a"))
        settle(repo, queued.sk, AssessmentStatus.FAILED, {"failed_reason": "x"}, load_settings())
        assert item_of(api_env, "tenant-a", queued)["status"] == "FAILED"
        assert list(_raw_ttl(api_env, "tenant-a", queued.sk)) == ["N"]
