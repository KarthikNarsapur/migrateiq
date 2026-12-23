"""AWS clients with short timeouts and capped retries, created once per container.

Handlers run under a hard time budget, so a stuck connection must fail fast instead of eating
it. Tests clear the cache between runs because moto patches clients when they are created.
"""

from __future__ import annotations

import re
from typing import Any

import boto3
from botocore.config import Config

from migrateiq.common.errors import InternalError
from migrateiq.common.settings import Settings

_FUNCTION_ARN = re.compile(r"arn:aws[a-z\-]*:lambda:[a-z0-9\-]+:([0-9]{12}):function:", re.ASCII)

_CONFIG = Config(
    connect_timeout=2,
    read_timeout=5,
    retries={"max_attempts": 2, "mode": "standard"},
    signature_version="s3v4",
    s3={"addressing_style": "virtual"},
)

# Same timeouts, but the S3-specific signing and addressing options do not apply to SQS and STS.
_SQS_CONFIG = Config(
    connect_timeout=2, read_timeout=5, retries={"max_attempts": 2, "mode": "standard"}
)

_cache: dict[str, Any] = {}


def s3_client(settings: Settings) -> Any:
    del settings  # buckets are passed per call; the client itself is not bucket specific
    if "s3" not in _cache:
        _cache["s3"] = boto3.client("s3", config=_CONFIG)
    return _cache["s3"]


def sqs_client(settings: Settings) -> Any:
    del settings  # the queue URL is passed per call
    if "sqs" not in _cache:
        _cache["sqs"] = boto3.client("sqs", config=_SQS_CONFIG)
    return _cache["sqs"]


def sts_client(settings: Settings) -> Any:
    """AWS's sign-in service in our own Region, not the shared one in us-east-1."""
    del settings  # the role is passed per call
    if "sts" not in _cache:
        region = boto3.session.Session().region_name
        _cache["sts"] = boto3.client(
            "sts", endpoint_url=f"https://sts.{region}.amazonaws.com", config=_SQS_CONFIG
        )
    return _cache["sts"]


def dynamodb_table(settings: Settings) -> Any:
    key = f"table:{settings.table_name}"
    if key not in _cache:
        _cache[key] = boto3.resource("dynamodb", config=_CONFIG).Table(settings.table_name)
    return _cache[key]


def own_account_id(context: Any) -> str:
    """The AWS account this function runs in, from its own ARN. Fails closed."""
    match = _FUNCTION_ARN.match(str(getattr(context, "invoked_function_arn", "")))
    if match is None:
        raise InternalError("own_account_unknown")
    return match[1]


def clear_caches() -> None:
    _cache.clear()
