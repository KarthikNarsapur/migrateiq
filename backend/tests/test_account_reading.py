"""Testing a connection and reading a connected account, from the API call to the queued
assessment. AWS's sign-in service and the collector are stand-ins here; test_account_access.py
tests the real sign-in and the real process."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    UPLOAD_BUCKET,
    FakeContext,
    api_event,
    delayed_message_count,
    process_body,
    put_object,
    queued_messages,
    response_body,
    run_worker,
    seed_assessment,
    sqs_record,
    worker_event,
)
from migrateiq.common import aws
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import VIOLATION_EVENT, TenantRepository
from migrateiq.handlers import (
    account_reader,
    assessment_delete,
    assessment_get,
    assessment_list,
    assessment_start,
    connections,
)
from migrateiq.services import account_reading, limits
from migrateiq.services import connections as service
from migrateiq.services.account_access import AccessError, AccessProblem
from test_account_access import Sts, aws_error
from test_aws_inventory import encode, valid

OK = {"batchItemFailures": []}
OWN = "444455556666"
ACCOUNT = "111122223333"
JSON_TYPE = "application/json"
REFUSALS = [AccessProblem.ROLE_REFUSED, AccessProblem.EXTERNAL_ID_NOT_REQUIRED]


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **amount: float) -> None:
        self.now += timedelta(**amount)


class World:
    """One deployment: the API function, the two queues and the reader, driven by hand."""

    def __init__(self, env: Any, sts: Sts, clock: Clock) -> None:
        self.env, self.sts, self.clock = env, sts, clock
        self.collected: list[dict[str, Any]] = []
        self.during: Callable[[], None] = lambda: None
        self.result: bytes | Exception = encode(valid())

    def collect(self, credentials: Any, *, label: str, seconds: float) -> bytes:
        self.collected.append({"label": label, "seconds": seconds, "credentials": credentials})
        self.during()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def api(
        self,
        method: str,
        action: str = "",
        *,
        connection_id: str | None = None,
        body: Any = None,
        tenant: str = "tenant-a",
    ) -> dict[str, Any]:
        path = None if connection_id is None else {"connection_id": connection_id}
        event = api_event(body=body, tenant=tenant, path=path)
        event["httpMethod"] = method
        event["resource"] = "/connections" + ("/{connection_id}" if connection_id else "") + action
        context = FakeContext(10_000)
        context.invoked_function_arn = f"arn:aws:lambda:ap-south-1:{OWN}:function:x"  # type: ignore[attr-defined]
        return connections.handler(event, context)

    def connect(
        self, tenant: str = "tenant-a", status: str = "CONNECTED", account: str = ACCOUNT
    ) -> str:
        body = {"account_id": account, "label": f"Label of {tenant}"}
        connection_id = response_body(self.api("POST", body=body, tenant=tenant))["connection_id"]
        if status != "UNTESTED":
            self.repo(tenant).transition_status(
                f"CONNECTION#{connection_id}", expected="UNTESTED", new=status
            )
        self.sts.accepted.add(self.stored(connection_id, tenant)["external_id"])
        return connection_id

    def repo(self, tenant: str = "tenant-a") -> TenantRepository:
        return TenantRepository(self.env.table, TenantContext(tenant))

    def stored(self, connection_id: str, tenant: str = "tenant-a") -> dict[str, Any]:
        item = self.repo(tenant).get_item(f"CONNECTION#{connection_id}")
        assert item is not None
        return item

    def listed(self, connection_id: str) -> dict[str, Any]:
        rows = response_body(self.api("GET"))["connections"]
        (row,) = [one for one in rows if one["connection_id"] == connection_id]
        return row

    def test(self, connection_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.api("POST", "/test", connection_id=connection_id, body={}, **kwargs)

    def read(self, connection_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.api("POST", "/assessments", connection_id=connection_id, body={}, **kwargs)

    def reading(self, tenant: str = "tenant-a", **kwargs: Any) -> str:
        response = self.read(self.connect(tenant, **kwargs), tenant=tenant)
        assert response["statusCode"] == 202, response["body"]
        assert response_body(response)["status"] == "READING"
        return response_body(response)["assessment_id"]

    def assessment(self, assessment_id: str, tenant: str = "tenant-a") -> dict[str, Any] | None:
        return self.repo(tenant).get_item(f"ASSESSMENT#{assessment_id}")

    def messages(self, queue_url: str) -> list[str]:
        """Take the messages off a queue."""
        found = self.env.sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10)
        for one in found.get("Messages", []):
            self.env.sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=one["ReceiptHandle"])
        return [one["Body"] for one in found.get("Messages", [])]

    def deliver(self, *bodies: Any) -> dict[str, Any]:
        context = FakeContext(840_000)
        context.invoked_function_arn = f"arn:aws:lambda:ap-south-1:{OWN}:function:x"  # type: ignore[attr-defined]
        return account_reader.handler(worker_event(*[sqs_record(b) for b in bodies]), context)

    def run_reads(self) -> dict[str, Any]:
        return self.deliver(*self.messages(self.env.reads_queue_url))

    def run_tests(self) -> dict[str, Any]:
        return self.deliver(*self.messages(self.env.tests_queue_url))

    def files(self) -> list[str]:
        found = self.env.s3.list_objects_v2(Bucket=UPLOAD_BUCKET).get("Contents", [])
        return [one["Key"] for one in found]


@pytest.fixture
def world(api_env: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any) -> World:
    sts = Sts(lambda given: given in sts.accepted)
    sts.accepted = set()  # type: ignore[attr-defined]
    clock = Clock()
    made = World(api_env, sts, clock)
    made.logs = log_capture  # type: ignore[attr-defined]
    for module in (service, account_reading, limits):
        monkeypatch.setattr(module, "utc_now", clock)
    for module in (connections, account_reader):
        monkeypatch.setattr(module, "logger", log_capture.logger)
    monkeypatch.setattr(aws, "sts_client", lambda _settings: sts)
    monkeypatch.setattr(account_reading, "collect", made.collect)
    return made


class TestIsolation:
    @pytest.mark.parametrize("action", ["test", "read"])
    def test_another_tenants_connection_is_a_404_like_a_missing_one(
        self, world: World, action: str
    ) -> None:
        theirs = world.connect("tenant-b")
        call = getattr(world, action)
        foreign, missing = call(theirs), call(str(uuid.uuid4()))
        assert foreign["statusCode"] == missing["statusCode"] == 404
        assert foreign["body"] == missing["body"]
        assert world.stored(theirs, "tenant-b")["status"] == "CONNECTED"
        assert world.messages(world.env.reads_queue_url) == []
        assert world.messages(world.env.tests_queue_url) == []

    def test_a_forged_message_reaches_nothing_of_another_tenant(self, world: World) -> None:
        theirs = world.reading("tenant-b")
        connection = world.connect("tenant-b", status="TESTING", account="999988887777")
        read = process_body("tenant-a", theirs, "read")
        test = {"v": 1, "kind": "test", "tenant_id": "tenant-a", "connection_id": connection}
        assert world.deliver(read, test) == OK
        assert world.sts.calls == [] and world.collected == [] and world.files() == []
        assert world.assessment(theirs, "tenant-b")["status"] == "READING"  # type: ignore[index]
        assert world.stored(connection, "tenant-b")["status"] == "TESTING"

    def test_an_assessment_that_names_another_tenants_connection_is_not_read(
        self, world: World
    ) -> None:
        mine, theirs = world.reading(), world.connect("tenant-b")
        world.env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": f"ASSESSMENT#{mine}"},
            UpdateExpression="SET connection_id = :c",
            ExpressionAttributeValues={":c": theirs},
        )
        assert world.run_reads() == OK
        assert world.sts.calls == []
        assert world.assessment(mine)["failed_reason"] == "connection_gone"  # type: ignore[index]

    def test_a_file_key_outside_the_tenants_own_folder_is_not_written(self, world: World) -> None:
        mine = world.reading()
        world.env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": f"ASSESSMENT#{mine}"},
            UpdateExpression="SET upload_key = :k",
            ExpressionAttributeValues={":k": f"incoming/tenant-b/{mine}/{uuid.uuid4()}"},
        )
        assert world.run_reads() == OK
        assert world.files() == [] and world.sts.calls == []
        assert VIOLATION_EVENT in world.logs.text  # type: ignore[attr-defined]

    def test_two_tenants_with_the_same_account_share_nothing(self, world: World) -> None:
        first, second = world.reading("tenant-a"), world.reading("tenant-b")
        assert world.run_reads() == OK
        used = [call["ExternalId"] for call in world.sts.calls if "ExternalId" in call]
        ids = {
            tenant: world.repo(tenant).query("CONNECTION#").items[0]["external_id"]
            for tenant in ("tenant-a", "tenant-b")
        }
        assert ids["tenant-a"] != ids["tenant-b"]
        assert [one for one in used if one in ids.values()] in (
            [ids["tenant-a"], ids["tenant-b"]],
            [ids["tenant-b"], ids["tenant-a"]],
        )
        assert {one["label"] for one in world.collected} == {
            "Label of tenant-a",
            "Label of tenant-b",
        }
        folders = {f"incoming/tenant-a/{first}", f"incoming/tenant-b/{second}"}
        assert {key.rsplit("/", 1)[0] for key in world.files()} == folders


class TestRequests:
    @pytest.mark.parametrize("action", ["/test", "/assessments"])
    @pytest.mark.parametrize("body", [{"external_id": "x"}, {"role_name": "Admin"}, {"a": 1}])
    def test_fields_in_the_body_are_refused(self, world: World, action: str, body: Any) -> None:
        connection_id = world.connect()
        response = world.api("POST", action, connection_id=connection_id, body=body)
        assert response["statusCode"] == 400

    def test_an_unknown_route_is_refused(self, world: World) -> None:
        assert world.api("PUT")["statusCode"] == 400
        assert world.api("POST", "/other", connection_id=world.connect())["statusCode"] == 400

    @pytest.mark.parametrize("status", ["UNTESTED", "TESTING", "REFUSED"])
    def test_only_a_connection_that_works_is_read(self, world: World, status: str) -> None:
        assert world.read(world.connect(status=status))["statusCode"] == 409
        assert world.messages(world.env.reads_queue_url) == []

    @pytest.mark.parametrize(
        ("action", "limit", "window"),
        [("test", 10, {"hours": 1}), ("read", 5, {"days": 1})],
    )
    def test_the_limits_are_per_tenant_and_per_window(
        self, world: World, action: str, limit: int, window: dict[str, int]
    ) -> None:
        mine, theirs = world.connect(), world.connect("tenant-b")
        if action == "test":
            codes = [world.test(mine)["statusCode"] for _ in range(limit)]
        else:
            codes = []
            for _ in range(limit):
                codes.append(world.read(mine)["statusCode"])
                world.run_reads()
        assert set(codes) == {202}
        refused = getattr(world, action)(mine)
        assert refused["statusCode"] == 429
        assert response_body(refused)["error"]["code"] == "limit_reached"
        assert getattr(world, action)(theirs, tenant="tenant-b")["statusCode"] == 202
        world.clock.forward(**window)
        assert getattr(world, action)(mine)["statusCode"] == 202

    @pytest.mark.parametrize("action", ["test", "read"])
    def test_a_queue_that_does_not_answer_costs_nothing(
        self, world: World, action: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = world.connect()

        def broken(*_: Any) -> None:
            raise RuntimeError(ACCOUNT)

        with monkeypatch.context() as patch:
            patch.setattr(service.AccountQueues, "send_test", broken)
            patch.setattr(service.AccountQueues, "send_read", broken)
            for _ in range(12):
                assert getattr(world, action)(connection_id)["statusCode"] == 503
        assert world.stored(connection_id)["status"] == "CONNECTED"
        assert world.repo().query("ASSESSMENT#").items == []
        assert getattr(world, action)(connection_id)["statusCode"] == 202

    def test_a_connection_is_read_once_at_a_time(self, world: World) -> None:
        connection_id = world.connect()
        assert world.read(connection_id)["statusCode"] == 202
        for _ in range(8):  # more than the limit of a day: a refusal uses none of it
            again = world.read(connection_id)
            assert again["statusCode"] == 409
            assert response_body(again)["error"]["code"] == "reading_in_progress"
        assert len(world.repo().query("ASSESSMENT#").items) == 1
        world.run_reads()
        assert world.read(connection_id)["statusCode"] == 202

    @pytest.mark.parametrize(
        ("owner", "step", "first", "second"),
        [
            (service, "take_slot", 409, 202),
            (service.WorkQueue, "send_expiry_check", 409, 202),
            (TenantRepository, "replace_attribute_if", 409, 202),
            (service.AccountQueues, "send_read", 202, 409),
        ],
    )
    def test_of_two_requests_at_the_same_moment_one_reads(
        self,
        world: World,
        monkeypatch: pytest.MonkeyPatch,
        owner: Any,
        step: str,
        first: int,
        second: int,
    ) -> None:
        connection_id = world.connect()
        real, inner = getattr(owner, step), []

        def meanwhile(*args: Any, **kwargs: Any) -> Any:
            if not inner:
                inner.append(None)
                inner.append(world.read(connection_id)["statusCode"])
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, step, meanwhile)
        assert world.read(connection_id)["statusCode"] == first
        assert inner == [None, second]
        assert len(world.repo().query("ASSESSMENT#").items) == 1
        assert len(world.messages(world.env.reads_queue_url)) == 1
        assert len(world.repo().query("LIMIT#READ").items) == 1

    @pytest.mark.parametrize("cut_off_at", ["send_read", "send_expiry_check"])
    def test_a_request_that_is_cut_off_leaves_nothing_that_cannot_end(
        self, world: World, monkeypatch: pytest.MonkeyPatch, cut_off_at: str
    ) -> None:
        def stopped(*_: Any) -> None:
            raise KeyboardInterrupt

        owner = service.AccountQueues if cut_off_at == "send_read" else service.WorkQueue
        monkeypatch.setattr(owner, cut_off_at, stopped)
        with pytest.raises(KeyboardInterrupt):
            world.read(world.connect())
        waiting = len(world.repo().query("ASSESSMENT#").items)
        assert waiting == delayed_message_count(world.env) == (cut_off_at == "send_read")

    def test_without_an_expiry_check_nothing_is_read(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*_: Any) -> None:
            raise RuntimeError

        monkeypatch.setattr(service.WorkQueue, "send_expiry_check", broken)
        assert world.read(world.connect())["statusCode"] == 503
        for prefix in ("ASSESSMENT#", "LIMIT#"):
            assert world.repo().query(prefix).items == []
        assert world.messages(world.env.reads_queue_url) == []

    def test_a_reading_is_in_the_history_and_has_an_expiry_check(self, world: World) -> None:
        assessment_id = world.reading()
        rows = response_body(assessment_list.handler(api_event(), FakeContext()))["assessments"]
        (row,) = rows
        assert row["assessment_id"] == assessment_id
        assert (row["status"], row["kind"], row["connected"], row["file_name"]) == (
            "READING",
            "aws_account",
            True,
            "Label of tenant-a",
        )
        assert delayed_message_count(world.env) == 1


class TestTheTest:
    def test_a_role_that_is_right(self, world: World) -> None:
        connection_id = world.connect(status="UNTESTED")
        answer = response_body(world.test(connection_id))
        assert (answer["status"], answer["problem"]) == ("TESTING", None)
        assert world.run_tests() == OK
        row = world.listed(connection_id)
        assert (row["status"], row["problem"]) == ("CONNECTED", None)
        assert row["tested_at"] == world.clock.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert len(world.sts.calls) == 3
        assert world.collected == []

    @pytest.mark.parametrize(
        ("accepts", "status", "problem"),
        [
            (lambda given: False, "REFUSED", "role_refused"),
            (lambda given: True, "REFUSED", "external_id_not_required"),
            (lambda given: aws_error("Throttling"), "UNTESTED", "try_again"),
        ],
    )
    def test_what_is_wrong(self, world: World, accepts: Any, status: str, problem: str) -> None:
        connection_id = world.connect()
        world.sts.accepts = accepts
        world.test(connection_id)
        assert world.run_tests() == OK
        row = world.listed(connection_id)
        assert (row["status"], row["problem"]) == (status, problem)
        assert (account_reading.REFUSED_EVENT in world.logs.text) == (status == "REFUSED")  # type: ignore[attr-defined]
        assert world.read(connection_id)["statusCode"] == 409

    def test_a_second_message_and_a_disconnect_change_nothing(self, world: World) -> None:
        connection_id = world.connect()
        world.test(connection_id)
        world.test(connection_id)  # a repeat, in case the first was lost
        messages = world.messages(world.env.tests_queue_url)
        assert len(messages) == 2
        assert world.deliver(messages[0]) == OK
        assert world.deliver(messages[1]) == OK
        assert len(world.sts.calls) == 3
        world.test(connection_id)
        assert world.api("DELETE", connection_id=connection_id)["statusCode"] == 200
        assert world.run_tests() == OK
        assert len(world.sts.calls) == 3
        assert world.repo().query("CONNECTION#").items == []


def start(assessment_id: str, body: Any = None) -> dict[str, Any]:
    event = api_event(path={"assessment_id": assessment_id}, body=body or {})
    return response_body(assessment_start.handler(event, FakeContext()))


def got(assessment_id: str) -> dict[str, Any]:
    event = api_event(path={"assessment_id": assessment_id})
    return response_body(assessment_get.handler(event, FakeContext()))


def delete(assessment_id: str) -> int:
    event = api_event(path={"assessment_id": assessment_id})
    return assessment_delete.handler(event, FakeContext())["statusCode"]


class TestTheReading:
    def test_from_the_click_to_the_queued_assessment(self, world: World) -> None:
        assessment_id = world.reading()
        world.env.calls.clear()
        assert start(assessment_id) == got(assessment_id) == {"status": "READING"}
        assert world.env.calls.operations == []  # there is no file yet, so S3 is not asked

        assert world.run_reads() == OK
        (put,) = world.env.calls.params("PutObject")
        assert put["ServerSideEncryption"] == "aws:kms"
        assert put["SSEKMSKeyId"] == world.env.settings.data_kms_key_arn
        assert put["ContentType"] == JSON_TYPE
        item = world.assessment(assessment_id)
        assert item is not None and put["Key"] == item["upload_key"]
        assert put["Body"] == world.result
        (collected,) = world.collected
        assert collected["seconds"] <= 720
        assert start(assessment_id) == {"status": "PENDING"}  # not scanned yet

        put_object(world.env, item["upload_key"], encode(valid()), content_type=JSON_TYPE)
        assert start(assessment_id)["status"] == "QUEUED"
        assert process_body("tenant-a", assessment_id) in queued_messages(world.env)

    def test_a_move_that_is_chosen_during_the_reading_is_kept(self, world: World) -> None:
        assessment_id = world.reading()
        move = {"target_region": "ap-southeast-1", "account": "same", "both_sides_days": 30}
        assert start(assessment_id, {"move": move}) == {"status": "READING"}
        assert start(assessment_id) == {"status": "READING"}
        assert start(assessment_id, {"move": {**move, "both_sides_days": 7}})["status"] == "READING"
        world.run_reads()
        item = world.assessment(assessment_id)
        assert item is not None
        assert (item["status"], item["move"]["both_sides_days"]) == ("UPLOAD_PENDING", 7)

    def test_of_two_copies_that_both_saw_no_start_one_reads(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment_id = world.reading()
        (message,) = world.messages(world.env.reads_queue_url)
        before = [world.assessment(assessment_id)]
        real = TenantRepository.get_item

        def late(repo: TenantRepository, sk: str) -> Any:
            return before.pop() if before else real(repo, sk)

        def second() -> None:
            world.during = lambda: None
            with monkeypatch.context() as patch:
                patch.setattr(TenantRepository, "get_item", late)
                assert world.deliver(message) == OK
            assert before == []

        world.during = second
        assert world.deliver(message) == OK
        assert len(world.collected) == 1

    def test_a_file_that_is_not_clean_is_rejected(self, world: World) -> None:
        assessment_id = world.reading()
        world.run_reads()
        item = world.assessment(assessment_id)
        assert item is not None
        put_object(world.env, item["upload_key"], b"{}", tag="THREATS_FOUND")
        assert start(assessment_id)["status"] == "REJECTED"

    def test_a_message_that_comes_twice_causes_one_reading(self, world: World) -> None:
        world.reading()
        (message,) = world.messages(world.env.reads_queue_url)

        def again() -> None:
            world.during = lambda: None
            assert world.deliver(message) == OK

        world.during = again  # the second copy arrives while the first is working
        assert world.deliver(message) == OK
        assert world.deliver(message) == OK
        assert len(world.collected) == 1 and len(world.files()) == 1

    def test_a_reading_that_was_cut_off_is_not_done_again(self, world: World) -> None:
        assessment_id = world.reading()
        (message,) = world.messages(world.env.reads_queue_url)
        world.during = lambda: (_ for _ in ()).throw(KeyboardInterrupt())  # stopped by Lambda
        with pytest.raises(KeyboardInterrupt):
            world.deliver(message)
        world.clock.forward(minutes=14)
        assert world.deliver(message) == OK
        assert got(assessment_id) == {"status": "READING"}
        world.clock.forward(minutes=2)
        assert world.deliver(message) == OK
        answer = got(assessment_id)
        assert (answer["status"], answer["code"]) == ("FAILED", "try_again")
        assert len(world.collected) == 1

    @pytest.mark.parametrize("problem", ["account_too_large", "account_not_read", "try_again"])
    def test_a_reading_that_fails_says_why(self, world: World, problem: str) -> None:
        assessment_id = world.reading()
        world.result = AccessError(AccessProblem(problem), 1)
        assert world.run_reads() == OK
        assert got(assessment_id) == {
            "status": "FAILED",
            "message": "The assessment could not be completed. Read the account again to retry.",
            "code": problem,
        }
        assert world.files() == []

    @pytest.mark.parametrize("problem", REFUSALS)
    def test_a_role_that_changed_ends_the_connection_too(
        self, world: World, problem: AccessProblem
    ) -> None:
        assessment_id = world.reading()
        refused = problem == AccessProblem.ROLE_REFUSED
        world.sts.accepts = lambda given: not refused
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == str(problem)
        assert world.collected == []
        (connection,) = world.repo().query("CONNECTION#").items
        assert (connection["status"], connection["problem"]) == ("REFUSED", str(problem))

    def test_an_unexpected_error_is_not_read_again_and_names_nothing(self, world: World) -> None:
        assessment_id = world.reading()
        world.result = RuntimeError(f"arn:aws:iam::{ACCOUNT}:role/x")
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "try_again"
        assert ACCOUNT not in world.logs.text  # type: ignore[attr-defined]

    def test_after_a_disconnect_nobody_signs_in(self, world: World) -> None:
        assessment_id = world.reading()
        (connection,) = world.repo().query("CONNECTION#").items
        world.api("DELETE", connection_id=connection["sk"].removeprefix("CONNECTION#"))
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "connection_gone"
        assert world.sts.calls == []
        assert delete(assessment_id) == 200  # at once: there was no upload form to wait for

    def test_our_own_account_is_never_read(self, world: World) -> None:
        assessment_id = world.reading()
        (connection,) = world.repo().query("CONNECTION#").items
        world.env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": connection["sk"]},
            UpdateExpression="SET account_id = :a",
            ExpressionAttributeValues={":a": OWN},
        )
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "role_refused"
        assert world.sts.calls == []

    def test_an_assessment_that_ended_meanwhile_gets_no_file(self, world: World) -> None:
        gone, expired = world.reading(), None

        def remove() -> None:
            world.repo().delete_item(f"ASSESSMENT#{gone}")

        world.during = remove
        assert world.run_reads() == OK
        assert world.files() == []

        expired = response_body(
            world.read(world.repo().query("CONNECTION#").items[0]["sk"].split("#")[1])
        )["assessment_id"]

        def expire() -> None:
            world.repo().transition_status(
                f"ASSESSMENT#{expired}", expected="READING", new="EXPIRED"
            )

        world.during = expire
        assert world.run_reads() == OK
        assert world.files() == []
        assert got(expired)["status"] == "EXPIRED"

    def test_it_cannot_be_deleted_while_it_is_read(self, world: World) -> None:
        assessment_id = world.reading()
        # Older than an upload form is valid, which would be a reason of its own.
        world.env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": f"ASSESSMENT#{assessment_id}"},
            UpdateExpression="SET created_at = :c",
            ExpressionAttributeValues={
                ":c": (world.clock.now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            },
        )
        assert delete(assessment_id) == 409
        world.run_reads()
        assert world.assessment(assessment_id) is not None

    def test_a_database_that_does_not_answer_returns_the_message_unread(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        world.reading()
        (message,) = world.messages(world.env.reads_queue_url)

        def broken(*_: Any, **__: Any) -> Any:
            raise ClientError({"Error": {"Code": "InternalServerError"}}, "UpdateItem")

        with monkeypatch.context() as patch:
            patch.setattr(TenantRepository, "replace_attribute_if", broken)
            assert len(world.deliver(message)["batchItemFailures"]) == 1
        assert world.collected == []
        assert world.deliver(message) == OK
        assert len(world.collected) == 1

    @pytest.mark.parametrize("failures", [2, 3])
    def test_a_paid_reading_is_not_lost_to_a_short_database_failure(
        self, world: World, monkeypatch: pytest.MonkeyPatch, failures: int
    ) -> None:
        assessment_id = world.reading()
        real, left = TenantRepository.transition_status, [None] * failures
        monkeypatch.setattr(account_reading.time, "sleep", lambda _: None)

        def flaky(*args: Any, **kwargs: Any) -> bool:
            if left:
                left.pop()
                raise ClientError({"Error": {"Code": "InternalServerError"}}, "UpdateItem")
            return real(*args, **kwargs)

        monkeypatch.setattr(TenantRepository, "transition_status", flaky)
        (message,) = world.messages(world.env.reads_queue_url)
        failed = world.deliver(message)["batchItemFailures"]
        assert len(failed) == (failures == 3)
        if failures == 3:
            world.clock.forward(minutes=16)
            assert world.deliver(message) == OK
            assert got(assessment_id)["code"] == "try_again"
        else:
            assert start(assessment_id) == {"status": "PENDING"}
        assert len(world.collected) == 1

    def test_a_failed_write_of_the_file_ends_the_assessment(self, world: World) -> None:
        assessment_id = world.reading()
        world.env.s3.delete_bucket(Bucket=UPLOAD_BUCKET)
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "try_again"

    def test_no_identifier_and_no_credential_reaches_a_log(self, world: World) -> None:
        connection_id = world.connect()
        external_id = world.stored(connection_id)["external_id"]
        world.test(connection_id)
        world.run_tests()
        world.read(connection_id)
        world.run_reads()
        world.sts.accepts = lambda given: False
        world.read(connection_id)
        world.run_reads()
        text = world.logs.text  # type: ignore[attr-defined]
        assert "account_read" in text and "connection_refused" in text
        for secret in (ACCOUNT, external_id, "MigrateIQReadOnly", "Label of", '"a"', '"b"', '"c"'):
            assert secret not in text


class TestQueues:
    def test_neither_worker_takes_the_others_messages(self, world: World) -> None:
        assessment_id = world.reading()
        assert world.deliver(process_body("tenant-a", assessment_id, "process")) == OK
        assert world.deliver(process_body("tenant-a", assessment_id, "expire")) == OK
        assert world.deliver(process_body("tenant-a", assessment_id, "test")) == OK
        assert run_worker("tenant-a", assessment_id, kind="read") == OK
        assert world.sts.calls == [] and world.collected == []
        assert got(assessment_id) == {"status": "READING"}
        assert world.logs.text.count("queue_message_rejected") == 3  # type: ignore[attr-defined]


class TestExpiry:
    @pytest.mark.parametrize(
        ("status", "extra", "minutes", "ends"),
        [
            ("READING", {}, 61, True),
            ("READING", {}, 59, False),
            # The clock starts again when the reading starts.
            ("READING", {"reading_started_at": 59}, 90, False),
            ("READING", {"reading_started_at": 61}, 90, True),
            # The file waits a day from the moment it was written, for a customer who left.
            ("UPLOAD_PENDING", {"read_at": 23 * 60}, 30 * 60, False),
            ("UPLOAD_PENDING", {"read_at": 24 * 60 + 1}, 30 * 60, True),
            ("UPLOAD_PENDING", {}, 61, True),  # an uploaded file, as before
        ],
    )
    def test_how_long_each_state_may_take(
        self, api_env: Any, status: str, extra: dict[str, int], minutes: int, ends: bool
    ) -> None:
        def ago(amount: int) -> str:
            return (datetime.now(UTC) - timedelta(minutes=amount)).strftime("%Y-%m-%dT%H:%M:%SZ")

        found = seed_assessment(
            api_env,
            "tenant-a",
            status=status,
            content_type=JSON_TYPE,
            extra={"created_at": ago(minutes)} | {k: ago(v) for k, v in extra.items()},
        )
        assert run_worker("tenant-a", found.assessment_id, kind="expire") == OK
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(found.sk)
        assert item is not None
        assert (item["status"] == "EXPIRED") == ends
        assert delayed_message_count(api_env) == (0 if ends else 1)
