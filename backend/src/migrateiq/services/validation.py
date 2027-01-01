"""Explicit request schemas. Unknown fields are rejected and nothing is echoed back."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from migrateiq.common.errors import ValidationError
from migrateiq.core import aws_inventory, azure_inventory, gcp_inventory, inventory
from migrateiq.core.aws_move import MAX_BOTH_SIDES_DAYS
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.tco import InvalidCostError, parse_monthly_cost
from migrateiq.services.models import (
    CSV_TYPE,
    ESTATE_SOURCES,
    EXTENSIONS,
    JSON_TYPE,
    SOURCE_ATTRIBUTE,
    SOURCE_AZURE,
    SOURCE_GCP,
)
from migrateiq.services.pricing_source import available_regions, service_price_regions

MAX_FILE_NAME_LENGTH = 255
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_FORMULA_PREFIX = "=+-@\t\r"
_UPLOAD_FIELDS = frozenset({"file_name", "size", "content_type"})  # source: optional
_START_FIELDS = frozenset({"current_monthly_cost", "region"})
_MOVE_FIELDS = frozenset(
    {"target_region", "account", "both_sides_days"}
)  # source_regions: optional


@dataclass(frozen=True, slots=True)
class UploadRequest:
    file_name: str
    size: int
    content_type: str
    source: str | None = None  # one of ESTATE_SOURCES, or None


@dataclass(frozen=True, slots=True)
class StartRequest:
    current_monthly_cost: Decimal
    region: str


@dataclass(frozen=True, slots=True)
class MoveRequest:
    """The move that an AWS account assessment compares (docs/aws-assessment-api.md)."""

    target_region: str
    same_account: bool
    both_sides_days: int
    source_regions: tuple[str, ...] | None  # None: every Region with resources

    def stored(self) -> dict[str, object]:
        """The body it came from, which `validate_move` reads again in the worker."""
        body: dict[str, object] = {
            "target_region": self.target_region,
            "account": "same" if self.same_account else "other",
            "both_sides_days": self.both_sides_days,
        }
        if self.source_regions is not None:
            body["source_regions"] = list(self.source_regions)
        return body


@dataclass(frozen=True, slots=True)
class EstateMoveRequest:
    """The Region that an estate of another cloud moves to (docs/azure-assessment-api.md,
    docs/gcp-assessment-api.md)."""

    target_region: str

    def stored(self) -> dict[str, object]:
        return {"target_region": self.target_region}


def size_limit(content_type: str, source: object = None) -> int:
    """Per-type upload limit. Read at call time so the parser's limits stay the single source."""
    if content_type == JSON_TYPE:
        if source == SOURCE_AZURE:
            return azure_inventory.MAX_BYTES
        return gcp_inventory.MAX_BYTES if source == SOURCE_GCP else aws_inventory.MAX_BYTES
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
    _require_exact_fields({k: v for k, v in body.items() if k != SOURCE_ATTRIBUTE}, _UPLOAD_FIELDS)
    content_type = body["content_type"]
    if not isinstance(content_type, str) or content_type not in EXTENSIONS:
        raise ValidationError("unsupported_content_type")
    source = None
    if SOURCE_ATTRIBUTE in body:
        source = body[SOURCE_ATTRIBUTE]
        if (
            not isinstance(source, str)
            or source not in ESTATE_SOURCES.values()
            or content_type != JSON_TYPE
        ):
            raise ValidationError("invalid_source")
    size = body["size"]
    if type(size) is not int or not 1 <= size <= size_limit(content_type, source):
        raise ValidationError("invalid_size")
    return UploadRequest(_file_name(body["file_name"], content_type), size, content_type, source)


def _move_region(value: object) -> str:
    # Exact membership: nothing is trimmed, folded or built into a path.
    if not isinstance(value, str) or value not in service_price_regions():
        raise ValidationError("invalid_region")
    return value


def validate_move(value: object) -> MoveRequest:
    if not isinstance(value, dict):
        raise ValidationError("invalid_move")
    _require_exact_fields({k: v for k, v in value.items() if k != "source_regions"}, _MOVE_FIELDS)
    account, days = value["account"], value["both_sides_days"]
    if not isinstance(account, str) or account not in ("same", "other"):
        raise ValidationError("invalid_account")
    if type(days) is not int or not 0 <= days <= MAX_BOTH_SIDES_DAYS:
        raise ValidationError("invalid_days")
    target = _move_region(value["target_region"])
    sources: tuple[str, ...] | None = None
    if "source_regions" in value:
        listed = value["source_regions"]
        if not isinstance(listed, list) or not 1 <= len(listed) <= len(REGION_NAMES):
            raise ValidationError("invalid_source_regions")
        sources = tuple(map(_move_region, listed))
        if len(set(sources)) != len(sources) or (account == "same" and target in sources):
            raise ValidationError("invalid_source_regions")
    return MoveRequest(target, account == "same", days, sources)


type AnyStartRequest = StartRequest | MoveRequest | EstateMoveRequest | None


def validate_start_request(body: Mapping[str, object]) -> AnyStartRequest:
    """None for exactly `{}`. A `MoveRequest` for `{"move": {...}}`, of an AWS account assessment,
    and an `EstateMoveRequest` for `{"target_region": ...}`, of an estate. Whether that is the
    right body depends on the stored item: services/starting.py checks it."""
    if not body:
        return None
    if set(body) == {"move"}:
        return validate_move(body["move"])
    if set(body) == {"target_region"}:
        return EstateMoveRequest(_move_region(body["target_region"]))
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
