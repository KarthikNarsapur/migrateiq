"""AWS clients with short timeouts and capped retries, created once per container.

Handlers run under a hard time budget, so a stuck connection must fail fast instead of eating
it. Tests clear the cache between runs because moto patches clients when they are created.
"""

from __future__ import annotations

from typing import Any

import boto3
from botocore.config import Config

from migrateiq.common.settings import Settings

_CONFIG = Config(
    connect_timeout=2,
    read_timeout=5,
    retries={"max_attempts": 2, "mode": "standard"},
    signature_version="s3v4",
    s3={"addressing_style": "virtual"},
)

_cache: dict[str, Any] = {}


def s3_client(settings: Settings) -> Any:
    del settings  # buckets are passed per call; the client itself is not bucket specific
    if "s3" not in _cache:
        _cache["s3"] = boto3.client("s3", config=_CONFIG)
    return _cache["s3"]


def dynamodb_table(settings: Settings) -> Any:
    key = f"table:{settings.table_name}"
    if key not in _cache:
        _cache[key] = boto3.resource("dynamodb", config=_CONFIG).Table(settings.table_name)
    return _cache[key]


def clear_caches() -> None:
    _cache.clear()
