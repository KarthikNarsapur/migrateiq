"""Sign in to a customer's AWS account and read its inventory (docs/aws-connect-design.md).

`sign_in` assumes the customer's role, but only after it has seen that AWS refuses us without the
external ID and with a wrong one. Otherwise anybody who knows the account ID could read it
through us. Only a plain "access denied" counts as refused; any other answer stops everything.

`collect` runs the public collector script, unchanged, in a process of its own. That process gets
the customer's temporary credentials and is passed nothing of ours, so boto3 cannot fall back to
the rights of this function. It is no wall against hostile code: the process has the same user,
and could read ours through /proc. It runs only our own fixed script. Its folder is new and is
removed afterwards, and at the time limit it is killed with all its threads. So nothing of one
customer is left when Lambda reuses this process for the next one. Its output is dropped: it names
costs, which do not belong in our logs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from migrateiq.core.aws_inventory import MAX_BYTES

ROLE_NAME = "MigrateIQReadOnly"
SESSION_SECONDS = 900  # the shortest that AWS allows
# IAM's names for the calls in the collector's ALLOWED_CALLS. sts:GetCallerIdentity needs none.
READ_ACTIONS = (
    "ce:GetCostAndUsage",
    "cloudwatch:GetMetricData",
    "cloudwatch:ListMetrics",
    "ec2:DescribeAddresses",
    "ec2:DescribeInstances",
    "ec2:DescribeNatGateways",
    "ec2:DescribeRegions",
    "ec2:DescribeReservedInstances",
    "ec2:DescribeSnapshots",
    "ec2:DescribeVolumes",
    "elasticfilesystem:DescribeFileSystems",
    "elasticloadbalancing:DescribeLoadBalancers",
    "rds:DescribeDBClusters",
    "rds:DescribeDBInstances",
    "rds:DescribeReservedDBInstances",
    "s3:GetBucketLocation",
    "s3:ListAllMyBuckets",
    "savingsplans:DescribeSavingsPlans",
)
SESSION_POLICY = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": list(READ_ACTIONS), "Resource": "*"}],
    },
    separators=(",", ":"),
)
COLLECTOR = Path(__file__).resolve().parents[2] / "migrateiq_collect.py"  # package_lambda.py
OUTPUT = "migrateiq-aws-inventory.json"

_ACCOUNT_ID = re.compile(r"[0-9]{12}", re.ASCII)


class AccessProblem(StrEnum):
    """Why there is no inventory. These codes are stored, shown as our own text, and logged."""

    ROLE_REFUSED = "role_refused"
    EXTERNAL_ID_NOT_REQUIRED = "external_id_not_required"
    TRY_AGAIN = "try_again"
    TOO_LARGE = "account_too_large"
    NOT_READ = "account_not_read"
    CONNECTION_GONE = "connection_gone"
    # Only of Azure connections (azure_access.py).
    AZURE_REFUSED = "azure_refused"
    NO_SUBSCRIPTIONS = "no_subscriptions"


class AccessError(Exception):
    """`exit_code` and `detail` are for the log. A script that gave up has the exit code 1, one
    that did not start another. `detail` is only ever one of our own words."""

    def __init__(
        self, problem: AccessProblem, exit_code: int | None = None, detail: str | None = None
    ) -> None:
        super().__init__(problem.value)
        self.problem = problem
        self.exit_code = exit_code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Credentials:
    """Never stored, logged or put on a queue. repr shows nothing."""

    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)
    session_token: str = field(repr=False)


def _assume(sts: Any, account_id: str, external_id: str | None) -> dict[str, Any] | None:
    """AWS's answer, or None when it says access denied."""
    more = {} if external_id is None else {"ExternalId": external_id}
    try:
        return sts.assume_role(
            RoleArn=f"arn:aws:iam::{account_id}:role/{ROLE_NAME}",
            RoleSessionName=f"migrateiq-{uuid.uuid4().hex}",
            DurationSeconds=SESSION_SECONDS,
            Policy=SESSION_POLICY,
            **more,
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "AccessDenied":
            return None
        raise AccessError(AccessProblem.TRY_AGAIN) from None
    except BotoCoreError:
        raise AccessError(AccessProblem.TRY_AGAIN) from None


def sign_in(sts: Any, *, account_id: str, external_id: str, own_account: str) -> Credentials:
    """Temporary credentials for the customer's role, or an AccessError."""
    known = _ACCOUNT_ID.fullmatch(account_id) and _ACCOUNT_ID.fullmatch(own_account)
    if not known or account_id == own_account:
        raise AccessError(AccessProblem.ROLE_REFUSED)
    for wrong in (None, str(uuid.uuid4())):
        if _assume(sts, account_id, wrong) is not None:
            raise AccessError(AccessProblem.EXTERNAL_ID_NOT_REQUIRED)
    answer = _assume(sts, account_id, external_id)
    if answer is None:
        raise AccessError(AccessProblem.ROLE_REFUSED)
    if answer["AssumedRoleUser"]["Arn"].split(":")[4] != account_id:
        raise AccessError(AccessProblem.ROLE_REFUSED)
    found = answer["Credentials"]
    return Credentials(found["AccessKeyId"], found["SecretAccessKey"], found["SessionToken"])


def taken_over(*names: str) -> dict[str, str]:
    """The settings of ours that a collector's process gets too: where Python finds its parts."""
    return {name: os.environ[name] for name in names if os.environ.get(name)}


def _environment(credentials: Credentials, folder: str) -> dict[str, str]:
    """Everything the collector's process gets."""
    return {
        # Lambda sets it for its own Python, which may not start without it.
        **taken_over("LD_LIBRARY_PATH"),
        "AWS_ACCESS_KEY_ID": credentials.access_key_id,
        "AWS_SECRET_ACCESS_KEY": credentials.secret_access_key,
        "AWS_SESSION_TOKEN": credentials.session_token,
        "AWS_DEFAULT_REGION": "us-east-1",
        # No other place to find credentials or settings.
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_CONFIG_FILE": os.devnull,
        "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "HOME": folder,
        "PYTHONPATH": os.pathsep.join(path for path in sys.path if path),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def run_script(
    command: Sequence[str],
    *,
    environment: Callable[[str], dict[str, str]],
    output: str,
    max_bytes: int,
    seconds: float,
    given: bytes = b"",
) -> bytes:
    """Run one of our own scripts in a new folder and give back the file `output` that it writes.

    `environment` makes all of its settings from the name of the folder. `given` goes to its
    standard input: unlike a setting or an argument, nobody can read that from outside.
    """
    with tempfile.TemporaryDirectory(prefix="migrateiq-") as folder:
        try:
            done = subprocess.run(  # noqa: S603 - our own script, a fixed list, no shell
                [sys.executable, *command],
                cwd=folder,
                env=environment(folder),
                input=given,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise AccessError(AccessProblem.TOO_LARGE) from None
        try:
            with open(os.path.join(folder, output), "rb") as file:
                data = file.read(max_bytes + 1)
        except FileNotFoundError:
            data = b""
    if done.returncode != 0 or not 0 < len(data) <= max_bytes:
        raise AccessError(AccessProblem.NOT_READ, done.returncode)
    return data


def collect(
    credentials: Credentials, *, label: str, seconds: float, script: Path = COLLECTOR
) -> bytes:
    """The inventory file of the account. It is as untrusted as an uploaded one."""
    return run_script(
        [str(script), "--yes", f"--label={label}"],
        environment=lambda folder: _environment(credentials, folder),
        output=OUTPUT,
        max_bytes=MAX_BYTES,
        seconds=seconds,
    )
