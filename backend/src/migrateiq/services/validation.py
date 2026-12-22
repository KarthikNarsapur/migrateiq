"""Explicit request schemas. Unknown fields are rejected and nothing is echoed back."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from migrateiq.common.errors import ValidationError
from migrateiq.core import aws_inventory, inventory
from migrateiq.core.tco import InvalidCostError, parse_monthly_cost
from migrateiq.services.models import CSV_TYPE, EXTENSIONS, JSON_TYPE
from migrateiq.services.pricing_source import available_regions

MAX_FILE_NAME_LENGTH = 255
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_FORMULA_PREFIX = "=+-@\t\r"
_UPLOAD_FIELDS = frozenset({"file_name", "size", "content_type"})
_START_FIELDS = frozenset({"current_monthly_cost", "region"})


@dataclass(frozen=True, slots=True)
class UploadRequest:
    file_name: str
    size: int
    content_type: str


@dataclass(frozen=True, slots=True)
class StartRequest:
    current_monthly_cost: Decimal
    region: str


def size_limit(content_type: str) -> int:
    """Per-type upload limit. Read at call time so the parser's limits stay the single source."""
    if content_type == JSON_TYPE:
        return aws_inventory.MAX_BYTES
    return inventory.MAX_CSV_BYTES if content_type == CSV_TYPE else inventory.MAX_XLSX_BYTES


def _require_exact_fields(body: Mapping[str, object], allowed: frozenset[str]) -> None:
    if set(body) != allowed:
        raise ValidationError("unexpected_or_missing_fields")


def _file_name(value: object, content_type: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_FILE_NAME_LENGTH:
        raise ValidationError("invalid_file_name")
    if "/" in value or "\\" in value:
        raise ValidationError("invalid_file_name")
    first, lead = value[:1], value.lstrip()[:1]
    if first in _FORMULA_PREFIX or lead in _FORMULA_PREFIX.replace("\t", "").replace("\r", ""):
        raise ValidationError("invalid_file_name")
    if any(unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in value):
        raise ValidationError("invalid_file_name")
    name = unicodedata.normalize("NFC", value).strip()
    extension = EXTENSIONS[content_type]
    if not name.lower().endswith(extension) or len(name) == len(extension):
        raise ValidationError("file_name_does_not_match_type")
    return name


def validate_upload_request(body: Mapping[str, object]) -> UploadRequest:
    _require_exact_fields(body, _UPLOAD_FIELDS)
    content_type = body["content_type"]
    if not isinstance(content_type, str) or content_type not in EXTENSIONS:
        raise ValidationError("unsupported_content_type")
    size = body["size"]
    if type(size) is not int or not 1 <= size <= size_limit(content_type):
        raise ValidationError("invalid_size")
    return UploadRequest(_file_name(body["file_name"], content_type), size, content_type)


def validate_start_request(body: Mapping[str, object]) -> StartRequest | None:
    """None for exactly `{}`, the body of an AWS account assessment. Whether that is the right
    body depends on the stored item: services/starting.py checks it."""
    if not body:
        return None
    _require_exact_fields(body, _START_FIELDS)
    cost = body["current_monthly_cost"]
    if not isinstance(cost, str):
        raise ValidationError("invalid_cost")
    try:
        parsed = parse_monthly_cost(cost)
    except InvalidCostError:
        raise ValidationError("invalid_cost") from None
    region = body["region"]
    # Exact membership of the packaged Regions: nothing is trimmed, folded or built into a path.
    if not isinstance(region, str) or region not in available_regions():
        raise ValidationError("invalid_region")
    return StartRequest(parsed, region)
