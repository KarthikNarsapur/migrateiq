"""Signing in to a customer's Entra directory, and the process that reads its subscriptions.

What only a real Azure can show is in docs/azure-connect-design.md, section 7."""

from __future__ import annotations

import http.client
import json
import re
import time
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from azure_sign_in_helpers import (
    LOGIN,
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
from migrateiq.core.azure_inventory import AzureInventory, parse_azure_inventory
from migrateiq.services import azure_access
from migrateiq.services.account_access import AccessError, AccessProblem
from migrateiq.services.azure_access import (
    EXIT_CODES,
    Token,
    collect,
    count_subscriptions,
    get_note,
    sign_in,
)
from migrateiq.services.azure_starter import load
from migrateiq.services.connections import AZURE_PROBLEMS

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = "0a1b2c3d-1111-4222-8333-44445555aaaa"
APPLICATION = "9f8e7d6c-6666-4777-8888-99990000bbbb"
CODE = "c0dec0de-1234-4567-89ab-cdefcdefcdef"
OTHER = "12345678-aaaa-4bbb-8ccc-ddddeeeeffff"
TOKEN = Token(token_of(DIRECTORY))
SUBSCRIPTION = "5b000000-0000-4000-8000-00000000beef"
VISIBLE = {TOKEN.value: [[SUBSCRIPTION, "Production", "Enabled"], [OTHER, "Old", "Disabled"]]}


@pytest.fixture
def entra(monkeypatch: pytest.MonkeyPatch) -> Entra:
    made = Entra()
    monkeypatch.setattr(http.client, "HTTPSConnection", made.connection)
    made.trust(DIRECTORY, APPLICATION, CODE)
    return made


def enter(directory: str = DIRECTORY, application: str = APPLICATION, code: str = CODE) -> Token:
    note = get_note(Notes(), audience_prefix=PREFIX, external_id=code)
    return sign_in(note, directory_id=directory, application_id=application)


def problem_of(call: Any, *args: Any, **kwargs: Any) -> AccessError:
    with pytest.raises(AccessError) as caught:
        call(*args, **kwargs)
    shown = repr(caught.value) + str(caught.value)
    for private in (SECRET, DIRECTORY, APPLICATION, CODE):
        assert private not in shown
    assert caught.value.__cause__ is None
    return caught.value


class TestTheNote:
    def test_it_is_for_one_connection_and_five_minutes(self) -> None:
        sts = Notes()
        get_note(sts, audience_prefix=PREFIX, external_id=CODE)
        assert sts.calls == [
            {
                "Audience": [f"{PREFIX}{CODE}"],
                "SigningAlgorithm": "RS256",
                "DurationSeconds": 300,
            }
        ]

    @pytest.mark.parametrize(
        "code", [None, "", "*", CODE.upper(), f"{CODE} ", f"{CODE}\n", f"x{CODE}", 7, [CODE]]
    )
    def test_without_the_code_of_a_connection_there_is_no_note(self, code: Any) -> None:
        sts = Notes()
        found = problem_of(get_note, sts, audience_prefix=PREFIX, external_id=code)
        assert found.problem == AccessProblem.AZURE_REFUSED
        assert sts.calls == []

    def test_aws_has_this_call(self) -> None:
        sts = boto3.client("sts", region_name="ap-south-1")
        if not hasattr(sts, "get_web_identity_token"):
            pytest.skip("this botocore is older than the one in requirements-dev.txt")
        with Stubber(sts) as stub:
            stub.add_response("get_web_identity_token", {"WebIdentityToken": "a.b.c"})
            assert get_note(sts, audience_prefix=PREFIX, external_id=CODE) == "a.b.c"

    def test_the_page_tells_the_customer_to_trust_the_same_audience(self) -> None:
        page = (ROOT / "frontend/src/connect/azure.ts").read_text("utf-8")
        assert "const audience = `migrateiq-${environment}-azure-${externalId}`;" in page


class TestSignIn:
    def test_the_right_connection_gets_in(self, entra: Entra) -> None:
        assert enter() == TOKEN
        (asked,) = entra.asked
        assert (asked.host, asked.method) == (LOGIN, "POST")
        assert set(asked.form) == {
            "client_id",
            "grant_type",
            "scope",
            "client_assertion_type",
            "client_assertion",
        }

    def test_the_note_of_another_connection_does_not(self, entra: Entra) -> None:
        """Customer A enters the IDs of customer B: A's note holds A's code, and B trusts B's.

        Entra says the same when our own audience or role is wrong, so nobody is blamed."""
        found = problem_of(enter, code=OTHER)
        assert (found.problem, found.detail) == (AccessProblem.TRY_AGAIN, "401:invalid_client")

    @pytest.mark.parametrize("ids", [{"directory": OTHER}, {"application": OTHER}])
    def test_wrong_ids_do_not(self, entra: Entra, ids: dict[str, str]) -> None:
        assert problem_of(enter, **ids).problem == AccessProblem.AZURE_REFUSED

    @pytest.mark.parametrize("field", ["directory", "application"])
    @pytest.mark.parametrize(
        "value",
        [
            "common",
            "organizations",
            "",
            f"{DIRECTORY}/x",
            f"../{DIRECTORY[3:]}",
            f"{DIRECTORY}\n",
            f"{DIRECTORY}@other.example",
            DIRECTORY.replace("1", "\u0661"),  # a digit, but not an ASCII one
            None,
            7,
        ],
    )
    def test_ids_of_another_form_reach_no_network(
        self, entra: Entra, field: str, value: Any
    ) -> None:
        assert problem_of(enter, **{field: value}).problem == AccessProblem.AZURE_REFUSED
        assert entra.asked == []

    @pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
    @pytest.mark.parametrize("target", ["https://other.example/", f"https://{LOGIN}/x/"])
    def test_a_redirect_is_not_followed(self, entra: Entra, status: int, target: str) -> None:
        entra.raw = reply(status, good(DIRECTORY), f"Location: {target}")
        assert problem_of(enter).problem == AccessProblem.TRY_AGAIN
        assert len(entra.asked) == 1

    def test_only_an_unknown_application_is_clearly_the_customers_side(self, entra: Entra) -> None:
        error = {"error": "unauthorized_client", "error_description": f"{DIRECTORY} {SECRET}"}
        entra.raw = reply(400, error)
        assert problem_of(enter).problem == AccessProblem.AZURE_REFUSED
        assert set(azure_access.REFUSING) == {"unauthorized_client"}

    @pytest.mark.parametrize(
        ("error", "detail"),
        [
            ("invalid_client", "400:invalid_client"),
            ("invalid_grant", "400:invalid_grant"),
            ("invalid_request", "400:invalid_request"),
            ("access_denied", "400:access_denied"),
            (f"{DIRECTORY} {SECRET}", "400:other"),
            ([SECRET], "400:other"),
            (None, "400:other"),
        ],
    )
    def test_what_can_be_our_own_mistake_blames_nobody(
        self, entra: Entra, error: Any, detail: str
    ) -> None:
        entra.raw = reply(400, {"error": error, "error_description": f"{DIRECTORY} {SECRET}"})
        found = problem_of(enter)
        assert (found.problem, found.detail) == (AccessProblem.TRY_AGAIN, detail)

    @pytest.mark.parametrize(
        "raw",
        [
            reply(400, {"error": "temporarily_unavailable"}),
            reply(400, {"error": ["unauthorized_client"]}),
            reply(400, b"<html>"),
            reply(429, {"error": "unauthorized_client"}),
            reply(500, {"error": "unauthorized_client"}),
            reply(503, b""),
            reply(200, {"error": "unauthorized_client"}),
            reply(200, b""),
            reply(200, b"[" * 50_000),
            reply(200, [good(DIRECTORY)]),
            reply(200, json.dumps(good(DIRECTORY)).encode() + b" " * (64 * 1024)),
            reply(201, good(DIRECTORY)),
            reply(200, good(DIRECTORY, access_token=None)),
            reply(200, good(DIRECTORY, access_token="")),
            reply(200, good(DIRECTORY, access_token="a\r\nHost: other.example")),
            reply(200, good(DIRECTORY, access_token="a" * (16 * 1024 + 1))),
            reply(200, good(DIRECTORY, access_token=["a"])),
            reply(200, good(DIRECTORY, token_type="pop")),
            b"HTTP/1.1 200 x\r\nContent-Length: 999\r\n\r\n{",
            b"nonsense",
            b"",
            TimeoutError(SECRET),
            ConnectionResetError(SECRET),
        ],
        ids=lambda raw: repr(raw)[:60],
    )
    def test_an_unclear_answer_is_never_a_yes(self, entra: Entra, raw: Any) -> None:
        entra.raw = raw
        assert problem_of(enter).problem == AccessProblem.TRY_AGAIN
        assert len(entra.asked) == 1

    @pytest.mark.parametrize("seconds", [899, 0, -1, True, "3599", 3599.5, None])
    def test_a_token_that_can_expire_during_a_reading_is_not_used(
        self, entra: Entra, seconds: Any
    ) -> None:
        entra.raw = reply(200, good(DIRECTORY, expires_in=seconds))
        assert problem_of(enter).problem == AccessProblem.TRY_AGAIN
        entra.raw = reply(200, good(DIRECTORY, expires_in=900))
        assert enter() == TOKEN

    @pytest.mark.parametrize("slow", ["headers", "body"])
    def test_an_answer_that_takes_too_long_is_given_up(
        self, entra: Entra, monkeypatch: pytest.MonkeyPatch, slow: str
    ) -> None:
        """Also if a little data comes all the time, which the time limit of a socket allows."""
        monkeypatch.setattr(azure_access, "SIGN_IN_SECONDS", 0.3)
        entra.slow = slow
        started = time.monotonic()
        try:
            found = problem_of(enter)
            assert time.monotonic() - started < 3
        finally:
            entra.go_on.set()
        assert (found.problem, found.detail) == (AccessProblem.TRY_AGAIN, "no_answer")
        assert len(entra.asked) == 1

    def test_a_proxy_in_the_settings_is_not_used(
        self, entra: Entra, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in ("https_proxy", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, "http://other.example:8080")
        enter()
        assert [one.host for one in entra.asked] == [LOGIN]

    def test_the_token_is_not_in_the_text_of_the_object(self) -> None:
        assert SECRET not in repr(TOKEN) + str(TOKEN)


def test_only_two_addresses_are_in_the_code() -> None:
    found = set()
    for path in [*(ROOT / "backend/src/migrateiq/services").glob("azure_*.py"), SCRIPT]:
        text = path.read_text("utf-8")
        found |= set(re.findall(r"https?://([^/\"' ]+)", text))
        assert not re.search(r"^\s*(import|from) (requests|urllib3|socket)\b", text, re.M)
    assert found == {LOGIN, "management.azure.com"}


def test_the_codes_of_the_script_are_those_that_we_expect() -> None:
    script = load(str(SCRIPT))
    assert {
        script.NothingToRead.code: AccessProblem.NO_SUBSCRIPTIONS,
        script.TooLarge.code: AccessProblem.TOO_LARGE,
        script.CostsUsedUp.code: AccessProblem.TRY_AGAIN,
    } == EXIT_CODES
    assert set(EXIT_CODES) == {3, 4, 5}
    assert script.Stop.code == 1
    assert script.OUTPUT == azure_access.OUTPUT


def test_each_problem_of_a_test_is_one_that_can_be_shown() -> None:
    assert set(AZURE_PROBLEMS) <= {str(one) for one in AccessProblem}


def stand_in(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "stand_in.py"
    path.write_text("import json, os, sys, time\n" + text, encoding="utf-8")
    return path


class TestTheProcess:
    def test_the_real_script_reads_what_the_token_can_see(self, tmp_path: Path) -> None:
        starter = start_with_azure(tmp_path, VISIBLE)
        assert count_subscriptions(TOKEN, seconds=60, script=SCRIPT, starter=starter) == 1
        content = collect(TOKEN, label="Shop", seconds=60, script=SCRIPT, starter=starter)
        found = parse_azure_inventory(content)
        assert isinstance(found, AzureInventory)
        assert found.label == "Shop"
        assert [one.name for one in found.subscriptions] == ["Production"]
        assert [one.name for one in found.disks] == ["disk-beef"]
        for private in (SECRET, DIRECTORY, SUBSCRIPTION):
            assert private.encode() not in content
        asked = asked_azure(tmp_path)
        assert {host for host, _, _ in asked} == {"management.azure.com"}
        script = load(str(SCRIPT))
        for _, method, path in asked:
            assert any(
                method == call[0] and script.path_pattern(call[1]).fullmatch(path)
                for call in script.ALLOWED_CALLS
            )

    @pytest.mark.parametrize("label", [f"x {OTHER}", OTHER, "-x; rm", "--subscription=x"])
    def test_every_label_that_a_connection_can_have_works(self, tmp_path: Path, label: str) -> None:
        """The script refuses a label with a GUID, which our API allows."""
        starter = start_with_azure(tmp_path, VISIBLE)
        content = collect(TOKEN, label=label, seconds=60, script=SCRIPT, starter=starter)
        assert json.loads(content)["label"] == label.replace(OTHER, "ID")

    @pytest.mark.parametrize("seen", [[], [[SUBSCRIPTION, "Old", "Disabled"]]])
    def test_without_a_subscription(self, tmp_path: Path, seen: Any) -> None:
        options: Any = {
            "seconds": 60,
            "script": SCRIPT,
            "starter": start_with_azure(tmp_path, {TOKEN.value: seen}),
        }
        for found in (
            problem_of(count_subscriptions, TOKEN, **options),
            problem_of(collect, TOKEN, label="x", **options),
        ):
            assert found.problem == AccessProblem.NO_SUBSCRIPTIONS

    @pytest.mark.parametrize("number", [100, 101])
    def test_more_subscriptions_than_a_reading_takes_fail_the_test_already(
        self, tmp_path: Path, number: int
    ) -> None:
        assert load(str(SCRIPT)).MAX_SUBSCRIPTIONS == 100
        seen = [[f"5b000000-0000-4000-8000-{n:012x}", f"S{n}", "Enabled"] for n in range(number)]
        starter = start_with_azure(tmp_path, {TOKEN.value: seen})
        options: Any = {"seconds": 60, "script": SCRIPT, "starter": starter}
        if number == 100:
            assert count_subscriptions(TOKEN, **options) == 100
        else:
            found = problem_of(count_subscriptions, TOKEN, **options)
            assert found.problem == AccessProblem.TOO_LARGE

    def test_python_runs_isolated(self, tmp_path: Path) -> None:
        text = (
            "flags = [sys.flags.isolated, sys.flags.ignore_environment, sys.flags.no_user_site]\n"
            f"open({azure_access.OUTPUT!r}, 'w').write(json.dumps(flags))\n"
        )
        content = collect(TOKEN, label="x", seconds=30, starter=stand_in(tmp_path, text))
        assert json.loads(content) == [1, 1, 1]

    def test_a_token_that_azure_refuses_is_not_replaced(self, tmp_path: Path) -> None:
        starter = start_with_azure(tmp_path, {})
        found = problem_of(count_subscriptions, TOKEN, seconds=60, script=SCRIPT, starter=starter)
        assert found.problem == AccessProblem.TRY_AGAIN
        assert len(asked_azure(tmp_path)) == 1  # no second try with the same token

    def test_a_token_that_ends_during_the_reading_gives_no_file(self, tmp_path: Path) -> None:
        starter = start_with_azure(tmp_path, VISIBLE, late_refusal=True)
        found = problem_of(collect, TOKEN, label="x", seconds=60, script=SCRIPT, starter=starter)
        assert found.problem == AccessProblem.NOT_READ

    @pytest.mark.parametrize(
        "answer",
        [
            {"value": None},
            {"value": [], "nextLink": "https://other.example/subscriptions?api-version=1"},
            {"value": [], "nextLink": "https://management.azure.com/other?api-version=1"},
            {"value": [], "nextLink": "https://management.azure.com/subscriptions?x=1"},
        ],
        ids=["no-list", "other-host", "other-path", "endless"],
    )
    def test_a_hostile_list_of_subscriptions(self, tmp_path: Path, answer: Any) -> None:
        starter = start_with_azure(tmp_path, {TOKEN.value: answer})
        found = problem_of(collect, TOKEN, label="x", seconds=60, script=SCRIPT, starter=starter)
        assert found.problem == AccessProblem.NOT_READ
        asked = asked_azure(tmp_path)
        assert {(host, path) for host, _, path in asked} == {
            ("management.azure.com", "/subscriptions")
        }
        assert len(asked) <= 2

    def test_the_token_is_only_in_the_pipe_and_nothing_of_ours_is_passed_on(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AWS_SESSION_TOKEN", "our-own-key")
        monkeypatch.setenv("TABLE_NAME", "our-table")
        monkeypatch.setenv("PYTHONPATH", "/ours")
        monkeypatch.setenv("SSL_CERT_FILE", "/certificates")
        text = (
            "found = [dict(os.environ), sys.argv, sys.stdin.read(), os.listdir('.'), os.getcwd()]\n"
            f"open({azure_access.OUTPUT!r}, 'w').write(json.dumps(found))\n"
        )
        content = collect(TOKEN, label="x", seconds=30, starter=stand_in(tmp_path, text))
        environment, arguments, given, files, folder = json.loads(content)
        assert given == TOKEN.value
        assert files == [] and not Path(folder).exists()
        assert environment.pop("HOME") == folder
        assert environment.pop("SSL_CERT_FILE") == "/certificates"
        # LC_CTYPE is set by Python itself.
        assert set(environment) <= {"LD_LIBRARY_PATH", "SSL_CERT_DIR", "LC_CTYPE"}
        assert SECRET not in json.dumps(arguments)

    def test_its_output_reaches_no_log(
        self, tmp_path: Path, capfd: pytest.CaptureFixture[str]
    ) -> None:
        text = (
            "print(sys.stdin.read())\nprint('x', file=sys.stderr)\n"
            f"open({azure_access.OUTPUT!r}, 'w').write('{{}}')\n"
        )
        assert collect(TOKEN, label="x", seconds=30, starter=stand_in(tmp_path, text)) == b"{}"
        assert capfd.readouterr() == ("", "")

    @pytest.mark.parametrize(
        ("code", "problem"),
        [
            (1, "account_not_read"),
            (2, "account_not_read"),
            (3, "no_subscriptions"),
            (4, "account_too_large"),
            (5, "try_again"),
        ],
    )
    def test_how_it_ends(self, tmp_path: Path, code: int, problem: str) -> None:
        starter = stand_in(tmp_path, f"sys.exit({code})")
        found = problem_of(collect, TOKEN, label="x", seconds=30, starter=starter)
        assert (found.problem, found.exit_code) == (problem, code)

    def test_the_time_limit(self, tmp_path: Path) -> None:
        starter = stand_in(tmp_path, "time.sleep(30)")
        started = time.monotonic()
        reading = problem_of(collect, TOKEN, label="x", seconds=0.5, starter=starter)
        counting = problem_of(count_subscriptions, TOKEN, seconds=0.5, starter=starter)
        assert time.monotonic() - started < 10
        assert reading.problem == AccessProblem.TOO_LARGE
        assert counting.problem == AccessProblem.TRY_AGAIN

    def test_a_file_that_is_too_large(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(azure_access, "MAX_BYTES", 10)
        starter = stand_in(tmp_path, f"open({azure_access.OUTPUT!r}, 'w').write('x' * 11)")
        found = problem_of(collect, TOKEN, label="x", seconds=30, starter=starter)
        assert found.problem == AccessProblem.NOT_READ
