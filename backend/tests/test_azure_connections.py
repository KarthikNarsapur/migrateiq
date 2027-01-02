"""Connections of the kind Azure (docs/azure-connect-design.md, "The contract"). Cross-tenant
negative tests first. The sign-in to Azure does not exist yet, so a test's result is stored here
the way its function will do it, with store_azure_test."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from api_helpers import FakeContext, api_event, response_body
from migrateiq.common import aws
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import InternalError
from migrateiq.common.tenancy import TenantRepository
from migrateiq.handlers import assessment_list, assessment_start
from migrateiq.services import connections as service
from migrateiq.services.connections import MAX_CONNECTIONS, store_azure_test
from test_account_reading import OK, World, world  # noqa: F401 - world is a fixture
from test_connections import call, logs  # noqa: F401 - logs is a fixture

DIRECTORY = "0a1b2c3d-1111-4222-8333-44445555aaaa"
APPLICATION = "9f8e7d6c-6666-4777-8888-99990000bbbb"
OTHER = "12345678-aaaa-4bbb-8ccc-ddddeeeeffff"
IDS = {"directory_id": DIRECTORY, "application_id": APPLICATION}
NEW_IDS = {"directory_id": OTHER, "application_id": APPLICATION}
ZERO = "00000000-0000-0000-0000-000000000000"
QUEUES = ("AZURE_READS_QUEUE_URL", "AZURE_TESTS_QUEUE_URL")
FIELDS = {
    "connection_id",
    "kind",
    "external_id",
    "label",
    "status",
    "created_at",
    "tested_at",
    "problem",
    "directory_last4",
    "application_last4",
    "subscriptions",
}


@pytest.fixture
def azure(api_env: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The same deployment as api_env, with Azure switched on."""
    for name in QUEUES:
        url = api_env.sqs.create_queue(QueueName=f"migrateiq-test-{name}")["QueueUrl"]
        monkeypatch.setenv(name, url)
        setattr(api_env, name, url)
    return api_env


def switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in QUEUES:
        monkeypatch.delenv(name)


def create(tenant: str = "tenant-a", label: str = "Azure dev") -> str:
    response = call("POST", {"kind": "azure", "label": label}, tenant=tenant)
    assert response["statusCode"] == 201, response["body"]
    return response_body(response)["connection_id"]


def ask_test(connection_id: str, body: Any, tenant: str = "tenant-a") -> dict[str, Any]:
    return call("POST", body, connection_id=connection_id, action="/test", tenant=tenant)


def read(connection_id: str, tenant: str = "tenant-a") -> dict[str, Any]:
    return call("POST", {}, connection_id=connection_id, action="/assessments", tenant=tenant)


def outcome(response: dict[str, Any]) -> tuple[int, str]:
    return response["statusCode"], response_body(response)["error"]["code"]


def repo_of(env: Any, tenant: str = "tenant-a") -> TenantRepository:
    return TenantRepository(env.table, TenantContext(tenant))


def stored(env: Any, connection_id: str, tenant: str = "tenant-a") -> dict[str, Any]:
    item = repo_of(env, tenant).get_item(f"CONNECTION#{connection_id}")
    assert item is not None
    return item


def finish(
    env: Any,
    connection_id: str,
    problem: str | None = None,
    *,
    tested: dict[str, Any] | None = None,
    tenant: str = "tenant-a",
) -> bool:
    return store_azure_test(
        repo=repo_of(env, tenant),
        connection_id=connection_id,
        tested=tested or stored(env, connection_id, tenant),
        problem=problem,
        subscriptions=3 if problem is None else None,
    )


def connected(env: Any, tenant: str = "tenant-a") -> str:
    connection_id = create(tenant)
    assert ask_test(connection_id, IDS, tenant)["statusCode"] == 202
    assert finish(env, connection_id, tenant=tenant)
    return connection_id


def listed(connection_id: str) -> dict[str, Any]:
    rows = response_body(call("GET"))["connections"]
    (row,) = [one for one in rows if one["connection_id"] == connection_id]
    return row


def messages(env: Any, url: str) -> list[dict[str, Any]]:
    found = env.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, VisibilityTimeout=0)
    return [json.loads(one["Body"]) for one in found.get("Messages", [])]


class TestIsolation:
    @pytest.mark.parametrize(
        ("method", "action", "body"),
        [
            ("DELETE", "", None),
            ("POST", "/test", {}),
            ("POST", "/test", NEW_IDS),
            ("POST", "/test", {"directory_id": "common", "application_id": "x"}),
            ("POST", "/assessments", {}),
        ],
    )
    def test_another_tenants_connection_is_a_404_like_a_missing_one(
        self, azure: Any, method: str, action: str, body: Any
    ) -> None:
        theirs = connected(azure, "tenant-b")
        before = stored(azure, theirs, "tenant-b")
        foreign, missing = (
            call(method, body, connection_id=one, action=action)
            for one in (theirs, str(uuid.uuid4()))
        )
        assert foreign["statusCode"] == missing["statusCode"] == 404
        assert foreign["body"] == missing["body"]
        assert stored(azure, theirs, "tenant-b") == before
        assert response_body(call("GET"))["connections"] == []

    def test_a_result_cannot_be_stored_for_another_tenant(self, azure: Any) -> None:
        theirs = create("tenant-b")
        ask_test(theirs, IDS, "tenant-b")
        record = stored(azure, theirs, "tenant-b")
        assert finish(azure, theirs, tested=record) is False
        assert stored(azure, theirs, "tenant-b") == record

    def test_the_same_ids_of_two_tenants_are_not_mentioned_and_get_two_codes(
        self, azure: Any
    ) -> None:
        mine, theirs = connected(azure), connected(azure, "tenant-b")
        again = connected(azure)  # no check for duplicates in one tenant either
        codes = {
            stored(azure, one, tenant)["external_id"]
            for one, tenant in ((mine, "tenant-a"), (theirs, "tenant-b"), (again, "tenant-a"))
        }
        assert len(codes) == 3


class TestCreate:
    def test_the_answer_and_the_stored_record(self, azure: Any) -> None:
        row = listed(create())
        assert set(row) == FIELDS
        assert (row["kind"], row["status"], row["label"]) == ("azure", "UNTESTED", "Azure dev")
        assert uuid.UUID(row["external_id"]).version == 4
        for name in ("tested_at", "problem", "directory_last4", "application_last4"):
            assert row[name] is None
        assert row["subscriptions"] is None
        item = stored(azure, row["connection_id"])
        assert set(item) == {"sk", "status", "kind", "external_id", "label", "created_at"}

    @pytest.mark.parametrize(
        "body",
        [
            {"kind": "azure"},
            {"kind": "azure", "label": "x", "external_id": str(uuid.uuid4())},
            {"kind": "azure", "label": "x", "account_id": "111122223333"},
            {"kind": "azure", "label": "x", **IDS},
            {"kind": "azure", "label": "x", "tenant_id": "tenant-b"},
            {"kind": "azure", "label": "=1+1"},
            {"kind": "Azure", "label": "x"},
            {"kind": "aws", "label": "x"},
            {"kind": ["azure"], "label": "x"},
            {"kind": None, "account_id": "111122223333", "label": "x"},
            {"label": "x"},
        ],
    )
    def test_any_other_body_is_refused(self, azure: Any, body: Any) -> None:
        assert outcome(call("POST", body)) == (400, "validation_error")
        assert azure.table.scan()["Items"] == []

    def test_both_kinds_share_the_limit_and_do_not_disturb_each_other(self, azure: Any) -> None:
        create()
        for number in range(MAX_CONNECTIONS - 1):  # an AWS one next to an Azure one, too
            made = call("POST", {"account_id": f"{number:012d}", "label": "Dev"})
            assert made["statusCode"] == 201
        aws_body = {"account_id": "111122223333", "label": "Dev"}
        assert outcome(call("POST", aws_body)) == (409, "conflict")
        azure_body = {"kind": "azure", "label": "x"}
        assert outcome(call("POST", azure_body)) == (409, "too_many_connections")


class TestTheIds:
    @pytest.mark.parametrize("field", ["directory_id", "application_id"])
    @pytest.mark.parametrize(
        "value",
        [
            "common",
            "organizations",
            "",
            ZERO,
            f" {DIRECTORY}",
            f"{DIRECTORY} ",
            f"{DIRECTORY}\n",
            f"{DIRECTORY}/x",
            f"../{DIRECTORY[3:]}",
            f"{{{DIRECTORY}}}",
            f"urn:uuid:{DIRECTORY}",
            DIRECTORY.replace("-", ""),
            DIRECTORY.replace("1", "\u0661"),  # a digit, but not an ASCII one
            DIRECTORY.replace("a", "\uff41"),
            "g" + DIRECTORY[1:],
            DIRECTORY[:-1],
            7,
            None,
            [DIRECTORY],
        ],
    )
    def test_anything_but_a_guid_is_refused(self, azure: Any, field: str, value: Any) -> None:
        connection_id = create()
        response = ask_test(connection_id, {**IDS, field: value})
        assert outcome(response) == (400, "invalid_ids")
        assert "directory_id" not in stored(azure, connection_id)
        assert messages(azure, azure.AZURE_TESTS_QUEUE_URL) == []

    @pytest.mark.parametrize(
        "body",
        [
            {"directory_id": DIRECTORY},
            {"application_id": APPLICATION},
            {**IDS, "external_id": str(uuid.uuid4())},
            {**IDS, "tenant_id": "tenant-b"},
            {"external_id": str(uuid.uuid4())},
        ],
    )
    def test_missing_and_unknown_fields_are_refused(self, azure: Any, body: Any) -> None:
        connection_id = create()
        before = stored(azure, connection_id)
        assert outcome(ask_test(connection_id, body)) == (400, "validation_error")
        assert stored(azure, connection_id) == before

    def test_they_are_stored_in_lower_case_and_only_their_ends_are_shown(self, azure: Any) -> None:
        connection_id = create()
        code = stored(azure, connection_id)["external_id"]
        response = ask_test(connection_id, {name: value.upper() for name, value in IDS.items()})
        row = response_body(response)
        assert response["statusCode"] == 202 and set(row) == FIELDS
        assert (row["status"], row["directory_last4"], row["application_last4"]) == (
            "TESTING",
            "aaaa",
            "bbbb",
        )
        item = stored(azure, connection_id)
        assert {name: item[name] for name in IDS} == IDS
        assert row["external_id"] == item["external_id"] == code
        assert listed(connection_id) == row
        for full in IDS.values():
            assert full not in response["body"].lower()

    def test_an_empty_body_tests_the_stored_ones(self, azure: Any) -> None:
        connection_id = create()
        assert outcome(ask_test(connection_id, {})) == (400, "ids_missing")
        ask_test(connection_id, IDS)
        assert finish(azure, connection_id, "azure_refused")
        assert ask_test(connection_id, {})["statusCode"] == 202
        assert {name: stored(azure, connection_id)[name] for name in IDS} == IDS

    def test_they_can_be_replaced_until_a_test_succeeded_once(self, azure: Any) -> None:
        connection_id = create()
        ask_test(connection_id, NEW_IDS)
        assert finish(azure, connection_id, "azure_refused")
        assert listed(connection_id)["status"] == "REFUSED"
        assert ask_test(connection_id, IDS)["statusCode"] == 202
        assert finish(azure, connection_id)
        row = listed(connection_id)
        assert (row["status"], row["problem"], row["subscriptions"]) == ("CONNECTED", None, 3)

        assert outcome(ask_test(connection_id, NEW_IDS)) == (409, "ids_fixed")
        assert listed(connection_id) == row
        upper = {name: value.upper() for name, value in IDS.items()}
        assert ask_test(connection_id, upper)["statusCode"] == 202
        assert outcome(ask_test(connection_id, NEW_IDS)) == (409, "ids_fixed")  # while it runs
        assert finish(azure, connection_id, "azure_refused")
        assert outcome(ask_test(connection_id, NEW_IDS)) == (409, "ids_fixed")
        row = listed(connection_id)
        assert (row["status"], row["problem"], row["subscriptions"]) == (
            "REFUSED",
            "azure_refused",
            3,  # of the last good test
        )


class TestTheRace:
    @pytest.mark.parametrize("changed", [NEW_IDS, IDS | {"application_id": OTHER}])
    @pytest.mark.parametrize("problem", [None, "azure_refused", "try_again"])
    def test_a_result_never_counts_for_other_ids_than_the_tested_ones(
        self, azure: Any, problem: str | None, changed: dict[str, str]
    ) -> None:
        connection_id = create()
        ask_test(connection_id, IDS)
        running = stored(azure, connection_id)  # what the test function signs in with
        assert ask_test(connection_id, changed)["statusCode"] == 202
        before = stored(azure, connection_id)
        assert finish(azure, connection_id, problem, tested=running) is False
        assert stored(azure, connection_id) == before
        assert before["status"] == "TESTING" and before.items() >= changed.items()
        assert len(messages(azure, azure.AZURE_TESTS_QUEUE_URL)) == 2  # the new IDs have their own
        assert finish(azure, connection_id)

    def test_a_failed_send_does_not_undo_the_test_of_a_later_request(
        self, azure: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = create()
        real = service.AccountQueues.send_test

        def meanwhile(*args: Any, **kwargs: Any) -> None:
            monkeypatch.setattr(service.AccountQueues, "send_test", real)
            assert ask_test(connection_id, NEW_IDS)["statusCode"] == 202
            raise RuntimeError

        monkeypatch.setattr(service.AccountQueues, "send_test", meanwhile)
        assert ask_test(connection_id, IDS)["statusCode"] == 503
        record = stored(azure, connection_id)
        assert record["status"] == "TESTING" and record.items() >= NEW_IDS.items()

    @pytest.mark.parametrize("retest", [False, True])
    def test_ids_do_not_change_when_a_test_succeeds_during_the_request(
        self, azure: Any, monkeypatch: pytest.MonkeyPatch, retest: bool
    ) -> None:
        connection_id = create()
        ask_test(connection_id, IDS)
        real = service.take_slot

        def meanwhile(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(service, "take_slot", real)
            assert finish(azure, connection_id)
            if retest:  # the status is again the one that the first request read
                assert ask_test(connection_id, {})["statusCode"] == 202
            return real(*args, **kwargs)

        monkeypatch.setattr(service, "take_slot", meanwhile)
        assert ask_test(connection_id, NEW_IDS)["statusCode"] == 409
        item = stored(azure, connection_id)
        assert item["directory_id"] == DIRECTORY
        assert item["status"] == ("TESTING" if retest else "CONNECTED")
        used = repo_of(azure).query("LIMIT#TEST").items
        assert len(used) == (2 if retest else 1)  # the refused request used none

    @pytest.mark.parametrize("first", [None, IDS])
    def test_of_two_requests_with_different_ids_at_once_one_wins(
        self, azure: Any, monkeypatch: pytest.MonkeyPatch, first: Any
    ) -> None:
        connection_id = create()
        if first:
            ask_test(connection_id, first)
        real = service.take_slot
        third = {"directory_id": OTHER, "application_id": OTHER}

        def meanwhile(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(service, "take_slot", real)
            assert ask_test(connection_id, NEW_IDS)["statusCode"] == 202
            return real(*args, **kwargs)

        monkeypatch.setattr(service, "take_slot", meanwhile)
        assert outcome(ask_test(connection_id, third)) == (409, "conflict")
        item = stored(azure, connection_id)
        assert {name: item[name] for name in IDS} == NEW_IDS

    def test_a_result_after_a_disconnect_or_a_second_one_changes_nothing(self, azure: Any) -> None:
        connection_id = create()
        ask_test(connection_id, IDS)
        running = stored(azure, connection_id)
        assert finish(azure, connection_id, tested=running) is True
        assert finish(azure, connection_id, "azure_refused", tested=running) is False
        assert listed(connection_id)["status"] == "CONNECTED"
        ask_test(connection_id, {})
        call("DELETE", connection_id=connection_id)
        assert finish(azure, connection_id, tested=running) is False
        assert repo_of(azure).query("CONNECTION#").items == []

    @pytest.mark.parametrize(
        ("start", "body", "after"),
        [
            ("new", IDS, "UNTESTED"),
            ("testing", NEW_IDS, "UNTESTED"),  # not TESTING: no message would ever end it
            ("refused", NEW_IDS, "UNTESTED"),
            ("refused", {}, "REFUSED"),
            ("connected", {}, "CONNECTED"),
        ],
    )
    def test_a_queue_that_does_not_answer(
        self, azure: Any, monkeypatch: pytest.MonkeyPatch, start: str, body: Any, after: str
    ) -> None:
        connection_id = create()
        if start != "new":
            ask_test(connection_id, IDS)
        if start in ("refused", "connected"):
            finish(azure, connection_id, "azure_refused" if start == "refused" else None)
        used = len(repo_of(azure).query("LIMIT#TEST").items)

        def broken(*_: Any) -> None:
            raise RuntimeError(DIRECTORY)

        monkeypatch.setattr(service.AccountQueues, "send_test", broken)
        assert ask_test(connection_id, body)["statusCode"] == 503
        row = listed(connection_id)
        assert row["status"] == after
        assert row["problem"] == ("azure_refused" if after == "REFUSED" else None)
        assert len(repo_of(azure).query("LIMIT#TEST").items) == used


class TestTheResult:
    @pytest.mark.parametrize(
        ("problem", "status"),
        [
            ("azure_refused", "REFUSED"),
            ("no_subscriptions", "REFUSED"),
            ("account_too_large", "REFUSED"),
            ("try_again", "UNTESTED"),
        ],
    )
    def test_each_problem_is_shown(self, azure: Any, problem: str, status: str) -> None:
        connection_id = create()
        ask_test(connection_id, IDS)
        assert finish(azure, connection_id, problem)
        row = listed(connection_id)
        assert (row["status"], row["problem"], row["subscriptions"]) == (status, problem, None)
        assert row["tested_at"] is not None
        assert read(connection_id)["statusCode"] == 409

    @pytest.mark.parametrize(
        ("changes", "problem", "subscriptions"),
        [
            ({}, "role_refused", None),
            ({}, None, None),
            ({}, None, 0),
            ({}, None, True),
            ({}, "try_again", 3),
            ({"kind": "other"}, None, 3),
            ({"directory_id": None}, None, 3),
        ],
    )
    def test_a_result_that_makes_no_sense_is_an_error(
        self, azure: Any, changes: Any, problem: Any, subscriptions: Any
    ) -> None:
        connection_id = create()
        ask_test(connection_id, IDS)
        before = stored(azure, connection_id)
        with pytest.raises(InternalError):
            store_azure_test(
                repo=repo_of(azure),
                connection_id=connection_id,
                tested={**before, **changes},
                problem=problem,
                subscriptions=subscriptions,
            )
        assert stored(azure, connection_id) == before


class TestTheReading:
    def test_it_becomes_an_azure_assessment_in_the_azure_queue(self, azure: Any) -> None:
        connection_id = connected(azure)
        response = read(connection_id)
        assert response["statusCode"] == 202
        assessment_id = response_body(response)["assessment_id"]
        (message,) = messages(azure, azure.AZURE_READS_QUEUE_URL)
        assert (message["kind"], message["assessment_id"]) == ("read", assessment_id)
        (test,) = messages(azure, azure.AZURE_TESTS_QUEUE_URL)
        assert (test["kind"], test["connection_id"]) == ("test", connection_id)
        for url in (azure.reads_queue_url, azure.tests_queue_url):
            assert messages(azure, url) == []

        (row,) = response_body(assessment_list.handler(api_event(), FakeContext()))["assessments"]
        assert (row["kind"], row["connected"], row["status"], row["file_name"]) == (
            "azure_estate",
            True,
            "READING",
            "Azure dev",
        )
        item = repo_of(azure).get_item(f"ASSESSMENT#{assessment_id}")
        assert item is not None
        assert (item["source"], item["content_type"]) == ("azure", "application/json")

        # The Region that only an Azure estate has is accepted, and the move of an AWS account not.
        def start(body: Any) -> int:
            event = api_event(path={"assessment_id": assessment_id}, body=body)
            return assessment_start.handler(event, FakeContext())["statusCode"]

        assert start({"target_region": "ap-south-1"}) == 202
        assert start({}) == 202
        move = {"target_region": "ap-south-1", "account": "same", "both_sides_days": 30}
        assert start({"move": move}) == 400
        assert outcome(read(connection_id)) == (409, "reading_in_progress")

    def test_a_body_is_refused(self, azure: Any) -> None:
        response = call("POST", IDS, connection_id=connected(azure), action="/assessments")
        assert outcome(response) == (400, "validation_error")

    @pytest.mark.parametrize(("action", "limit"), [("TEST", 10), ("READ", 5)])
    def test_both_kinds_share_the_limits(
        self, azure: Any, monkeypatch: pytest.MonkeyPatch, action: str, limit: int
    ) -> None:
        body = {"account_id": "111122223333", "label": "Dev"}
        account = response_body(call("POST", body))["connection_id"]
        repo_of(azure).transition_status(
            f"CONNECTION#{account}", expected="UNTESTED", new="CONNECTED"
        )
        connection_id = connected(azure)
        for item in repo_of(azure).query("LIMIT#").items:
            repo_of(azure).delete_item(item["sk"])

        def ask(one: str) -> int:
            response = ask_test(one, {}) if action == "TEST" else read(one)
            for item in repo_of(azure).query("ASSESSMENT#").items:
                repo_of(azure).delete_item(item["sk"])  # that reading is over
            return response["statusCode"]

        codes = [ask(account if number % 2 else connection_id) for number in range(limit)]
        assert codes == [202] * limit
        assert ask(account) == ask(connection_id) == 429


class TestSwitchedOff:
    def test_nothing_starts_but_a_connection_can_be_seen_and_removed(
        self, azure: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = connected(azure)
        before = stored(azure, connection_id)
        switch_off(monkeypatch)
        refused = (400, "azure_not_available")
        assert outcome(call("POST", {"kind": "azure", "label": "x"})) == refused
        assert outcome(ask_test(connection_id, {})) == refused
        assert outcome(ask_test(connection_id, IDS)) == refused
        assert outcome(read(connection_id)) == refused
        assert stored(azure, connection_id) == before
        assert repo_of(azure).query("ASSESSMENT#").items == []
        assert listed(connection_id)["kind"] == "azure"
        assert call("DELETE", connection_id=connection_id)["statusCode"] == 200

    def test_aws_works_without_it(self, api_env: Any) -> None:
        body = {"account_id": "111122223333", "label": "Dev"}
        made = response_body(call("POST", body))
        assert ask_test(made["connection_id"], {})["statusCode"] == 202


class TestAwsIsUnchanged:
    def test_its_record_answer_and_queues(self, azure: Any) -> None:
        create()
        body = {"account_id": "111122223333", "label": "Dev"}
        made = response_body(call("POST", body))
        connection_id = made["connection_id"]
        assert list(made) == [
            "connection_id",
            "external_id",
            "label",
            "account_last4",
            "status",
            "created_at",
            "tested_at",
            "problem",
        ]
        item = stored(azure, connection_id)
        assert set(item) == {"sk", "status", "account_id", "external_id", "label", "created_at"}
        for wrong in (IDS, {"directory_id": "x", "application_id": "y"}, {"a": 1}):
            assert outcome(ask_test(connection_id, wrong)) == (400, "validation_error")
        assert stored(azure, connection_id) == item
        assert response_body(ask_test(connection_id, {})) == {**made, "status": "TESTING"}
        assert stored(azure, connection_id) == {**item, "status": "TESTING"}
        repo_of(azure).transition_status(
            f"CONNECTION#{connection_id}", expected="TESTING", new="CONNECTED"
        )
        assessment_id = response_body(read(connection_id))["assessment_id"]
        assessment = repo_of(azure).get_item(f"ASSESSMENT#{assessment_id}")
        assert assessment is not None and "source" not in assessment
        assert len(messages(azure, azure.tests_queue_url)) == 1
        assert len(messages(azure, azure.reads_queue_url)) == 1
        for name in QUEUES:
            assert messages(azure, getattr(azure, name)) == []

    def test_its_reader_refuses_an_azure_connection(
        self,
        azure: Any,
        world: World,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def never(_settings: Any) -> Any:
            return SimpleNamespace()  # any call of it fails

        monkeypatch.setattr(aws, "sts_client", never)
        connection_id = connected(azure)
        assessment_id = response_body(read(connection_id))["assessment_id"]
        ready = stored(azure, connection_id)
        assert world.deliver(*messages(azure, azure.AZURE_READS_QUEUE_URL)) == OK
        assessment = world.assessment(assessment_id)
        assert assessment is not None
        assert (assessment["status"], assessment["failed_reason"]) == ("FAILED", "account_not_read")
        assert stored(azure, connection_id) == ready

        ask_test(connection_id, {})
        waiting = stored(azure, connection_id)
        assert world.deliver(messages(azure, azure.AZURE_TESTS_QUEUE_URL)[0]) == OK
        assert stored(azure, connection_id) == waiting
        assert world.sts.calls == [] and world.collected == [] and world.files() == []
        text = world.logs.text  # type: ignore[attr-defined]
        assert text.count("connection_of_another_kind") == 2
        for crash in ("message_crashed", "account_reading_crashed"):
            assert crash not in text


def test_the_ids_and_the_code_are_in_no_log_and_no_error(
    azure: Any,
    logs: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection_id = create(label="Secret project")
    code = stored(azure, connection_id)["external_id"]
    answers = [
        ask_test(connection_id, {**IDS, "directory_id": f"{DIRECTORY}/x"}),
        ask_test(connection_id, {**IDS, "extra": DIRECTORY}),
        ask_test(connection_id, IDS),
    ]
    finish(azure, connection_id)
    answers += [ask_test(connection_id, NEW_IDS), read(connection_id), call("GET")]

    def broken(*_: Any) -> None:
        raise RuntimeError(DIRECTORY)

    monkeypatch.setattr(service.AccountQueues, "send_test", broken)
    answers.append(ask_test(connection_id, {}))
    call("DELETE", connection_id=connection_id)
    assert [one["statusCode"] for one in answers] == [400, 400, 202, 409, 202, 200, 503]
    assert "connection_test_queued" in logs.text and "queue_send_failed" in logs.text
    for private in (DIRECTORY, APPLICATION, OTHER, code, "aaaa", "bbbb", "Secret project"):
        assert private not in logs.text
    for full in (DIRECTORY, APPLICATION, OTHER):
        assert all(full not in one["body"] for one in answers)


def test_the_number_of_subscriptions_is_a_number(azure: Any) -> None:
    connection_id = connected(azure)
    assert stored(azure, connection_id)["subscriptions"] == Decimal(3)
    assert type(listed(connection_id)["subscriptions"]) is int
