"""Runtime configuration from environment variables, validated once per invocation.

A bad or missing value is a deployment problem, never a client problem, so it raises an
InternalError whose reason names the variable (logged, never returned to the caller).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from migrateiq.common.errors import InternalError

_TABLE = re.compile(r"[A-Za-z0-9_.\-]{3,255}", re.ASCII)
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]", re.ASCII)
_KMS_KEY_ARN = re.compile(r"arn:aws[a-z\-]*:kms:[a-z0-9\-]+:[0-9]{12}:key/[0-9a-f\-]{36}", re.ASCII)
_QUEUE_URL = re.compile(
    r"https://sqs\.[a-z0-9\-]+\.amazonaws\.com(?:\.cn)?/[0-9]{12}/[A-Za-z0-9_\-]{1,80}", re.ASCII
)
# One exact origin: https, a host name, optionally a port. No wildcard, no path.
_ORIGIN = re.compile(r"https://[a-z0-9][a-z0-9.\-]*[a-z0-9](?::[0-9]{1,5})?", re.ASCII)
# The environment is the end of the name of the role that signs in (frontend/src/config.ts).
_AZURE_AUDIENCE_PREFIX = re.compile(r"migrateiq-[a-z0-9\-]{1,41}-azure-", re.ASCII)


DEFAULT_RETENTION_DAYS = 30
DEFAULT_PENDING_MAX_AGE_MINUTES = 60
DEFAULT_QUEUE_MAX_RECEIVES = 3


@dataclass(frozen=True, slots=True)
class Settings:
    table_name: str
    upload_bucket: str
    reports_bucket: str
    data_kms_key_arn: str
    allowed_origin: str
    # The work queue. Optional so that the Lambdas that never touch it need not be given it; the
    # code that does use it refuses to run when it is missing.
    queue_url: str | None = None
    # The queues of the functions that sign in to connected AWS accounts. Only the function that
    # serves /connections sends to them.
    reads_queue_url: str | None = None
    tests_queue_url: str | None = None
    # The same for connected Azure directories: both or neither. Without them Azure is switched off.
    azure_reads_queue_url: str | None = None
    azure_tests_queue_url: str | None = None
    # Only for the functions that sign in to Azure: what every note to Azure is addressed to, before
    # the code of the connection. Their role may ask AWS for no other notes.
    azure_audience_prefix: str | None = None
    # How long an assessment's data is kept (DynamoDB TTL). The value is a CloudThat business
    # decision that is still open, so the default is deliberately short.
    retention_days: int = DEFAULT_RETENTION_DAYS
    # Age after which an assessment that is still waiting is marked EXPIRED.
    pending_max_age_minutes: int = DEFAULT_PENDING_MAX_AGE_MINUTES
    # Must equal maxReceiveCount of the queue's redrive policy: the worker marks an assessment
    # FAILED on its last delivery instead of letting a poison message cycle.
    queue_max_receives: int = DEFAULT_QUEUE_MAX_RECEIVES

    @property
    def azure_available(self) -> bool:
        return self.azure_reads_queue_url is not None and self.azure_tests_queue_url is not None


def _read(environ: Mapping[str, str], name: str, pattern: re.Pattern[str]) -> str:
    value = environ.get(name)
    if value is None or not pattern.fullmatch(value):
        raise InternalError(f"invalid_setting:{name}")
    return value


def _read_int(environ: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    value = environ.get(name)
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,6}", value, re.ASCII) or not low <= int(value) <= high:
        raise InternalError(f"invalid_setting:{name}")
    return int(value)


def _read_optional(environ: Mapping[str, str], name: str, pattern: re.Pattern[str]) -> str | None:
    return None if name not in environ else _read(environ, name, pattern)


def allowed_origin_only(environ: Mapping[str, str] | None = None) -> str | None:
    """The CORS origin when it is valid, even if other settings are broken. Never raises."""
    value = (os.environ if environ is None else environ).get("ALLOWED_ORIGIN")
    return value if value is not None and _ORIGIN.fullmatch(value) else None


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    source = os.environ if environ is None else environ
    azure_reads = _read_optional(source, "AZURE_READS_QUEUE_URL", _QUEUE_URL)
    azure_tests = _read_optional(source, "AZURE_TESTS_QUEUE_URL", _QUEUE_URL)
    if (azure_reads is None) != (azure_tests is None):
        missing = "AZURE_READS_QUEUE_URL" if azure_reads is None else "AZURE_TESTS_QUEUE_URL"
        raise InternalError(f"invalid_setting:{missing}")
    return Settings(
        table_name=_read(source, "TABLE_NAME", _TABLE),
        upload_bucket=_read(source, "UPLOAD_BUCKET", _BUCKET),
        reports_bucket=_read(source, "REPORTS_BUCKET", _BUCKET),
        data_kms_key_arn=_read(source, "DATA_KMS_KEY_ARN", _KMS_KEY_ARN),
        allowed_origin=_read(source, "ALLOWED_ORIGIN", _ORIGIN),
        queue_url=_read_optional(source, "QUEUE_URL", _QUEUE_URL),
        reads_queue_url=_read_optional(source, "READS_QUEUE_URL", _QUEUE_URL),
        tests_queue_url=_read_optional(source, "TESTS_QUEUE_URL", _QUEUE_URL),
        azure_reads_queue_url=azure_reads,
        azure_tests_queue_url=azure_tests,
        azure_audience_prefix=_read_optional(
            source, "AZURE_AUDIENCE_PREFIX", _AZURE_AUDIENCE_PREFIX
        ),
        retention_days=_read_int(source, "RETENTION_DAYS", DEFAULT_RETENTION_DAYS, 1, 3650),
        pending_max_age_minutes=_read_int(
            source, "PENDING_MAX_AGE_MINUTES", DEFAULT_PENDING_MAX_AGE_MINUTES, 30, 10_080
        ),
        queue_max_receives=_read_int(
            source, "QUEUE_MAX_RECEIVES", DEFAULT_QUEUE_MAX_RECEIVES, 1, 10
        ),
    )
