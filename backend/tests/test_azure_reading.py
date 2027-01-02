"""Testing and reading a connected Azure directory, from the API call to the queued assessment.

AWS's notes, Entra and Azure are stand-ins (azure_sign_in_helpers.py). Everything between them is
the real code: the API, the queues, the sign-in, and the public script in a process of its own."""

from __future__ import annotations

import functools
import http.client
import uuid
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    UPLOAD_BUCKET,
    FakeContext,
    api_event,
    process_body,
    put_object,
    queued_messages,
    response_body,
    sqs_record,
    worker_event,
)
from azure_sign_in_helpers import (
    PREFIX,
    SCRIPT,
    SECRET,
    Entra,
    Notes,
    asked_azure,
    good,
    reply,
    start_with_azure,
    token_of,
)
from migrateiq.common import aws
from migrateiq.common.errors import InternalError
from migrateiq.common.settings import load_settings
from migrateiq.common.tenancy import VIOLATION_EVENT
from migrateiq.core.azure_inventory import AzureInventory, parse_azure_inventory
from migrateiq.handlers import account_reader, assessment_get, assessment_start, connections
from migrateiq.services import azure_access, azure_reading
from migrateiq.services.azure_reading import NOTE_FAILED_EVENT, SIGN_IN_FAILED_EVENT
from test_azure_connections import (  # noqa: F401 - azure is a fixture
    APPLICATION,
    DIRECTORY,
    IDS,
    NEW_IDS,
    OTHER,
    ask_test,
    azure,
    create,
    listed,
    read,
    repo_of,
    stored,
)
from test_connections import call

OK = {"batchItemFailures": []}
MINE = "5b000000-0000-4000-8000-00000000aaaa"
THEIRS = "5b000000-0000-4000-8000-00000000bbbb"
ESTATES = {
    token_of(DIRECTORY): [[MINE, "Mine", "Enabled"]],
    token_of(OTHER): [[THEIRS, "Theirs", "Enabled"], [MINE, "Shared", "Enabled"]],
}


class World:
    def __init__(self, env: Any, folder: Path, monkeypatch: pytest.MonkeyPatch, logs: Any) -> None:
        self.env, self.folder, self.patch, self.logs = env, folder, monkeypatch, logs
        self.notes, self.entra = Notes(), Entra()
        self.azure_has(ESTATES)

    def azure_has(self, estates: dict[str, Any], **options: Any) -> None:
        starter = start_with_azure(self.folder, estates, **options)
        for name in ("collect", "count_subscriptions"):
            real = functools.partial(getattr(azure_access, name), script=SCRIPT, starter=starter)
            self.patch.setattr(azure_reading, name, real)

    def set_up(
        self, tenant: str = "tenant-a", ids: dict[str, str] = IDS, label: str = "Azure dev"
    ) -> str:
        """A connection, and the customer's application that trusts it. Not tested yet."""
        connection_id = create(tenant, label)
        code = stored(self.env, connection_id, tenant)["external_id"]
        self.entra.trust(ids["directory_id"], ids["application_id"], code)
        return connection_id

    def connect(self, tenant: str = "tenant-a", ids: dict[str, str] = IDS, **more: Any) -> str:
        connection_id = self.set_up(tenant, ids, **more)
        assert ask_test(connection_id, ids, tenant)["statusCode"] == 202
        assert self.run_tests() == OK
        assert stored(self.env, connection_id, tenant)["status"] == "CONNECTED"
        return connection_id

    def start_reading(self, connection_id: str, tenant: str = "tenant-a") -> str:
        response = read(connection_id, tenant)
        assert response["statusCode"] == 202, response["body"]
        return response_body(response)["assessment_id"]

    def take(self, url: str) -> list[str]:
        """Take the messages off a queue."""
        found = self.env.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10)
        for one in found.get("Messages", []):
            self.env.sqs.delete_message(QueueUrl=url, ReceiptHandle=one["ReceiptHandle"])
        return [one["Body"] for one in found.get("Messages", [])]

    def deliver(self, *bodies: Any) -> dict[str, Any]:
        event = worker_event(*[sqs_record(one) for one in bodies])
        return account_reader.azure_handler(event, FakeContext(840_000))

    def run_tests(self) -> dict[str, Any]:
        return self.deliver(*self.take(self.env.AZURE_TESTS_QUEUE_URL))

    def run_reads(self) -> dict[str, Any]:
        return self.deliver(*self.take(self.env.AZURE_READS_QUEUE_URL))

    def assessment(self, assessment_id: str, tenant: str = "tenant-a") -> dict[str, Any]:
        item = repo_of(self.env, tenant).get_item(f"ASSESSMENT#{assessment_id}")
        assert item is not None
        return item

    def change(self, sk: str, name: str, value: Any) -> None:
        """Behind the API, in the partition of tenant-a."""
        self.env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": sk},
            UpdateExpression="SET #n = :v",
            ExpressionAttributeNames={"#n": name},
            ExpressionAttributeValues={":v": value},
        )

    def files(self) -> dict[str, bytes]:
        found = self.env.s3.list_objects_v2(Bucket=UPLOAD_BUCKET).get("Contents", [])
        return {
            one["Key"]: self.env.s3.get_object(Bucket=UPLOAD_BUCKET, Key=one["Key"])["Body"].read()
            for one in found
        }

    def nobody_signed_in(self) -> bool:
        return not (self.notes.calls or self.entra.asked or asked_azure(self.folder))


@pytest.fixture
def world(
    azure: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    log_capture: Any,
) -> World:
    made = World(azure, tmp_path, monkeypatch, log_capture)
    monkeypatch.setenv("AZURE_AUDIENCE_PREFIX", PREFIX)
    monkeypatch.setattr(aws, "sts_client", lambda _settings: made.notes)
    monkeypatch.setattr(http.client, "HTTPSConnection", made.entra.connection)
    for module in (account_reader, connections):
        monkeypatch.setattr(module, "logger", log_capture.logger)
    return made


def names(content: bytes) -> list[str]:
    found = parse_azure_inventory(content)
    assert isinstance(found, AzureInventory)
    return [one.name for one in found.subscriptions]


def start(assessment_id: str) -> dict[str, Any]:
    event = api_event(path={"assessment_id": assessment_id}, body={"target_region": "ap-south-1"})
    return response_body(assessment_start.handler(event, FakeContext()))


def got(assessment_id: str) -> dict[str, Any]:
    event = api_event(path={"assessment_id": assessment_id})
    return response_body(assessment_get.handler(event, FakeContext()))


class TestIsolation:
    def test_the_ids_of_another_customer_do_not_open_their_azure(self, world: World) -> None:
        world.connect("tenant-b")
        mine = create("tenant-a")  # the same IDs, which are no secret, but another code
        code = stored(world.env, mine)["external_id"]
        ask_test(mine, IDS)
        assert world.run_tests() == OK
        row = listed(mine)
        assert (row["status"], row["problem"]) == ("UNTESTED", "try_again")
        assert row["subscriptions"] is None
        assert world.notes.audiences[-1] == f"{PREFIX}{code}"
        assert len(asked_azure(world.folder)) == 1  # only the test of tenant-b
        assert read(mine)["statusCode"] == 409

    def test_the_ids_of_another_connection_of_the_same_customer_do_not_work_either(
        self, world: World
    ) -> None:
        world.connect()
        second = create()
        ask_test(second, IDS)
        assert world.run_tests() == OK
        assert listed(second)["status"] == "UNTESTED"
        assert len(asked_azure(world.folder)) == 1  # only the test of the first

    def test_a_reading_with_another_connections_ids_gets_nothing(self, world: World) -> None:
        """Even if the stored IDs were changed behind the API."""
        mine = world.connect()
        world.connect("tenant-b", NEW_IDS)
        assessment_id = world.start_reading(mine)
        world.change(f"CONNECTION#{mine}", "directory_id", OTHER)
        assert world.run_reads() == OK
        assert world.assessment(assessment_id)["failed_reason"] == "try_again"
        assert world.files() == {}

    def test_a_forged_message_reaches_nothing_of_another_tenant(self, world: World) -> None:
        theirs = world.set_up("tenant-b")
        ask_test(theirs, IDS, "tenant-b")
        before = stored(world.env, theirs, "tenant-b")
        test = {"v": 1, "kind": "test", "tenant_id": "tenant-a", "connection_id": theirs}
        reading = process_body("tenant-a", str(uuid.uuid4()), "read")
        assert world.deliver(test, reading) == OK
        assert world.nobody_signed_in()
        assert stored(world.env, theirs, "tenant-b") == before

    def test_an_assessment_that_names_another_tenants_connection_is_not_read(
        self, world: World
    ) -> None:
        mine, theirs = world.connect(), world.connect("tenant-b", NEW_IDS)
        assessment_id = world.start_reading(mine)
        world.change(f"ASSESSMENT#{assessment_id}", "connection_id", theirs)
        before = len(world.notes.calls)
        assert world.run_reads() == OK
        assert world.assessment(assessment_id)["failed_reason"] == "connection_gone"
        assert len(world.notes.calls) == before

    def test_a_file_key_outside_the_tenants_own_folder_is_not_written(self, world: World) -> None:
        assessment_id = world.start_reading(world.connect())
        key = f"incoming/tenant-b/{assessment_id}/{uuid.uuid4()}"
        world.change(f"ASSESSMENT#{assessment_id}", "upload_key", key)
        before = len(world.notes.calls)
        assert world.run_reads() == OK
        assert world.files() == {} and len(world.notes.calls) == before
        assert VIOLATION_EVENT in world.logs.text

    def test_two_customers_one_after_the_other_share_nothing(self, world: World) -> None:
        first, second = world.connect(), world.connect("tenant-b", NEW_IDS)
        assert listed(first)["subscriptions"] == 1
        assert stored(world.env, second, "tenant-b")["subscriptions"] == 2
        mine = world.start_reading(first)
        theirs = world.start_reading(second, "tenant-b")
        assert world.run_reads() == OK
        files = world.files()
        assert len(files) == 2
        assert names(files[world.assessment(mine)["upload_key"]]) == ["Mine"]
        key = world.assessment(theirs, "tenant-b")["upload_key"]
        assert key.startswith("incoming/tenant-b/")
        assert names(files[key]) == ["Shared", "Theirs"]
        codes = [
            stored(world.env, first)["external_id"],
            stored(world.env, second, "tenant-b")["external_id"],
        ]
        assert set(world.notes.audiences) == {f"{PREFIX}{code}" for code in codes}


class TestTheKind:
    def test_an_aws_connection_is_refused(self, world: World) -> None:
        made = response_body(call("POST", {"account_id": "111122223333", "label": "Dev"}))
        connection_id = made["connection_id"]
        ask_test(connection_id, {})
        before = stored(world.env, connection_id)
        assert world.deliver(*world.take(world.env.tests_queue_url)) == OK
        assert stored(world.env, connection_id) == before

        world.change(f"CONNECTION#{connection_id}", "status", "CONNECTED")
        assessment_id = world.start_reading(connection_id)
        assert world.deliver(*world.take(world.env.reads_queue_url)) == OK
        assert world.assessment(assessment_id)["failed_reason"] == "account_not_read"
        assert stored(world.env, connection_id)["status"] == "CONNECTED"
        assert world.nobody_signed_in()
        assert world.logs.text.count("connection_of_another_kind") == 2

    def test_without_its_setting_nothing_runs(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = world.set_up()
        ask_test(connection_id, IDS)
        monkeypatch.delenv("AZURE_AUDIENCE_PREFIX")
        with pytest.raises(InternalError) as caught:
            world.run_tests()
        assert caught.value.reason == "invalid_setting:AZURE_AUDIENCE_PREFIX"
        assert world.nobody_signed_in()
        assert stored(world.env, connection_id)["status"] == "TESTING"

    @pytest.mark.parametrize(
        "value", ["", "migrateiq-azure-", "migrateiq-dev-", "x-dev-azure-", "migrateiq-*-azure-"]
    )
    def test_a_wrong_setting_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("AZURE_AUDIENCE_PREFIX", value)
        with pytest.raises(InternalError) as caught:
            load_settings()
        assert caught.value.reason == "invalid_setting:AZURE_AUDIENCE_PREFIX"


class TestTheTest:
    def test_a_good_one(self, world: World) -> None:
        row = listed(world.connect())
        assert (row["status"], row["problem"], row["subscriptions"]) == ("CONNECTED", None, 1)
        assert row["tested_at"] is not None
        assert world.files() == {}

    def test_no_role_on_any_subscription(self, world: World) -> None:
        world.azure_has({token_of(DIRECTORY): []})
        connection_id = world.set_up()
        ask_test(connection_id, IDS)
        assert world.run_tests() == OK
        row = listed(connection_id)
        assert (row["status"], row["problem"]) == ("REFUSED", "no_subscriptions")
        assert "connection_refused" not in world.logs.text  # nobody was refused

    def test_too_many_subscriptions(self, world: World) -> None:
        many = [[f"5b000000-0000-4000-8000-{n:012x}", f"S{n}", "Enabled"] for n in range(101)]
        world.azure_has({token_of(DIRECTORY): many})
        connection_id = world.set_up()
        ask_test(connection_id, IDS)
        assert world.run_tests() == OK
        row = listed(connection_id)
        assert (row["status"], row["problem"]) == ("REFUSED", "account_too_large")
        assert read(connection_id)["statusCode"] == 409  # so no reading is used up

    @pytest.mark.parametrize(
        "raw",
        [reply(503, b""), reply(200, good(DIRECTORY, expires_in=60)), TimeoutError()],
        ids=["busy", "token-ends-soon", "no-answer"],
    )
    def test_an_unclear_answer_says_try_again(self, world: World, raw: Any) -> None:
        connection_id = world.set_up()
        world.entra.raw = raw
        ask_test(connection_id, IDS)
        assert world.run_tests() == OK
        assert len(world.entra.asked) == 1
        row = listed(connection_id)
        assert (row["status"], row["problem"]) == ("UNTESTED", "try_again")

    @pytest.mark.parametrize(
        ("error", "event"),
        [
            (
                ClientError({"Error": {"Code": "AccessDenied", "Message": DIRECTORY}}, "x"),
                NOTE_FAILED_EVENT,
            ),
            (AttributeError(DIRECTORY), "azure_test_crashed"),  # a botocore without this call
        ],
        ids=["refused-by-aws", "old-library"],
    )
    def test_without_a_note_of_aws_the_customer_is_not_blamed(
        self, world: World, error: Exception, event: str
    ) -> None:
        connection_id = world.set_up()
        world.notes.error = error
        ask_test(connection_id, IDS)
        assert world.run_tests() == OK
        assert listed(connection_id)["problem"] == "try_again"
        assert world.entra.asked == []
        assert event in world.logs.text and "connection_refused" not in world.logs.text
        assert DIRECTORY not in world.logs.text

    def test_ids_that_are_replaced_meanwhile_get_no_result_of_the_old_ones(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = world.set_up()
        ask_test(connection_id, IDS)
        real = azure_reading.count_subscriptions

        def meanwhile(*args: Any, **kwargs: Any) -> int:
            assert ask_test(connection_id, NEW_IDS)["statusCode"] == 202
            return real(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(azure_reading, "count_subscriptions", meanwhile)
            assert world.run_tests() == OK
        item = stored(world.env, connection_id)
        assert (item["status"], item["directory_id"]) == ("TESTING", OTHER)
        assert "connected_at" not in item
        assert world.run_tests() == OK  # the message of the new IDs, which are not trusted
        assert listed(connection_id)["problem"] == "azure_refused"

    def test_a_disconnect_during_the_test_stores_nothing(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = world.set_up()
        ask_test(connection_id, IDS)
        real = azure_reading.count_subscriptions

        def meanwhile(*args: Any, **kwargs: Any) -> int:
            assert call("DELETE", connection_id=connection_id)["statusCode"] == 200
            return real(*args, **kwargs)

        monkeypatch.setattr(azure_reading, "count_subscriptions", meanwhile)
        assert world.run_tests() == OK
        assert repo_of(world.env).query("CONNECTION#").items == []
        assert "connection_tested" not in world.logs.text

    def test_after_a_disconnect_nobody_signs_in(self, world: World) -> None:
        connection_id = world.set_up()
        ask_test(connection_id, IDS)
        call("DELETE", connection_id=connection_id)
        assert world.run_tests() == OK
        assert world.nobody_signed_in()


class TestTheReading:
    def test_from_the_click_to_the_queued_assessment(self, world: World) -> None:
        assessment_id = world.start_reading(world.connect())
        assert got(assessment_id) == {"status": "READING"}
        assert world.run_reads() == OK
        (put,) = world.env.calls.params("PutObject")
        assert put["ServerSideEncryption"] == "aws:kms"
        assert put["SSEKMSKeyId"] == world.env.settings.data_kms_key_arn
        item = world.assessment(assessment_id)
        assert (item["status"], item["source"]) == ("UPLOAD_PENDING", "azure")
        ((key, content),) = world.files().items()
        assert key == put["Key"] == item["upload_key"]
        assert names(content) == ["Mine"]
        for private in (SECRET, DIRECTORY, APPLICATION, MINE, OTHER):
            assert private not in key and private.encode() not in content
        assert start(assessment_id) == {"status": "PENDING"}  # not scanned yet
        put_object(world.env, key, content, content_type="application/json")
        assert start(assessment_id)["status"] == "QUEUED"
        assert process_body("tenant-a", assessment_id) in queued_messages(world.env)

    def test_a_message_that_comes_twice_causes_one_reading(self, world: World) -> None:
        world.start_reading(world.connect())
        (message,) = world.take(world.env.AZURE_READS_QUEUE_URL)
        before = len(world.notes.calls)
        assert world.deliver(message, message) == OK
        assert len(world.notes.calls) == before + 1 and len(world.files()) == 1

    def test_a_mistake_in_our_own_settings_ends_no_connection(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connection_id = world.connect()
        assessment_id = world.start_reading(connection_id)
        monkeypatch.setenv("AZURE_AUDIENCE_PREFIX", "migrateiq-wrong-azure-")
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "try_again"
        assert listed(connection_id)["status"] == "CONNECTED"
        assert world.files() == {}
        assert SIGN_IN_FAILED_EVENT in world.logs.text
        assert "401:invalid_client" in world.logs.text
        assert "connection_refused" not in world.logs.text
        for private in (DIRECTORY, APPLICATION, SECRET):
            assert private not in world.logs.text

    def test_an_application_that_was_deleted_ends_the_connection_too(self, world: World) -> None:
        connection_id = world.connect()
        assessment_id = world.start_reading(connection_id)
        world.entra.trusts.clear()
        assert world.run_reads() == OK
        answer = got(assessment_id)
        assert (answer["status"], answer["code"]) == ("FAILED", "azure_refused")
        row = listed(connection_id)
        assert (row["status"], row["problem"]) == ("REFUSED", "azure_refused")
        assert "connection_refused" in world.logs.text

    def test_a_role_that_was_removed_everywhere_too(self, world: World) -> None:
        connection_id = world.connect()
        assessment_id = world.start_reading(connection_id)
        world.azure_has({token_of(DIRECTORY): []})
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "no_subscriptions"
        row = listed(connection_id)
        assert (row["status"], row["problem"]) == ("REFUSED", "no_subscriptions")

    def test_a_token_that_ends_does_not_end_the_connection(self, world: World) -> None:
        connection_id = world.connect()
        assessment_id = world.start_reading(connection_id)
        world.azure_has(ESTATES, late_refusal=True)
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "account_not_read"
        assert listed(connection_id)["status"] == "CONNECTED"
        assert world.files() == {}

    def test_after_a_disconnect_nobody_signs_in(self, world: World) -> None:
        connection_id = world.connect()
        assessment_id = world.start_reading(connection_id)
        call("DELETE", connection_id=connection_id)
        before = len(world.notes.calls)
        assert world.run_reads() == OK
        assert got(assessment_id)["code"] == "connection_gone"
        assert len(world.notes.calls) == before


def test_no_id_no_code_no_note_and_no_token_reaches_a_log_a_record_or_a_message(
    world: World,
) -> None:
    connection_id = world.connect(label="Secret project")
    code = stored(world.env, connection_id)["external_id"]
    world.start_reading(connection_id)
    (message,) = world.take(world.env.AZURE_READS_QUEUE_URL)
    world.deliver(message)
    world.start_reading(connection_id)
    world.entra.trusts.clear()
    world.run_reads()
    text = world.logs.text
    assert "account_read" in text and "connection_refused" in text
    for private in (SECRET, DIRECTORY, APPLICATION, code, MINE, "Secret project"):
        assert private not in text
        assert private not in message
    records = str(world.env.table.scan()["Items"])
    assert SECRET not in records and MINE not in records
    assert all(SECRET not in key for key in world.files())
