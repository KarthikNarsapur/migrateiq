"""The queue worker: heavy processing of a QUEUED assessment, and what happens when it fails."""

from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    CSV_TYPE,
    REPORTS_BUCKET,
    UPLOAD_BUCKET,
    XLSX_TYPE,
    FakeContext,
    SpyBody,
    after_call,
    process_body,
    put_object,
    run_worker,
    seed_assessment,
    seed_queued,
    sqs_record,
    worker_event,
)
from core_helpers import csv_row, to_csv
from migrateiq.common import deadline
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.handlers import assessment_worker
from pricing_stub import StaticProvider
from rvtools_builders import Vm, build_rvtools_workbook
from xlsx_builders import build_workbook, rvtools_row

OK = {"batchItemFailures": []}


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> StaticProvider:
    instance = StaticProvider()
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: instance)
    return instance


def item_of(env: Any, tenant: str, assessment: SimpleNamespace) -> dict[str, Any]:
    item = TenantRepository(env.table, TenantContext(tenant)).get_item(assessment.sk)
    assert item is not None
    return item


def csv_bytes(count: int = 3, **row: str) -> bytes:
    return to_csv([csv_row(f"srv-{n}", **row) for n in range(count)])


def queued_csv(
    env: Any, tenant: str = "tenant-a", content: bytes | None = None, cost: str = "1000.00"
) -> SimpleNamespace:
    assessment = seed_queued(env, tenant, cost=cost)
    assessment.version = put_object(env, assessment.key, content or csv_bytes())
    return assessment


def result_keys(env: Any) -> list[str]:
    listing = env.s3.list_objects_v2(Bucket=REPORTS_BUCKET)
    return [obj["Key"] for obj in listing.get("Contents", [])]


class TestAcceptance:
    def test_a_5000_row_workbook_completes_in_the_worker(self, api_env: Any, provider: Any) -> None:
        rows = [rvtools_row(f"srv-{n}") for n in range(5000)]
        assessment = seed_queued(api_env, "tenant-a", content_type=XLSX_TYPE)
        put_object(api_env, assessment.key, build_workbook(rows), content_type=XLSX_TYPE)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "COMPLETED"
        assert item["summary"]["servers_total"] == 5000
        (key,) = result_keys(api_env)
        stored = json.loads(api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read())
        assert len(stored["servers"]) == 5000

    def test_what_the_parser_left_out_is_in_the_stored_result(
        self, api_env: Any, provider: Any
    ) -> None:
        vms = [Vm("app"), Vm("image", template="True"), Vm("vCLS (1)", memory_mib=128)]
        assessment = seed_queued(api_env, "tenant-a", content_type=XLSX_TYPE)
        put_object(api_env, assessment.key, build_rvtools_workbook(vms), content_type=XLSX_TYPE)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "COMPLETED"
        (key,) = result_keys(api_env)
        stored = json.loads(api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read())
        values = {a["id"]: a["value"] for a in stored["assumptions"]}
        assert values["rows_left_out"] == "1 template, 1 vSphere cluster VM (vCLS)"

    def test_a_lost_race_returns_the_stored_result(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = queued_csv(api_env)
        real = TenantRepository.transition_status

        def other_delivery_wins(self: TenantRepository, sk: str, **kwargs: Any) -> bool:
            real(
                self,
                sk,
                expected="QUEUED",
                new="COMPLETED",
                attributes={
                    "result_key": f"results/tenant-a/{assessment.assessment_id}/winner.json",
                    "customer_presentable": False,
                    "pricing_source": "x",
                },
            )
            return real(self, sk, **kwargs)

        monkeypatch.setattr(TenantRepository, "transition_status", other_delivery_wins)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["result_key"].endswith("winner.json")

    def test_a_redelivery_after_completion_does_no_work(self, api_env: Any, provider: Any) -> None:
        assessment = queued_csv(api_env)
        run_worker("tenant-a", assessment.assessment_id)
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert api_env.calls.operations == []
        assert len(result_keys(api_env)) == 1


def no_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Simulate a missing price snapshot whatever is committed (rule 13: no fallback)."""
    from migrateiq.services import pricing_source

    monkeypatch.setattr(pricing_source, "SNAPSHOT_DIR", tmp_path / "absent")
    monkeypatch.setattr(pricing_source, "_cached", {})


class TestRecoverability:
    def test_a_crash_while_storing_the_result_leaves_the_item_queued_and_redelivers(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = queued_csv(api_env)
        real_put = api_env.s3.put_object

        def failing_put(**kwargs: Any) -> Any:
            if kwargs.get("Bucket") == REPORTS_BUCKET:
                raise ClientError(
                    {"Error": {"Code": "InternalError", "Message": "SECRET"}}, "PutObject"
                )
            return real_put(**kwargs)

        monkeypatch.setattr(api_env.s3, "put_object", failing_put)
        event = worker_event(
            sqs_record(process_body("tenant-a", assessment.assessment_id), message_id="m-1")
        )
        result = assessment_worker.handler(event, FakeContext(300_000))
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        monkeypatch.setattr(api_env.s3, "put_object", real_put)
        assert assessment_worker.handler(event, FakeContext(300_000)) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "COMPLETED"

    def test_a_crash_after_the_result_was_written_is_recovered_by_the_next_delivery(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = queued_csv(api_env)
        real = TenantRepository.transition_status
        calls = {"n": 0}

        def die_once(self: TenantRepository, sk: str, **kwargs: Any) -> bool:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("worker killed")
            return real(self, sk, **kwargs)

        monkeypatch.setattr(TenantRepository, "transition_status", die_once)
        assert len(run_worker("tenant-a", assessment.assessment_id)["batchItemFailures"]) == 1
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "COMPLETED"
        assert item["result_key"] in result_keys(api_env)  # the orphan from the first try is inert

    def test_the_last_delivery_marks_a_poison_assessment_failed_and_consumes_it(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = queued_csv(api_env)

        def explode(*_: Any, **__: Any) -> Any:
            raise RuntimeError("always")

        monkeypatch.setattr(inventory, "parse_csv", explode)
        last = api_env.settings.queue_max_receives
        for count in range(1, last):
            result = run_worker("tenant-a", assessment.assessment_id, receive_count=count)
            assert len(result["batchItemFailures"]) == 1
            assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        assert run_worker("tenant-a", assessment.assessment_id, receive_count=last) == OK
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "FAILED"
        assert item["failed_reason"] == "gave_up"

    def test_if_giving_up_itself_fails_the_message_is_left_to_the_dead_letter_queue(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = queued_csv(api_env)
        monkeypatch.setattr(inventory, "parse_csv", lambda *a, **k: 1 / 0)

        def broken(self: TenantRepository, sk: str, **kwargs: Any) -> bool:
            raise RuntimeError("table down")

        monkeypatch.setattr(TenantRepository, "transition_status", broken)
        result = run_worker(
            "tenant-a", assessment.assessment_id, receive_count=api_env.settings.queue_max_receives
        )
        assert len(result["batchItemFailures"]) == 1

    def test_one_failing_record_does_not_stop_the_others(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        good = queued_csv(api_env)
        bad = queued_csv(api_env, content=csv_bytes(2))
        real_parse = inventory.parse_csv
        seen = {"n": 0}

        def first_one_crashes(data: Any, **kwargs: Any) -> Any:
            seen["n"] += 1
            if seen["n"] == 1:
                raise RuntimeError("boom")
            return real_parse(data, **kwargs)

        monkeypatch.setattr(inventory, "parse_csv", first_one_crashes)
        event = worker_event(
            sqs_record(process_body("tenant-a", bad.assessment_id), message_id="m-bad"),
            sqs_record(process_body("tenant-a", good.assessment_id), message_id="m-good"),
        )
        assert assessment_worker.handler(event, FakeContext(300_000)) == {
            "batchItemFailures": [{"itemIdentifier": "m-bad"}]
        }
        assert item_of(api_env, "tenant-a", good)["status"] == "COMPLETED"
        assert item_of(api_env, "tenant-a", bad)["status"] == "QUEUED"

    def test_without_a_pricing_provider_nothing_is_stored_and_the_message_is_retried(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """Rule 13: the fixture is never a fallback. The item waits, then fails, unpriced."""
        no_snapshot(monkeypatch, tmp_path)
        assessment = queued_csv(api_env)
        result = run_worker("tenant-a", assessment.assessment_id)
        assert len(result["batchItemFailures"]) == 1
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        assert result_keys(api_env) == []
        assert "GetObject" not in api_env.calls.operations

    def test_a_budget_that_runs_out_changes_nothing_and_retries(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        assessment = queued_csv(api_env)

        def burn(parsed: dict[str, Any]) -> None:
            clock[0] += 1000.0

        after_call(api_env.s3, "GetObject", burn)
        assert len(run_worker("tenant-a", assessment.assessment_id)["batchItemFailures"]) == 1
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        assert result_keys(api_env) == []


class TestMessagesAreNotTrusted:
    @pytest.mark.parametrize(
        "body",
        [
            "not json",
            "[]",
            "null",
            "",
            '{"v":1}',
            '{"v":2,"kind":"process","tenant_id":"tenant-a","assessment_id":"%s"}',
            '{"v":1,"kind":"delete","tenant_id":"tenant-a","assessment_id":"%s"}',
            '{"v":1,"kind":"process","tenant_id":"Tenant-A","assessment_id":"%s"}',
            '{"v":1,"kind":"process","tenant_id":"tenant#a","assessment_id":"%s"}',
            '{"v":1,"kind":"process","tenant_id":"","assessment_id":"%s"}',
            '{"v":1,"kind":"process","tenant_id":5,"assessment_id":"%s"}',
            '{"v":1,"kind":"process","tenant_id":"tenant-a","assessment_id":"../x"}',
            '{"v":1,"kind":"process","tenant_id":"tenant-a","assessment_id":"%s","extra":1}',
            '{"v":1,"v":1,"kind":"process","tenant_id":"tenant-a","assessment_id":"%s"}',
            '{"v":true,"kind":"process","tenant_id":"tenant-a","assessment_id":"%s"}',
            '{"v":1,"kind":"process","tenant_id":"tenant-a","assessment_id":"%s"} ' + "x" * 2000,
        ],
    )
    def test_a_malformed_message_is_dropped_and_logged_generically(
        self,
        api_env: Any,
        provider: Any,
        log_capture: Any,
        monkeypatch: pytest.MonkeyPatch,
        body: str,
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = queued_csv(api_env)
        text = body.replace("%s", assessment.assessment_id)
        api_env.calls.clear()
        result = assessment_worker.handler(worker_event(sqs_record(text)), FakeContext(300_000))
        assert result == OK  # dropped, not retried: retrying a malformed body cannot help
        assert api_env.calls.operations == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        rejected = [r for r in log_capture.records if r["message"] == "queue_message_rejected"]
        assert len(rejected) == 1
        assert rejected[0]["reason"] in {
            "body_size", "invalid_json", "fields", "version", "kind", "assessment_id", "tenant",
        }  # fmt: skip
        assert assessment.assessment_id not in log_capture.text
        assert "tenant-a" not in log_capture.text

    def test_a_body_that_is_not_a_string_is_dropped(self, api_env: Any, provider: Any) -> None:
        record = sqs_record("x")
        record["body"] = {"tenant_id": "tenant-a"}
        assert assessment_worker.handler(worker_event(record), FakeContext(300_000)) == OK

    @pytest.mark.parametrize("event", [{}, {"Records": []}, {"Records": "x"}, {"Records": [1]}, []])
    def test_a_bad_event_fails_the_invocation_visibly(self, api_env: Any, event: Any) -> None:
        with pytest.raises(Exception):  # noqa: B017, PT011 - any exception makes Lambda retry
            assessment_worker.handler(event, FakeContext(300_000))

    def test_a_record_without_a_usable_message_id_is_dropped(
        self, api_env: Any, provider: Any
    ) -> None:
        record = sqs_record(process_body("tenant-a", str(uuid.uuid4())))
        record["messageId"] = None
        assert assessment_worker.handler(worker_event(record), FakeContext(300_000)) == OK

    def test_an_unknown_assessment_is_dropped_without_touching_s3_or_creating_anything(
        self, api_env: Any, provider: Any
    ) -> None:
        assert run_worker("tenant-a", str(uuid.uuid4())) == OK
        assert api_env.calls.operations == []
        assert api_env.table.scan()["Count"] == 0

    def test_a_message_for_tenant_b_cannot_touch_tenant_as_assessment(
        self, api_env: Any, provider: Any
    ) -> None:
        mine = queued_csv(api_env, tenant="tenant-a")
        theirs = queued_csv(api_env, tenant="tenant-b")
        api_env.calls.clear()
        # A forged message: tenant B's tenant with tenant A's assessment id.
        assert run_worker("tenant-b", mine.assessment_id) == OK
        assert item_of(api_env, "tenant-a", mine)["status"] == "QUEUED"
        assert api_env.calls.operations == []
        assert result_keys(api_env) == []
        assert item_of(api_env, "tenant-b", theirs)["status"] == "QUEUED"
        assert api_env.table.scan()["Count"] == 2  # nothing was created in either partition

    def test_the_other_direction_is_closed_too(self, api_env: Any, provider: Any) -> None:
        mine = queued_csv(api_env, tenant="tenant-a")
        theirs = queued_csv(api_env, tenant="tenant-b")
        run_worker("tenant-a", theirs.assessment_id)
        assert item_of(api_env, "tenant-b", theirs)["status"] == "QUEUED"
        run_worker("tenant-a", mine.assessment_id)
        assert item_of(api_env, "tenant-a", mine)["status"] == "COMPLETED"
        assert item_of(api_env, "tenant-b", theirs)["status"] == "QUEUED"
        assert all(key.startswith("results/tenant-a/") for key in result_keys(api_env))

    def test_a_foreign_upload_key_in_the_item_is_never_read_and_fails_the_assessment(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        victim = queued_csv(api_env, tenant="tenant-b")
        tampered = seed_queued(api_env, "tenant-a", key=victim.key)
        api_env.calls.clear()
        assert run_worker("tenant-a", tampered.assessment_id) == OK
        assert api_env.calls.operations == []
        assert item_of(api_env, "tenant-a", tampered)["status"] == "FAILED"
        assert item_of(api_env, "tenant-b", victim)["status"] == "QUEUED"
        assert any(r["message"] == "tenant_isolation_violation" for r in log_capture.records)
        assert victim.key not in log_capture.text

    def test_the_message_cannot_supply_the_cost_the_item_decides_it(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env, cost="1000.00")
        body = process_body("tenant-a", assessment.assessment_id)
        body["current_monthly_cost"] = "1.00"
        record = sqs_record(body)  # an extra field makes the message malformed
        assert assessment_worker.handler(worker_event(record), FakeContext(300_000)) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        run_worker("tenant-a", assessment.assessment_id)
        (key,) = result_keys(api_env)
        stored = json.loads(api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read())
        assert stored["tco"]["current_monthly"] == "1000.00"

    @pytest.mark.parametrize(
        ("stored", "expected"), [("eu-central-1", "eu-central-1"), (None, "ap-south-1")]
    )
    def test_the_stored_region_decides_the_prices_and_its_absence_means_mumbai(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, stored: str | None, expected: str
    ) -> None:
        asked: list[str] = []

        def factory(region: str) -> StaticProvider:
            asked.append(region)
            provider = StaticProvider()
            provider.region = region
            return provider

        monkeypatch.setattr(assessment_worker, "get_pricing_provider", factory)
        extra = {} if stored is None else {"pricing_region": stored}
        assessment = seed_queued(api_env, "tenant-a", extra=extra)
        put_object(api_env, assessment.key, csv_bytes())
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert asked == [expected]
        (key,) = result_keys(api_env)
        result = json.loads(api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read())
        assert result["pricing_region"]["code"] == expected

    def test_a_message_cannot_supply_the_region(self, api_env: Any, provider: Any) -> None:
        assessment = queued_csv(api_env)
        body = {**process_body("tenant-a", assessment.assessment_id), "region": "us-east-1"}
        event = worker_event(sqs_record(body))
        assert assessment_worker.handler(event, FakeContext(300_000)) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"

    @pytest.mark.parametrize("stored", ["", "nope-1", "AP-SOUTH-1", "../ap-south-1", 5, None, {}])
    def test_a_bad_stored_region_fails_the_assessment_without_reading_the_object(
        self, api_env: Any, provider: Any, stored: Any
    ) -> None:
        assessment = seed_queued(api_env, "tenant-a", extra={"pricing_region": stored})
        put_object(api_env, assessment.key, csv_bytes())
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        item = item_of(api_env, "tenant-a", assessment)
        assert (item["status"], item["failed_reason"]) == ("FAILED", "stored_region")
        assert api_env.calls.operations == []

    @pytest.mark.parametrize("stored", [None, "abc", "-5", True, ""])
    def test_a_bad_stored_cost_fails_the_assessment_without_reading_the_object(
        self, api_env: Any, provider: Any, stored: Any
    ) -> None:
        assessment = seed_queued(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes())
        api_env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": assessment.sk},
            UpdateExpression="SET current_monthly_cost = :c",
            ExpressionAttributeValues={":c": stored if stored is not None else {"x": 1}},
        )
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "FAILED"
        assert "GetObject" not in api_env.calls.operations


class TestScanAndVersion:
    def test_the_flow_uses_tagging_then_get_object_by_version_and_never_head(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env)
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        operations = api_env.calls.operations
        assert operations[:2] == ["GetObjectTagging", "GetObject"]
        assert "HeadObject" not in operations
        (tagging,) = api_env.calls.params("GetObjectTagging")
        assert "VersionId" not in tagging
        (read,) = api_env.calls.params("GetObject")
        assert read["VersionId"] == assessment.version
        assert read["Key"] == assessment.key

    def test_a_version_uploaded_after_the_tag_read_is_never_read(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env, content=csv_bytes(2))
        replaced = {"done": False}

        def swap_in_a_new_version(parsed: dict[str, Any]) -> None:
            if not replaced["done"]:
                replaced["done"] = True
                api_env.s3.put_object(
                    Bucket=UPLOAD_BUCKET, Key=assessment.key, Body=csv_bytes(9, os="swapped"),
                    ContentType=CSV_TYPE,
                )  # fmt: skip

        after_call(api_env.s3, "GetObjectTagging", swap_in_a_new_version)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        (read,) = api_env.calls.params("GetObject")
        assert read["VersionId"] == assessment.version
        assert item_of(api_env, "tenant-a", assessment)["summary"]["servers_total"] == 2

    @pytest.mark.parametrize("bad_version", ["null", "", None])
    def test_a_missing_or_null_version_id_is_a_refusal_and_a_retry(
        self, api_env: Any, provider: Any, bad_version: str | None
    ) -> None:
        assessment = queued_csv(api_env)

        def corrupt(parsed: dict[str, Any]) -> None:
            if bad_version is None:
                parsed.pop("VersionId", None)
            else:
                parsed["VersionId"] = bad_version

        after_call(api_env.s3, "GetObjectTagging", corrupt)
        api_env.calls.clear()
        assert len(run_worker("tenant-a", assessment.assessment_id)["batchItemFailures"]) == 1
        assert "GetObject" not in api_env.calls.operations
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"

    def test_a_get_object_answer_for_a_different_version_is_a_refusal(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env)

        def wrong_version(parsed: dict[str, Any]) -> None:
            parsed["VersionId"] = "some-other-version"

        after_call(api_env.s3, "GetObject", wrong_version)
        assert len(run_worker("tenant-a", assessment.assessment_id)["batchItemFailures"]) == 1
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"

    @pytest.mark.parametrize(
        "value", ["THREATS_FOUND", "UNSUPPORTED", "ACCESS_DENIED", "FAILED", "no_threats_found", ""]
    )
    def test_anything_but_the_exact_clean_value_is_rejected_unread(
        self, api_env: Any, provider: Any, value: str
    ) -> None:
        assessment = seed_queued(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), tag=value)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"
        assert "GetObject" not in api_env.calls.operations

    def test_a_replaced_unscanned_object_sends_the_assessment_back_to_pending(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env)
        put_object(api_env, assessment.key, b"replacement", tag=None)
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert "GetObject" not in api_env.calls.operations

    def test_a_missing_object_sends_the_assessment_back_to_pending(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_queued(api_env, "tenant-a")
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"

    def test_an_assessment_that_is_not_queued_is_left_alone(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a")  # still UPLOAD_PENDING
        put_object(api_env, assessment.key, csv_bytes())
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "UPLOAD_PENDING"
        assert api_env.calls.operations == []


class TestObjectMetadataIsCheckedBeforeReading:
    def _spy(self, env: Any) -> list[SpyBody]:
        spies: list[SpyBody] = []

        def spy(parsed: dict[str, Any]) -> None:
            parsed["Body"] = SpyBody(parsed["Body"])
            spies.append(parsed["Body"])

        after_call(env.s3, "GetObject", spy)
        return spies

    def test_the_body_is_read_once_with_a_hard_limit(self, api_env: Any, provider: Any) -> None:
        spies = self._spy(api_env)
        assessment = queued_csv(api_env)
        run_worker("tenant-a", assessment.assessment_id)
        (body,) = spies
        assert body.reads == [inventory.MAX_CSV_BYTES + 1]

    def test_a_content_type_mismatch_is_rejected_unread(self, api_env: Any, provider: Any) -> None:
        spies = self._spy(api_env)
        assessment = seed_queued(api_env, "tenant-a")
        put_object(api_env, assessment.key, csv_bytes(), content_type="application/zip")
        run_worker("tenant-a", assessment.assessment_id)
        (body,) = spies
        assert body.reads == []
        assert body.closed
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"

    def test_an_oversized_object_is_rejected_unread(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spies = self._spy(api_env)
        assessment = queued_csv(api_env)
        monkeypatch.setattr(inventory, "MAX_CSV_BYTES", 10)
        run_worker("tenant-a", assessment.assessment_id)
        assert spies[0].reads == []
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"

    def test_an_object_that_outgrows_the_limit_while_streaming_is_rejected(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = queued_csv(api_env, content=csv_bytes(50))
        length = api_env.s3.get_object(Bucket=UPLOAD_BUCKET, Key=assessment.key)["ContentLength"]
        monkeypatch.setattr(inventory, "MAX_CSV_BYTES", length - 1)

        def understate(parsed: dict[str, Any]) -> None:
            parsed["ContentLength"] = 1

        after_call(api_env.s3, "GetObject", understate)
        run_worker("tenant-a", assessment.assessment_id)
        assert item_of(api_env, "tenant-a", assessment)["status"] == "REJECTED"


class TestProcessing:
    def test_a_csv_completes_and_stores_a_result_under_the_tenant_prefix(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env, content=csv_bytes(4), cost="2500.50")
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "COMPLETED"
        assert item["result_key"].startswith(f"results/tenant-a/{assessment.assessment_id}/")
        assert item["summary"]["servers_total"] == 4
        assert item["customer_presentable"] is False  # the test provider is not the price list
        assert item["pricing_source"] == "test-static"
        stored = json.loads(
            api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])["Body"].read()
        )
        assert stored["assessment_id"] == assessment.assessment_id
        assert stored["tco"]["current_monthly"] == "2500.50"

    def test_an_rvtools_workbook_is_sized_on_allocated_capacity_and_flagged(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = seed_queued(api_env, "tenant-a", content_type=XLSX_TYPE)
        workbook = build_workbook([rvtools_row("a"), rvtools_row("b")])
        put_object(api_env, assessment.key, workbook, content_type=XLSX_TYPE)
        run_worker("tenant-a", assessment.assessment_id)
        item = item_of(api_env, "tenant-a", assessment)
        assert item["summary"]["servers_sized_on_allocated"] == 2
        assert item["summary"]["low_confidence"] is True
        # rvtools_row defaults to Red Hat: the licence premium is not priced and is counted.
        assert item["summary"]["servers_licence_not_priced"] == 2
        assert item["summary"]["servers_os_unrecognised"] == 0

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
        assessment = seed_queued(api_env, "tenant-a", content_type=content_type)
        put_object(api_env, assessment.key, content, content_type=content_type)
        run_worker("tenant-a", assessment.assessment_id)
        item = item_of(api_env, "tenant-a", assessment)
        assert item["status"] == "INVALID"
        assert item["error_codes"] == [expected]

    def test_row_errors_make_the_whole_assessment_invalid_and_error_lists_are_capped(
        self, api_env: Any, provider: Any
    ) -> None:
        content = to_csv([csv_row("ok"), csv_row("bad", vcpu="0"), csv_row("=cmd", memory_gb="x")])
        assessment = queued_csv(api_env, content=content)
        run_worker("tenant-a", assessment.assessment_id)
        assert item_of(api_env, "tenant-a", assessment)["error_codes"] == [
            "3:vcpu:out_of_range",
            "4:name:formula_like",
            "4:memory_gb:invalid_number",
        ]
        many = queued_csv(api_env, content=to_csv([csv_row(vcpu="x") for _ in range(500)]))
        run_worker("tenant-a", many.assessment_id)
        assert len(item_of(api_env, "tenant-a", many)["error_codes"]) <= 50

    def test_a_missing_price_for_every_server_still_completes_as_incomplete(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        windows = StaticProvider(windows=False)
        monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: windows)
        content = to_csv([csv_row("w", os="Windows Server 2022")])
        assessment = queued_csv(api_env, content=content)
        run_worker("tenant-a", assessment.assessment_id)
        summary = item_of(api_env, "tenant-a", assessment)["summary"]
        assert summary["is_complete"] is False
        assert summary["servers_unsized"] == 1


class TestRetention:
    def test_finished_items_carry_a_ttl_counted_from_completion(
        self, api_env: Any, provider: Any
    ) -> None:
        assessment = queued_csv(api_env)
        run_worker("tenant-a", assessment.assessment_id)
        item = item_of(api_env, "tenant-a", assessment)
        assert item["retention_days"] == 30
        assert abs(int(item["expires_at"]) - (time.time() + 30 * 86400)) < 120

    def test_the_retention_is_a_setting(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("RETENTION_DAYS", "7")
        assessment = queued_csv(api_env)
        run_worker("tenant-a", assessment.assessment_id)
        assert item_of(api_env, "tenant-a", assessment)["retention_days"] == 7


class TestLogs:
    def test_no_content_or_cost_in_logs_and_tenants_do_not_leak_between_records(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        content = to_csv([csv_row("CONFIDENTIAL-HOST-NAME"), csv_row("=cmd|' /C calc'!A0")])
        first = queued_csv(api_env, tenant="tenant-a", content=content, cost="7391.27")
        second = queued_csv(api_env, tenant="tenant-b", cost="8472.19")
        event = worker_event(
            sqs_record(process_body("tenant-a", first.assessment_id)),
            sqs_record(process_body("tenant-b", second.assessment_id)),
        )
        assessment_worker.handler(event, FakeContext(300_000))
        # Costs are matched with their decimal point: random hex ids can contain
        # any four digits, but never "7391.2".
        for secret in ("CONFIDENTIAL-HOST-NAME", "calc", "7391.2", "8472.1"):
            assert secret not in log_capture.text
        by_tenant = {
            r["assessment_id"]: r["tenant_id"] for r in log_capture.records if "assessment_id" in r
        }
        assert by_tenant[first.assessment_id] == "tenant-a"
        assert by_tenant[second.assessment_id] == "tenant-b"
        for record in log_capture.records:
            if record.get("assessment_id") == second.assessment_id:
                assert record["tenant_id"] == "tenant-b"
        assert all(r["correlation_id"] for r in log_capture.records)

    def test_a_failure_is_logged_with_a_reason_but_not_returned(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = queued_csv(api_env)
        monkeypatch.setattr(inventory, "parse_csv", lambda *a, **k: 1 / 0)
        result = run_worker("tenant-a", assessment.assessment_id)
        assert "division" not in json.dumps(result)
        assert any(r["message"] == "message_crashed" for r in log_capture.records)


class TestCrashLoggingAndTransientPricing:
    def test_a_parser_exception_carrying_content_never_reaches_the_logs(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = queued_csv(api_env)

        def leaky(*_: Any, **__: Any) -> Any:
            raise ValueError("cell value CONFIDENTIAL-MARKER-9137")

        monkeypatch.setattr(inventory, "parse_csv", leaky)
        run_worker("tenant-a", assessment.assessment_id)
        run_worker(
            "tenant-a", assessment.assessment_id, receive_count=api_env.settings.queue_max_receives
        )
        assert "CONFIDENTIAL-MARKER-9137" not in log_capture.text
        crashed = [r for r in log_capture.records if r["message"] == "message_crashed"]
        assert crashed
        assert all(r["error_type"] == "ValueError" and "exception" not in r for r in crashed)

    def test_give_up_failure_logs_only_the_type(
        self, api_env: Any, provider: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = queued_csv(api_env)
        monkeypatch.setattr(inventory, "parse_csv", lambda *a, **k: 1 / 0)

        def broken(*_: Any, **__: Any) -> None:
            raise RuntimeError("SECRET-GIVE-UP-TEXT")

        monkeypatch.setattr(assessment_worker, "give_up", broken)
        run_worker(
            "tenant-a", assessment.assessment_id, receive_count=api_env.settings.queue_max_receives
        )
        assert "SECRET-GIVE-UP-TEXT" not in log_capture.text

    def test_a_missing_price_source_is_retried_even_on_the_last_delivery_without_failing_it(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """Not the message's fault: it must not burn the item. The DLQ redrive still bounds it."""
        no_snapshot(monkeypatch, tmp_path)
        assessment = queued_csv(api_env)
        last = api_env.settings.queue_max_receives
        result = run_worker("tenant-a", assessment.assessment_id, receive_count=last)
        assert len(result["batchItemFailures"]) == 1
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"

    def test_a_stale_snapshot_in_the_worker_is_transient_and_stores_nothing(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from migrateiq.core.price_snapshot import SnapshotRefusedError

        class Expired(StaticProvider):
            def assert_fresh(self) -> None:
                raise SnapshotRefusedError("stale")

        instance = Expired()
        monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: instance)
        assessment = queued_csv(api_env)
        last = api_env.settings.queue_max_receives
        result = run_worker("tenant-a", assessment.assessment_id, receive_count=last)
        assert len(result["batchItemFailures"]) == 1
        assert item_of(api_env, "tenant-a", assessment)["status"] == "QUEUED"
        assert result_keys(api_env) == []

    def test_a_budget_overrun_on_the_last_delivery_still_fails_the_item(
        self, api_env: Any, provider: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only the pricing outage is exempt: an input too slow to ever finish must end."""
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        assessment = queued_csv(api_env)
        after_call(api_env.s3, "GetObject", lambda parsed: clock.__setitem__(0, clock[0] + 1000))
        last = api_env.settings.queue_max_receives
        assert run_worker("tenant-a", assessment.assessment_id, receive_count=last) == OK
        assert item_of(api_env, "tenant-a", assessment)["status"] == "FAILED"
