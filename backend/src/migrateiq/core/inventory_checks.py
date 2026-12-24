"""Strict checks shared by the readers of the AWS and Azure inventory files.

The uploaded file is untrusted (CLAUDE.md rules 5 and 6). Every check takes a decoded JSON value and
returns the clean value or raises `BadValueError`, which carries a code and the place in the format,
never the content. What differs between the two formats is a parameter.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, NoReturn

MAX_NUMBER_LENGTH = 32
# Measured averages can differ from the maximum in the last digits.
PERCENT_ROUNDING = 0.01

# Each reader adds its own `not_an_inventory` and the codes that only it uses.
MESSAGES: Mapping[str, str] = {
    "invalid_input": "The upload was not provided as bytes.",
    "empty_file": "The file is empty.",
    "file_too_large": "The file is larger than the maximum allowed size.",
    "invalid_encoding": "The file is not valid UTF-8 text.",
    "too_complex": "The file has too many values or is nested too deeply.",
    "malformed_json": "The file could not be read as JSON.",
    "unsupported_version": "This version of the inventory file is not supported.",
    "duplicate_field": "A field appears more than once.",
    "unknown_field": "The file has a field that is not part of the format.",
    "missing_field": "A required field is missing.",
    "wrong_type": "A value has the wrong type.",
    "invalid_number": "A value is not a valid number.",
    "out_of_range": "A number is outside the allowed range.",
    "invalid_value": "A value is not one of the allowed values.",
    "text_too_long": "A text is longer than the maximum allowed.",
    "control_characters": "A text contains control or invisible characters.",
    "too_many_items": "A list has more entries than the maximum allowed.",
    "duplicate_item": "An entry appears more than once in a list.",
    "inconsistent": "Values in the file contradict each other.",
}

type Check = Callable[[Any], Any]


class BadValueError(Exception):
    """Internal to the readers: carries a code and the place, never the value."""

    def __init__(self, code: str, where: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.where = where


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

# Unlike core/inventory.py, private-use (Co) and unassigned (Cn) characters are accepted: an icon,
# or an emoji newer than Python's Unicode tables, must not cost the customer the whole file.
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})

_DECIMAL = re.compile(r"-?[0-9]{1,12}(?:\.[0-9]{1,10})?")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def string(value: Any) -> str:
    if type(value) is not str:
        raise BadValueError("wrong_type")
    return value


def clean(value: Any, limit: int, redact: Callable[[str], str]) -> str:
    """NFC-normalised, trimmed and redacted. Can be empty."""
    found = string(value)
    if len(found) > limit:
        raise BadValueError("text_too_long")
    if not (found.isascii() and found.isprintable()):
        if any(unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in found):
            raise BadValueError("control_characters")
        found = unicodedata.normalize("NFC", found)
    return redact(found.strip())


def text(limit: int, redact: Callable[[str], str]) -> Check:
    def check(value: Any) -> str:
        found = clean(value, limit, redact)
        if not found:
            raise BadValueError("invalid_value")
        return found

    return check


def pattern(allowed: re.Pattern[str]) -> Check:
    def check(value: Any) -> str:
        if not allowed.fullmatch(string(value)):
            raise BadValueError("invalid_value")
        return value

    return check


year_month = pattern(re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])"))
collector_version = pattern(re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}"))


def one_of(*allowed: str) -> Check:
    def check(value: Any) -> str:
        if string(value) not in allowed:
            raise BadValueError("invalid_value")
        return value

    return check


def integer(low: int, high: int) -> Check:
    def check(value: Any) -> int:
        if type(value) is not int:  # bool is a subclass of int
            raise BadValueError("wrong_type")
        if not low <= value <= high:
            raise BadValueError("out_of_range")
        return value

    return check


def number(high: int, *, above_zero: bool = False) -> Check:
    def check(value: Any) -> float:
        if type(value) not in (int, float):
            raise BadValueError("wrong_type")
        if not 0 <= value <= high or (above_zero and value == 0):
            raise BadValueError("out_of_range")
        return float(value)

    return check


def boolean(value: Any) -> bool:
    if type(value) is not bool:
        raise BadValueError("wrong_type")
    return value


def decimal(value: Any) -> Decimal:
    if not _DECIMAL.fullmatch(string(value)):
        raise BadValueError("invalid_number")
    return Decimal(value)


def utc_time(value: Any) -> datetime:
    if not _TIME.fullmatch(string(value)):
        raise BadValueError("invalid_value")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise BadValueError("invalid_value") from None


def optional(check: Check) -> Check:
    return lambda value: None if value is None else check(value)


def list_of(check: Check, limit: int) -> Check:
    def read(value: Any) -> tuple[Any, ...]:
        if type(value) is not list:
            raise BadValueError("wrong_type")
        if len(value) > limit:
            raise BadValueError("too_many_items")
        items = []
        for index, item in enumerate(value):
            try:
                items.append(check(item))
            except BadValueError as bad:
                raise BadValueError(bad.code, f"[{index}]{bad.where}") from None
        return tuple(items)

    return read


def unique(check: Check) -> Check:
    def read(value: Any) -> tuple[Any, ...]:
        items = check(value)
        if len(set(items)) != len(items):
            raise BadValueError("duplicate_item")
        return items

    return read


def object_of(build: Callable[..., Any], fields: Mapping[str, Check]) -> Check:
    def read(value: Any) -> Any:
        if type(value) is not dict:
            raise BadValueError("wrong_type")
        if value.keys() != fields.keys():
            unknown = value.keys() - fields.keys()
            raise BadValueError("unknown_field" if unknown else "missing_field")
        found = {}
        for name, check in fields.items():
            try:
                # `class` is a Python keyword.
                found["class_name" if name == "class" else name] = check(value[name])
            except BadValueError as bad:
                raise BadValueError(bad.code, f".{name}{bad.where}") from None
        return build(**found)

    return read


def anything(value: Any) -> Any:
    """For `format` and `version`, which `read_document` has checked already."""
    return value


@dataclass(frozen=True, slots=True)
class Usage:
    hours: int
    average: float
    p95: float
    maximum: float


def _build_usage(**fields: Any) -> Usage:
    found = Usage(**fields)
    if max(found.average, found.p95) > found.maximum + PERCENT_ROUNDING:
        raise BadValueError("inconsistent")
    return found


_percent = number(100)
usage = optional(
    object_of(
        _build_usage,
        {"hours": integer(1, 336), "average": _percent, "p95": _percent, "maximum": _percent},
    )
)


# ---------------------------------------------------------------------------
# Rules over several entries
# ---------------------------------------------------------------------------


def require_unique(
    where: str,
    keys: Iterable[tuple[str | None, ...]],
    *,
    may_repeat: Callable[[tuple[str | None, ...]], bool] = lambda key: False,
) -> None:
    seen = set()
    for index, key in enumerate(keys):
        if key in seen and not may_repeat(key):
            raise BadValueError("duplicate_item", f".{where}[{index}]")
        seen.add(key)


def is_last_full_month(month: str, collected_at: datetime) -> bool:
    """`month` is YYYY-MM. Counted in months, because year 1 has no month before it."""
    year, number_of_month = map(int, month.split("-"))
    return year * 12 + number_of_month == collected_at.year * 12 + collected_at.month - 1


def totals(amounts: Iterable[tuple[str, Decimal]]) -> dict[str, Decimal]:
    """Added up by name, highest first."""
    added: dict[str, Decimal] = defaultdict(Decimal)
    for name, amount in amounts:
        added[name] += amount
    return dict(sorted(added.items(), key=lambda item: (-item[1], item[0])))


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

# Possessive, and the closing quote is optional, so hostile text cannot cause backtracking.
_JSON_STRING = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?+', re.DOTALL)
_BRACKET = re.compile(r"[\[\]{}]")


@dataclass(frozen=True, slots=True)
class Limits:
    max_bytes: int
    max_depth: int
    max_containers: int
    max_commas: int


def _check_complexity(content: str, limits: Limits) -> None:
    """Bound depth and memory before json.loads builds any object."""
    skeleton = _JSON_STRING.sub("", content)
    brackets = sum(map(skeleton.count, "[]{}"))
    if brackets > 2 * limits.max_containers or skeleton.count(",") > limits.max_commas:
        raise BadValueError("too_complex")
    depth = 0
    for bracket in _BRACKET.findall(skeleton):
        depth += 1 if bracket in "[{" else -1
        if depth > limits.max_depth:
            raise BadValueError("too_complex")


def _bounded(convert: Callable[[str], float]) -> Callable[[str], float]:
    def read(digits: str) -> float:
        if len(digits) > MAX_NUMBER_LENGTH:
            raise BadValueError("invalid_number")
        found = convert(digits)
        if not math.isfinite(found):
            raise BadValueError("invalid_number")
        return found

    return read


def _refuse_constant(_: str) -> NoReturn:
    raise BadValueError("invalid_number")


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise BadValueError("duplicate_field")
    return fields


def read_document(
    data: bytes, format_name: str, readers: Mapping[int, Check], limits: Limits
) -> Any:
    """Decode the file and read it with the reader of its version."""
    if not isinstance(data, bytes):
        raise BadValueError("invalid_input")
    if not data:
        raise BadValueError("empty_file")
    if len(data) > limits.max_bytes:
        raise BadValueError("file_too_large")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise BadValueError("invalid_encoding") from None
    _check_complexity(content, limits)
    try:
        root = json.loads(
            content,
            parse_int=_bounded(int),
            parse_float=_bounded(float),
            parse_constant=_refuse_constant,
            object_pairs_hook=_refuse_duplicates,
        )
    except ValueError:
        raise BadValueError("malformed_json") from None
    # Before the exact field check, so that a file of a later version gets the right message.
    if type(root) is not dict or root.get("format") != format_name:
        raise BadValueError("not_an_inventory")
    if type(root.get("version")) is not int or root["version"] not in readers:
        raise BadValueError("unsupported_version")
    return readers[root["version"]](root)
