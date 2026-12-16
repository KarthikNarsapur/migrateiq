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
# One exact origin: https, a host name, optionally a port. No wildcard, no path.
_ORIGIN = re.compile(r"https://[a-z0-9][a-z0-9.\-]*[a-z0-9](?::[0-9]{1,5})?", re.ASCII)


@dataclass(frozen=True, slots=True)
class Settings:
    table_name: str
    upload_bucket: str
    reports_bucket: str
    data_kms_key_arn: str
    allowed_origin: str


def _read(environ: Mapping[str, str], name: str, pattern: re.Pattern[str]) -> str:
    value = environ.get(name)
    if value is None or not pattern.fullmatch(value):
        raise InternalError(f"invalid_setting:{name}")
    return value


def allowed_origin_only(environ: Mapping[str, str] | None = None) -> str | None:
    """The CORS origin when it is valid, even if other settings are broken. Never raises."""
    value = (os.environ if environ is None else environ).get("ALLOWED_ORIGIN")
    return value if value is not None and _ORIGIN.fullmatch(value) else None


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    source = os.environ if environ is None else environ
    return Settings(
        table_name=_read(source, "TABLE_NAME", _TABLE),
        upload_bucket=_read(source, "UPLOAD_BUCKET", _BUCKET),
        reports_bucket=_read(source, "REPORTS_BUCKET", _BUCKET),
        data_kms_key_arn=_read(source, "DATA_KMS_KEY_ARN", _KMS_KEY_ARN),
        allowed_origin=_read(source, "ALLOWED_ORIGIN", _ORIGIN),
    )
