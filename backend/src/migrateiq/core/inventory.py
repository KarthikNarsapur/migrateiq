"""Server inventory models and parsers for the CSV template and RVTools xlsx exports.

Uploaded files are untrusted (CLAUDE.md rules 5 and 6). Both parsers:

* never raise on bad input; they return a ParseResult carrying per-row errors, or one file-level
  error and no servers;
* enforce hard limits on file size, rows, columns, cell length and total work (cells visited);
* reject formulas and text that starts with = + - @ tab or carriage return;
* never echo cell content in an error.

Row numbers are spreadsheet rows: the header is row 1.

xlsx workbooks: formulas are rejected before any cell is read, in any column of any sheet
(see _xlsx_safety). Only the columns from the first to the last one in use are read, as plain
values. That keeps our own work small but does not make a wide sheet cheap, because the XML of
every cell still has to be parsed, so the work bound (MAX_CELLS_VISITED) counts the full header
width of every row.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from functools import cache

# importlib.resources is in the standard library and the project requires Python >=3.12, so the
# Python 3.7 importlib2 compatibility rule does not apply.
from importlib import (
    resources,  # noqa: E501  # nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
)
from typing import Any

import openpyxl

from migrateiq.core import _xlsx_safety

# ---------------------------------------------------------------------------
# Limits. Tests change these through the module attributes, so code reads them at call time.
# ---------------------------------------------------------------------------

MAX_CSV_BYTES = 5 * 1024 * 1024
MAX_XLSX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 5000
MAX_SCAN_ROWS = 10_000
MAX_CSV_COLUMNS = 32
MAX_XLSX_COLUMNS = 160
MAX_CELL_LENGTH = 256
MAX_CELLS_VISITED = 1_000_000
MAX_ERRORS = 200
# How often the parse loops call the progress callback: every this many rows. The callback lets
# the caller enforce a time budget, because a parse cannot otherwise be interrupted.
PROGRESS_EVERY_ROWS = 200

VCPU_MIN, VCPU_MAX = 1, 1024
MEMORY_GB_MIN, MEMORY_GB_MAX = Decimal("0.25"), Decimal(24576)
STORAGE_GB_MIN, STORAGE_GB_MAX = Decimal(0), Decimal(1_000_000)
UTILISATION_MIN, UTILISATION_MAX = Decimal(0), Decimal(100)

VINFO_SHEET = "vInfo"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK"

_FORMULA_PREFIX = "=+-@\t\r"
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_NUMBER = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,6})?", re.ASCII)

CSV_COLUMNS = (
    "name",
    "os",
    "vcpu",
    "memory_gb",
    "storage_gb",
    "cpu_utilisation_pct",
    "memory_utilisation_pct",
    "environment",
)

_MESSAGES = {
    "invalid_input": "The upload was not provided as bytes.",
    "empty_file": "The file is empty.",
    "file_too_large": "The file is larger than the maximum allowed size.",
    "invalid_encoding": "The file is not valid UTF-8 text.",
    "malformed_csv": "The file could not be read as CSV.",
    "no_data_rows": "The file has a header but no data rows.",
    "too_many_rows": "The file has more rows than the maximum allowed.",
    "too_many_columns": "The file has more columns than the maximum allowed.",
    "too_many_cells": "The file is too large to process.",
    "duplicate_columns": "A required column appears more than once.",
    "not_an_xlsx": "The file is not a valid .xlsx workbook.",
    "unsupported_format": "This file format is not supported. Export the inventory as .xlsx.",
    "sheet_not_found": f'The workbook has no sheet named "{VINFO_SHEET}".',
    "formulas_not_allowed": "The workbook contains formulas, which are not allowed.",
    "unsafe_configuration": "The server is not configured to read workbooks safely.",
    "unreadable_file": "The file could not be read.",
    "unsafe_xml": "The workbook contains unsafe XML.",
    "forbidden_part": (
        "The workbook contains content that is not allowed (macros, links or embedded files)."
    ),
    "archive_too_large": "The workbook expands to more data than the maximum allowed.",
    "suspicious_compression_ratio": "The workbook is compressed in a suspicious way.",
    "too_many_members": "The workbook archive has too many parts.",
    "encrypted_member": "The workbook is encrypted or password protected.",
    "unsafe_member_name": "The workbook archive contains an unsafe part name.",
    "duplicate_members": "The workbook archive contains duplicate parts.",
}

_ROW_MESSAGES = {
    "missing_value": "A required value is missing.",
    "invalid_number": "The value is not a valid number.",
    "out_of_range": "The value is outside the allowed range.",
    "cell_too_long": "The value is longer than the maximum allowed.",
    "formula_like": "Text may not start with = + - @ or a tab or carriage return.",
    "control_characters": "The value contains control or invisible characters.",
    "invalid_text": "The value is not valid text.",
    "invalid_environment": "The environment is not one of the recognised names.",
    "wrong_cell_count": "The row does not have the same number of cells as the header.",
}


class Environment(StrEnum):
    PRODUCTION = "production"
    STAGING = "staging"
    DEVELOPMENT = "development"
    TEST = "test"
    DR = "dr"
    UNSPECIFIED = "unspecified"


_ENVIRONMENTS = {
    "prod": Environment.PRODUCTION,
    "production": Environment.PRODUCTION,
    "stage": Environment.STAGING,
    "staging": Environment.STAGING,
    "uat": Environment.STAGING,
    "preprod": Environment.STAGING,
    "pre-prod": Environment.STAGING,
    "dev": Environment.DEVELOPMENT,
    "development": Environment.DEVELOPMENT,
    "test": Environment.TEST,
    "testing": Environment.TEST,
    "qa": Environment.TEST,
    "dr": Environment.DR,
    "disaster recovery": Environment.DR,
}


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Server:
    name: str
    os: str
    vcpu: int
    memory_gb: float
    storage_gb: float
    cpu_utilisation_pct: float | None
    memory_utilisation_pct: float | None
    environment: Environment


@dataclass(frozen=True, slots=True)
class RowError:
    row: int
    column: str | None
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class FileError:
    code: str
    message: str
    missing_columns: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ParseResult:
    servers: tuple[Server, ...] = ()
    errors: tuple[RowError, ...] = ()
    rows_read: int = 0
    skipped_rows: int = 0
    cells_visited: int = 0
    file_error: FileError | None = None
    errors_truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.file_error is None and not self.errors


def _file_error(
    code: str,
    *,
    message: str | None = None,
    missing: Sequence[str] = (),
    cells_visited: int = 0,
    rows_read: int = 0,
    skipped_rows: int = 0,
) -> ParseResult:
    return ParseResult(
        servers=(),
        errors=(),
        rows_read=rows_read,
        skipped_rows=skipped_rows,
        cells_visited=cells_visited,
        file_error=FileError(code, message or _MESSAGES[code], tuple(missing)),
    )


@dataclass(slots=True)
class _Collector:
    errors: list[RowError] = field(default_factory=list)
    truncated: bool = False

    def add(self, row: int, column: str | None, code: str) -> None:
        if len(self.errors) >= MAX_ERRORS:
            self.truncated = True
            return
        self.errors.append(RowError(row, column, code, _ROW_MESSAGES[code]))


# ---------------------------------------------------------------------------
# Cell validation shared by both parsers
# ---------------------------------------------------------------------------


class _BadCellError(Exception):
    """Internal: a cell failed validation. Carries only a code, never the value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _text(value: object) -> str:
    """Validate a text cell and return it NFC-normalised and trimmed."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _BadCellError("invalid_text")
    if len(value) > MAX_CELL_LENGTH:
        raise _BadCellError("cell_too_long")
    first = value[:1]
    lead = value.lstrip()[:1]
    if (first and first in _FORMULA_PREFIX) or (lead and lead in "=+-@"):
        raise _BadCellError("formula_like")
    if any(unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in value):
        raise _BadCellError("control_characters")
    return unicodedata.normalize("NFC", value).strip()


def _decimal(value: object) -> Decimal:
    """Strictly parse a non-negative plain decimal from text or a spreadsheet number."""
    if isinstance(value, bool):
        raise _BadCellError("invalid_number")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _BadCellError("invalid_number")
        return Decimal(repr(value))
    if isinstance(value, str):
        if len(value) > MAX_CELL_LENGTH:
            raise _BadCellError("cell_too_long")
        text = value.strip(" ")
        if not _NUMBER.fullmatch(text):
            raise _BadCellError("invalid_number")
        return Decimal(text)
    raise _BadCellError("invalid_number")


def _in_range(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    if value < low or value > high:
        raise _BadCellError("out_of_range")
    return value


def _required_decimal(
    value: object, low: Decimal, high: Decimal, divisor: Decimal = Decimal(1)
) -> Decimal:
    if _is_blank(value):
        raise _BadCellError("missing_value")
    return _in_range(_decimal(value) / divisor, low, high)


def _optional_utilisation(value: object) -> float | None:
    if _is_blank(value):
        return None
    return float(_in_range(_decimal(value), UTILISATION_MIN, UTILISATION_MAX))


def _vcpu(value: object) -> int:
    if _is_blank(value):
        raise _BadCellError("missing_value")
    number = _decimal(value)
    if number != number.to_integral_value():
        raise _BadCellError("invalid_number")
    return int(_in_range(number, Decimal(VCPU_MIN), Decimal(VCPU_MAX)))


def _environment(value: object) -> Environment:
    text = _text(value)
    if not text:
        return Environment.UNSPECIFIED
    try:
        return _ENVIRONMENTS[" ".join(text.casefold().split())]
    except KeyError:
        raise _BadCellError("invalid_environment") from None


def _normalise_header(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace(" ", " ").casefold().split())


def _collect(
    row_number: int,
    collector: _Collector,
    checks: Sequence[tuple[Any, ...]],
) -> dict[str, Any] | None:
    """Run each (column, function, *arguments) check. Returns the values, or None if any failed."""
    values: dict[str, Any] = {}
    failed = False
    for column, check, *arguments in checks:
        try:
            values[column] = check(*arguments)
        except _BadCellError as bad:
            collector.add(row_number, column, bad.code)
            failed = True
    return None if failed else values


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def parse_csv(data: object, *, on_progress: Callable[[], None] | None = None) -> ParseResult:
    """Parse the CSV inventory template. Never raises on bad input.

    `on_progress` is called after every PROGRESS_EVERY_ROWS rows. Whatever it raises is raised
    from here unchanged, so a caller can use it to stop a parse that has run out of time.
    """
    try:
        return _parse_csv(data, on_progress)
    except _ParseInterruptedError as stop:
        raise stop.original from None
    except Exception:  # noqa: BLE001 - the contract is that bad input never raises
        return _file_error("unreadable_file")


class _ParseInterruptedError(Exception):
    """Internal: the progress callback raised. Carries the original so it is not swallowed."""

    def __init__(self, original: BaseException) -> None:
        super().__init__("interrupted")
        self.original = original


def _tick(on_progress: Callable[[], None] | None) -> None:
    if on_progress is None:
        return
    try:
        on_progress()
    except BaseException as error:  # noqa: BLE001 - re-raised unchanged by the public parsers
        raise _ParseInterruptedError(error) from None


def _bytes_input(data: object) -> bytes | None:
    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray | memoryview):
        return bytes(data)
    return None


def _parse_csv(raw: object, on_progress: Callable[[], None] | None) -> ParseResult:
    data = _bytes_input(raw)
    if data is None:
        return _file_error("invalid_input")
    if not data.strip():
        return _file_error("empty_file")
    if len(data) > MAX_CSV_BYTES:
        return _file_error("file_too_large")
    if b"\x00" in data:
        return _file_error("invalid_encoding")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _file_error("invalid_encoding")

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    collector = _Collector()
    servers: list[Server] = []
    header: list[str] | None = None
    positions: dict[str, int] = {}
    visited = rows_read = skipped = non_blank = 0

    try:
        for record_number, cells in enumerate(reader, start=1):
            if record_number % PROGRESS_EVERY_ROWS == 0:
                _tick(on_progress)
            if record_number > MAX_SCAN_ROWS + 1:
                return _file_error("too_many_rows", cells_visited=visited)
            visited += len(cells)
            if visited > MAX_CELLS_VISITED:
                return _file_error("too_many_cells", cells_visited=visited)

            if header is None:
                if all(_is_blank(c) for c in cells):
                    skipped += 1
                    continue
                if len(cells) > MAX_CSV_COLUMNS:
                    return _file_error("too_many_columns", cells_visited=visited)
                header = [_normalise_header(c) for c in cells]
                missing = [c for c in CSV_COLUMNS if c not in header]
                if missing:
                    return _file_error(
                        "missing_required_columns",
                        message="Required columns are missing: " + ", ".join(missing) + ".",
                        missing=missing,
                        cells_visited=visited,
                    )
                if any(header.count(c) > 1 for c in CSV_COLUMNS):
                    return _file_error("duplicate_columns", cells_visited=visited)
                positions = {c: header.index(c) for c in CSV_COLUMNS}
                continue

            if all(_is_blank(c) for c in cells):
                skipped += 1
                continue
            non_blank += 1
            if non_blank > MAX_ROWS:
                return _file_error("too_many_rows", cells_visited=visited)
            rows_read += 1

            if len(cells) != len(header):
                collector.add(record_number, None, "wrong_cell_count")
                continue

            row_cells = cells
            column_index = positions

            def cell(
                column: str, source: list[str] = row_cells, index: dict[str, int] = column_index
            ) -> str:
                return source[index[column]]

            values = _collect(
                record_number,
                collector,
                [
                    ("name", _required_text, cell("name")),
                    ("os", _text, cell("os")),
                    ("vcpu", _vcpu, cell("vcpu")),
                    (
                        "memory_gb",
                        _required_decimal,
                        cell("memory_gb"),
                        MEMORY_GB_MIN,
                        MEMORY_GB_MAX,
                    ),
                    (
                        "storage_gb",
                        _required_decimal,
                        cell("storage_gb"),
                        STORAGE_GB_MIN,
                        STORAGE_GB_MAX,
                    ),
                    ("cpu_utilisation_pct", _optional_utilisation, cell("cpu_utilisation_pct")),
                    (
                        "memory_utilisation_pct",
                        _optional_utilisation,
                        cell("memory_utilisation_pct"),
                    ),
                    ("environment", _environment, cell("environment")),
                ],
            )
            if values is not None:
                servers.append(
                    Server(
                        name=values["name"],
                        os=values["os"],
                        vcpu=values["vcpu"],
                        memory_gb=float(values["memory_gb"]),
                        storage_gb=float(values["storage_gb"]),
                        cpu_utilisation_pct=values["cpu_utilisation_pct"],
                        memory_utilisation_pct=values["memory_utilisation_pct"],
                        environment=values["environment"],
                    )
                )
    except csv.Error:
        return _file_error("malformed_csv", cells_visited=visited)

    if header is None:
        return _file_error("empty_file", cells_visited=visited)
    if rows_read == 0:
        return _file_error("no_data_rows", cells_visited=visited, skipped_rows=skipped)
    return ParseResult(
        servers=tuple(servers),
        errors=tuple(collector.errors),
        rows_read=rows_read,
        skipped_rows=skipped,
        cells_visited=visited,
        errors_truncated=collector.truncated,
    )


def _required_text(value: object) -> str:
    text = _text(value)
    if not text:
        raise _BadCellError("missing_value")
    return text


# ---------------------------------------------------------------------------
# RVTools column configuration (data driven)
# ---------------------------------------------------------------------------

_KNOWN_FIELDS = ("name", "vcpu", "memory", "storage", "os", "template")
_CORE_FIELDS = ("name", "vcpu", "memory", "storage", "os")
_FIELD_KEYS = {"required", "aliases", "divisor"}


class ColumnConfigError(ValueError):
    """The RVTools column definition is malformed. A configuration error, not user input."""


@dataclass(frozen=True, slots=True)
class FieldSpec:
    required: bool
    aliases: tuple[str, ...]
    divisor: Decimal = Decimal(1)


@dataclass(frozen=True, slots=True)
class RvToolsColumns:
    fields: Mapping[str, FieldSpec]

    @property
    def required_fields(self) -> tuple[str, ...]:
        return tuple(name for name, spec in self.fields.items() if spec.required)

    def aliases_for(self, name: str) -> tuple[str, ...]:
        return self.fields[name].aliases

    @classmethod
    def from_mapping(cls, mapping: object) -> RvToolsColumns:
        if not isinstance(mapping, Mapping) or mapping.get("version") != 1:
            raise ColumnConfigError("unsupported column definition")
        raw_fields = mapping.get("fields")
        if not isinstance(raw_fields, Mapping) or set(mapping) != {"version", "fields"}:
            raise ColumnConfigError("fields are missing")
        if not set(_CORE_FIELDS) <= set(raw_fields) or not set(raw_fields) <= set(_KNOWN_FIELDS):
            raise ColumnConfigError("unexpected or missing fields")

        fields: dict[str, FieldSpec] = {}
        seen_aliases: set[str] = set()
        for name in _KNOWN_FIELDS:
            if name not in raw_fields:
                continue
            raw = raw_fields[name]
            if not isinstance(raw, Mapping) or not set(raw) <= _FIELD_KEYS:
                raise ColumnConfigError("invalid field definition")
            required = raw.get("required")
            aliases = raw.get("aliases")
            if not isinstance(required, bool):
                raise ColumnConfigError("required must be true or false")
            if not isinstance(aliases, list) or not aliases:
                raise ColumnConfigError("aliases must be a non-empty list")
            cleaned: list[str] = []
            for alias in aliases:
                normalised = _normalise_header(alias)
                if not normalised or normalised in seen_aliases:
                    raise ColumnConfigError("aliases must be non-empty and unique")
                seen_aliases.add(normalised)
                cleaned.append(alias.strip())
            divisor = raw.get("divisor", 1)
            if isinstance(divisor, bool) or not isinstance(divisor, int | float) or divisor <= 0:
                raise ColumnConfigError("divisor must be a positive number")
            fields[name] = FieldSpec(required, tuple(cleaned), Decimal(str(divisor)))
        return cls(fields)


@cache
def load_rvtools_columns() -> RvToolsColumns:
    """The packaged alias list (rvtools_columns.json)."""
    text = resources.files("migrateiq.core").joinpath("rvtools_columns.json").read_text("utf-8")
    return RvToolsColumns.from_mapping(json.loads(text))


# ---------------------------------------------------------------------------
# RVTools xlsx
# ---------------------------------------------------------------------------


def parse_rvtools_xlsx(
    data: object,
    *,
    columns: RvToolsColumns | None = None,
    on_progress: Callable[[], None] | None = None,
) -> ParseResult:
    """Parse the vInfo sheet of an RVTools .xlsx export. Never raises on bad input.

    `on_progress` is called once after the archive safety scan and then after every
    PROGRESS_EVERY_ROWS rows of the sheet (the loop also walks the blank rows openpyxl pads up
    to the row limit). Whatever it raises is raised from here unchanged.
    """
    try:
        return _parse_xlsx(data, columns or load_rvtools_columns(), on_progress)
    except _ParseInterruptedError as stop:
        raise stop.original from None
    except Exception:  # noqa: BLE001 - the contract is that bad input never raises
        return _file_error("unreadable_file")


def _cell_value(cell: Any) -> Any:
    """The cell's value, with spreadsheet error cells mapped to a marker that no check accepts."""
    if getattr(cell, "data_type", None) == "e":
        return object()
    return cell.value


def _is_template(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value == 1
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "1", "yes"}
    return False


def _header_error(columns: RvToolsColumns, missing: list[str], visited: int) -> ParseResult:
    parts = [
        f"{name} (accepted headers: {', '.join(columns.aliases_for(name))})" for name in missing
    ]
    return _file_error(
        "missing_required_columns",
        message="Required columns not found: " + "; ".join(parts) + ".",
        missing=missing,
        cells_visited=visited,
    )


def _parse_xlsx(
    raw: object, columns: RvToolsColumns, on_progress: Callable[[], None] | None
) -> ParseResult:
    data = _bytes_input(raw)
    if data is None:
        return _file_error("invalid_input")
    if not data:
        return _file_error("empty_file")
    if len(data) > MAX_XLSX_BYTES:
        return _file_error("file_too_large")
    if data.startswith(OLE_MAGIC):
        return _file_error("unsupported_format")
    if not data.startswith(ZIP_MAGIC):
        return _file_error("not_an_xlsx")
    if not _xlsx_safety.xml_defence_active():
        return _file_error("unsafe_configuration")
    problem = _xlsx_safety.inspect_archive(data, max_row_number=MAX_SCAN_ROWS + 1)
    if problem is not None:
        return _file_error(problem)
    _tick(on_progress)

    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=False, keep_links=False
        )
    except Exception as error:  # noqa: BLE001 - openpyxl raises many types; classified below
        return _file_error(_xlsx_safety.classify_openpyxl_error(error))
    try:
        if VINFO_SHEET not in workbook.sheetnames:
            return _file_error("sheet_not_found")
        return _read_vinfo(workbook[VINFO_SHEET], columns, on_progress)
    except _ParseInterruptedError:
        raise
    except Exception as error:  # noqa: BLE001
        return _file_error(_xlsx_safety.classify_openpyxl_error(error))
    finally:
        workbook.close()


def _read_vinfo(
    sheet: Any, columns: RvToolsColumns, on_progress: Callable[[], None] | None
) -> ParseResult:
    header_rows = list(sheet.iter_rows(min_row=1, max_row=1, max_col=MAX_XLSX_COLUMNS + 1))
    header_cells = list(header_rows[0]) if header_rows else []
    for cell in header_cells:
        if getattr(cell, "data_type", None) == "f":
            return _file_error("formulas_not_allowed")
    header = [_normalise_header(_cell_value(cell)) for cell in header_cells]
    width = max((i + 1 for i, text in enumerate(header) if text), default=0)
    if width == 0:
        return _file_error("empty_file")
    if width > MAX_XLSX_COLUMNS:
        return _file_error("too_many_columns", cells_visited=width)
    header = header[:width]
    visited = width

    positions: dict[str, list[int]] = {}
    for name, spec in columns.fields.items():
        found: list[int] = []
        for alias in spec.aliases:
            normalised = _normalise_header(alias)
            if header.count(normalised) > 1:
                # Same as the CSV parser: an ambiguous header is rejected, never guessed.
                return _file_error("duplicate_columns", cells_visited=visited)
            if normalised in header:
                found.append(header.index(normalised))
        positions[name] = found
    missing = [name for name in columns.required_fields if not positions[name]]
    if missing:
        return _header_error(columns, missing, visited)

    # Only the columns in use are read: from the first to the last of them. openpyxl still has
    # to parse the XML in between, but it no longer builds cell objects for the columns outside
    # the window or for the ones inside it. Formulas were rejected at archive level, so cell
    # types are not needed and plain values are enough.
    used = [index for indexes in positions.values() for index in indexes]
    first_index = min(used)
    window_width = max(used) - first_index + 1

    def first_value(row: Sequence[Any], name: str) -> Any:
        for index in positions[name]:
            value = row[index - first_index]
            if not _is_blank(value):
                return value
        return None

    collector = _Collector()
    servers: list[Server] = []
    rows_read = skipped = non_blank = 0
    pending_blank_rows = pending_blank_cells = 0
    memory_div = columns.fields["memory"].divisor
    storage_div = columns.fields["storage"].divisor

    # An explicit row window means the declared <dimension> is never trusted. The archive scan has
    # already rejected any sheet with rows beyond this window. Blank rows are only counted once a
    # later row has content, so trailing padding does not distort the visit count.
    window = sheet.iter_rows(
        min_row=2,
        max_row=MAX_SCAN_ROWS + 1,
        min_col=first_index + 1,
        max_col=first_index + window_width,
        values_only=True,
    )
    for row_number, row in enumerate(window, start=2):
        if row_number % PROGRESS_EVERY_ROWS == 0:
            _tick(on_progress)
        if all(_is_blank(value) for value in row):
            pending_blank_rows += 1
            pending_blank_cells += width
            continue
        # The work bound counts every cell in the header's width, not just the window we read:
        # openpyxl has to parse the XML of all of them either way.
        visited += pending_blank_cells + width
        skipped += pending_blank_rows
        pending_blank_rows = pending_blank_cells = 0
        if visited > MAX_CELLS_VISITED:
            return _file_error("too_many_cells", cells_visited=visited)

        non_blank += 1
        if non_blank > MAX_ROWS:
            return _file_error("too_many_rows", cells_visited=visited)
        if "template" in positions and _is_template(first_value(row, "template")):
            skipped += 1
            continue
        rows_read += 1

        values = _collect(
            row_number,
            collector,
            [
                ("name", _required_text, first_value(row, "name")),
                ("os", _text, first_value(row, "os")),
                ("vcpu", _vcpu, first_value(row, "vcpu")),
                (
                    "memory",
                    _required_decimal,
                    first_value(row, "memory"),
                    MEMORY_GB_MIN,
                    MEMORY_GB_MAX,
                    memory_div,
                ),
                (
                    "storage",
                    _required_decimal,
                    first_value(row, "storage"),
                    STORAGE_GB_MIN,
                    STORAGE_GB_MAX,
                    storage_div,
                ),
            ],
        )
        if values is not None:
            servers.append(
                Server(
                    name=values["name"],
                    os=values["os"],
                    vcpu=values["vcpu"],
                    memory_gb=float(values["memory"]),
                    storage_gb=float(values["storage"]),
                    cpu_utilisation_pct=None,
                    memory_utilisation_pct=None,
                    environment=Environment.UNSPECIFIED,
                )
            )

    if rows_read == 0 and not collector.errors:
        return _file_error("no_data_rows", cells_visited=visited, skipped_rows=skipped)
    return ParseResult(
        servers=tuple(servers),
        errors=tuple(collector.errors),
        rows_read=rows_read,
        skipped_rows=skipped,
        cells_visited=visited,
        errors_truncated=collector.truncated,
    )


__all__ = [
    "MAX_CELLS_VISITED",
    "MAX_CELL_LENGTH",
    "MAX_ROWS",
    "ColumnConfigError",
    "Environment",
    "FileError",
    "ParseResult",
    "RowError",
    "RvToolsColumns",
    "Server",
    "load_rvtools_columns",
    "parse_csv",
    "parse_rvtools_xlsx",
]
