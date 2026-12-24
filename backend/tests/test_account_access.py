"""Signing in to a customer's account, and the process that reads it."""

from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError

from migrateiq.core.aws_inventory import parse_aws_inventory
from migrateiq.services import account_access
from migrateiq.services.account_access import (
    READ_ACTIONS,
    ROLE_NAME,
    SESSION_POLICY,
    AccessError,
    AccessProblem,
    Credentials,
    collect,
    sign_in,
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "collector" / "migrateiq_collect.py"
ACCOUNT, OWN = "111122223333", "444455556666"
RIGHT = "the-right-external-id"
KEYS = Credentials("AKIDEXAMPLE", "secret-example", "token-example")


def aws_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"for {ACCOUNT}"}}, "AssumeRole")


class Sts:
    """The customer's role: which external IDs it accepts, and what it answers."""

    def __init__(self, accepts: Any = lambda given: given == RIGHT, account: str = ACCOUNT) -> None:
        self.accepts, self.account = accepts, account
        self.calls: list[dict[str, Any]] = []

    def assume_role(self, **params: Any) -> dict[str, Any]:
        self.calls.append(params)
        answer = self.accepts(params.get("ExternalId"))
        if isinstance(answer, Exception):
            raise answer
        if not answer:
            raise aws_error("AccessDenied")
        role = f"arn:aws:sts::{self.account}:assumed-role/{ROLE_NAME}/x"
        return {
            "AssumedRoleUser": {"Arn": role},
            "Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c"},
        }


def problem_of(sts: Sts, account: str = ACCOUNT) -> AccessProblem:
    with pytest.raises(AccessError) as caught:
        sign_in(sts, account_id=account, external_id=RIGHT, own_account=OWN)
    assert ACCOUNT not in str(caught.value)
    return caught.value.problem


class TestSignIn:
    def test_a_correct_role(self) -> None:
        sts = Sts()
        found = sign_in(sts, account_id=ACCOUNT, external_id=RIGHT, own_account=OWN)
        assert found == Credentials("a", "b", "c")
        without, wrong, right = sts.calls
        assert "ExternalId" not in without
        assert wrong["ExternalId"] not in (None, RIGHT)
        assert right["ExternalId"] == RIGHT
        for call in sts.calls:
            assert call["RoleArn"] == f"arn:aws:iam::{ACCOUNT}:role/MigrateIQReadOnly"
            assert call["DurationSeconds"] == 900
            assert call["Policy"] == SESSION_POLICY
            assert ACCOUNT not in call["RoleSessionName"]

    def test_the_wrong_id_is_another_one_each_time(self) -> None:
        sts = Sts()
        for _ in range(2):
            sign_in(sts, account_id=ACCOUNT, external_id=RIGHT, own_account=OWN)
        assert sts.calls[1]["ExternalId"] != sts.calls[4]["ExternalId"]

    def test_a_role_that_works_without_the_external_id(self) -> None:
        sts = Sts(lambda given: given in (None, RIGHT))
        assert problem_of(sts) == AccessProblem.EXTERNAL_ID_NOT_REQUIRED
        assert len(sts.calls) == 1  # it stops at once

    def test_a_role_that_takes_any_external_id(self) -> None:
        sts = Sts(lambda given: given is not None)
        assert problem_of(sts) == AccessProblem.EXTERNAL_ID_NOT_REQUIRED

    def test_a_role_that_is_not_there_or_does_not_trust_us(self) -> None:
        assert problem_of(Sts(lambda given: False)) == AccessProblem.ROLE_REFUSED

    @pytest.mark.parametrize("step", [0, 1, 2])
    @pytest.mark.parametrize(
        "error",
        [aws_error("Throttling"), aws_error("ServiceUnavailable"), aws_error("AccessDeniedX")]
        + [aws_error("RegionDisabledException"), ConnectTimeoutError(endpoint_url="x")],
        ids=lambda e: str(getattr(e, "response", {}).get("Error", {}).get("Code", "timeout")),
    )
    def test_an_unclear_answer_is_never_a_yes(self, step: int, error: Exception) -> None:
        answers = iter([False, False, True])
        sts = Sts(lambda given: error if len(sts.calls) - 1 == step else next(answers))
        assert problem_of(sts) == AccessProblem.TRY_AGAIN

    @pytest.mark.parametrize("account", [OWN, "", "11112222333", "*", f"{ACCOUNT}:x", "1" * 13])
    def test_our_own_account_and_wrong_ids_reach_no_aws_call(self, account: str) -> None:
        sts = Sts(lambda given: True)
        assert problem_of(sts, account) == AccessProblem.ROLE_REFUSED
        assert sts.calls == []

    @pytest.mark.parametrize("own", ["", "44445555666", "unknown"])
    def test_without_our_own_account_id_nothing_is_tried(self, own: str) -> None:
        sts = Sts(lambda given: True)
        with pytest.raises(AccessError) as caught:
            sign_in(sts, account_id=ACCOUNT, external_id=RIGHT, own_account=own)
        assert caught.value.problem == AccessProblem.ROLE_REFUSED
        assert sts.calls == []

    def test_an_answer_from_another_account_is_refused(self) -> None:
        assert problem_of(Sts(account="999988887777")) == AccessProblem.ROLE_REFUSED

    def test_credentials_are_not_in_the_text_of_the_object(self) -> None:
        for part in ("AKIDEXAMPLE", "secret-example", "token-example"):
            assert part not in repr(KEYS) + str(KEYS)


class TestTheListOfCalls:
    def test_it_is_the_collectors_list(self) -> None:
        spec = importlib.util.spec_from_file_location("collector_for_actions", SCRIPT)
        assert spec and spec.loader
        collector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collector)
        other_names = {
            "s3:ListBuckets": "s3:ListAllMyBuckets",
            "elb:DescribeLoadBalancers": "elasticloadbalancing:DescribeLoadBalancers",
            "elbv2:DescribeLoadBalancers": "elasticloadbalancing:DescribeLoadBalancers",
            "efs:DescribeFileSystems": "elasticfilesystem:DescribeFileSystems",
        }
        calls = {f"{service}:{name}" for service, name in collector.ALLOWED_CALLS}
        needed = {other_names.get(call, call) for call in calls - {"sts:GetCallerIdentity"}}
        assert needed == set(READ_ACTIONS)
        assert collector.OUTPUT == account_access.OUTPUT

    def test_the_session_policy_allows_exactly_that(self) -> None:
        (statement,) = json.loads(SESSION_POLICY)["Statement"]
        assert statement == {"Effect": "Allow", "Action": list(READ_ACTIONS), "Resource": "*"}
        assert not any("*" in action for action in READ_ACTIONS)

    def test_the_customers_role_allows_exactly_that(self) -> None:
        page = ROOT / "frontend" / "src" / "connect"
        assert json.loads((page / "readActions.json").read_text("utf-8")) == list(READ_ACTIONS)
        role = (page / "role.ts").read_text("utf-8")
        assert f'ROLE_NAME = "{ROLE_NAME}"' in role
        assert '{ Effect: "Allow", Action: READ_ACTIONS, Resource: "*" }' in role
        assert '{ Effect: "Deny", NotAction: READ_ACTIONS, Resource: "*" }' in role

    def test_the_session_policy_fits(self) -> None:
        assert len(SESSION_POLICY) <= 2048


def script(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "stand_in.py"
    path.write_text("import json, os, sys, time\n" + text, encoding="utf-8")
    return path


WRITE = "open('migrateiq-aws-inventory.json', 'w').write({})\n"


class TestTheProcess:
    def test_it_gets_the_customers_sign_in_and_nothing_of_ours(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "our-own-key")
        monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_FULL_URI", "http://ours")
        monkeypatch.setenv("AWS_PROFILE", "ours")
        monkeypatch.setenv("TABLE_NAME", "our-table")
        # Added to what is there: some Python builds do not start without their own library path.
        paths = [*filter(None, [os.environ.get("LD_LIBRARY_PATH")]), "/var/lang/lib"]
        monkeypatch.setenv("LD_LIBRARY_PATH", ":".join(paths))
        text = WRITE.format("json.dumps([dict(os.environ), sys.argv[1:], os.getcwd()])")
        found = collect(KEYS, label="-x; rm", seconds=30, script=script(tmp_path, text))
        environment, arguments, folder = json.loads(found)
        assert environment["AWS_ACCESS_KEY_ID"] == "AKIDEXAMPLE"
        assert environment["AWS_SESSION_TOKEN"] == "token-example"
        assert environment["LD_LIBRARY_PATH"] == ":".join(paths)
        assert "our" not in json.dumps({k: v for k, v in environment.items() if "PATH" not in k})
        aws_names = {name for name in environment if name.startswith("AWS_")}
        assert aws_names == {
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "AWS_DEFAULT_REGION",
            "AWS_EC2_METADATA_DISABLED",
            "AWS_CONFIG_FILE",
            "AWS_SHARED_CREDENTIALS_FILE",
        }
        assert arguments == ["--yes", "--label=-x; rm"]
        assert not os.path.exists(folder)

    def test_two_readings_share_nothing(self, tmp_path: Path) -> None:
        text = "seen = os.listdir('.')\nos.mkdir('.migrateiq-collector-cache')\n" + WRITE.format(
            "json.dumps(seen)"
        )
        stand_in = script(tmp_path, text)
        for _ in range(2):
            assert collect(KEYS, label="Dev", seconds=30, script=stand_in) == b"[]"

    def test_at_the_time_limit_it_is_ended(self, tmp_path: Path) -> None:
        mark = tmp_path / "still-running"
        text = f"time.sleep(3)\nopen({str(mark)!r}, 'w').write('x')\n"
        with pytest.raises(AccessError) as caught:
            collect(KEYS, label="Dev", seconds=0.5, script=script(tmp_path, text))
        assert caught.value.problem == AccessProblem.TOO_LARGE
        time.sleep(3)
        assert not mark.exists()

    @pytest.mark.parametrize(
        "text",
        [
            "sys.exit(1)",
            WRITE.format("'{}'") + "sys.exit(1)",
            "pass",
            WRITE.format("''"),
            WRITE.format("'x' * (10 * 1024 * 1024 + 1)"),
        ],
        ids=["failed", "failed-with-file", "no-file", "empty", "too-large"],
    )
    def test_no_good_file_no_result(self, tmp_path: Path, text: str) -> None:
        with pytest.raises(AccessError) as caught:
            collect(KEYS, label="Dev", seconds=30, script=script(tmp_path, text))
        assert caught.value.problem == AccessProblem.NOT_READ

    def test_the_exit_code_is_kept_for_the_log(self, tmp_path: Path) -> None:
        with pytest.raises(AccessError) as caught:
            collect(KEYS, label="Dev", seconds=30, script=script(tmp_path, "sys.exit(7)"))
        assert caught.value.exit_code == 7

    def test_its_output_reaches_no_log(
        self, tmp_path: Path, capfd: pytest.CaptureFixture[str]
    ) -> None:
        text = "print('cost 123')\nprint('key', file=sys.stderr)\n" + WRITE.format("'{}'")
        collect(KEYS, label="Dev", seconds=30, script=script(tmp_path, text))
        assert capfd.readouterr() == ("", "")

    def test_the_real_script_works_there(self, tmp_path: Path) -> None:
        """The conftest guard against the network does not reach another process, so this blocks
        it there, and moto answers instead of AWS."""
        text = f"""
import runpy, socket
from moto import mock_aws

def refuse(*args, **kwargs):
    raise OSError("no network in tests")

socket.socket.connect = socket.create_connection = socket.getaddrinfo = refuse
sys.argv[0] = {str(SCRIPT)!r}
with mock_aws():
    import boto3
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="a-bucket-of-the-customer")
    runpy.run_path({str(SCRIPT)!r}, run_name="__main__")
"""
        found = parse_aws_inventory(
            collect(KEYS, label="Dev", seconds=100, script=script(tmp_path, text))
        )
        assert found.label == "Dev"
        assert [one.name for one in found.buckets] == ["a-bucket-of-the-customer"]
