"""Server inventory models and parsers: the CSV template, RVTools xlsx exports and the RVTools
vInfo tab saved as CSV. docs/assessment-flow.md (Inventory formats) lists what is accepted.

Uploaded files are untrusted (CLAUDE.md rules 5 and 6). Both parsers:

* never raise on bad input; they return a ParseResult carrying per-row errors, or one file-level
  error and no servers;
* enforce hard limits on file size, rows, columns, cell length and total work (cells visited);
* reject formulas and text that starts with = + - @ tab or carriage return;
* never echo cell content in an error.

Row numbers are spreadsheet rows: the header is row 1.

xlsx workbooks: formulas are rejected before any cell is read, in any column of any sheet
(see _xlsx_safety). Only the vInfo sheet is read, and only its rows count against the row
limit. Only the columns from the first to the last one in use are read, as plain values. That
keeps our own work small but does not make a wide sheet cheap, because the XML of every cell
still has to be parsed, so the work bound (MAX_CELLS_VISITED) counts the full header width of
every row.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
import warnings
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from enum import StrEnum
from functools import cache, partial

# importlib.resources is in the standard library and the project requires Python >=3.12, so the
# Python 3.7 importlib2 compatibility rule does not apply.
from importlib import resources  # noqa: E501  # nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from typing import Any

from migrateiq.core import _xlsx_reader, _xlsx_safety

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
# vSphere allows a VM of 4 MiB, and appliances of 64 or 128 MiB are real. One of them must not
# reject an export, so vInfo has its own lower limit; the CSV template keeps 0.25 GB.
RVTOOLS_MEMORY_GB_MIN = Decimal(4) / 1024
STORAGE_GB_MIN, STORAGE_GB_MAX = Decimal(0), Decimal(1_000_000)
UTILISATION_MIN, UTILISATION_MAX = Decimal(0), Decimal(100)

VINFO_SHEET = "vInfo"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK"

_FORMULA_PREFIX = "=+-@\t\r"
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_NUMBER = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,6})?", re.ASCII)
# Semicolon-separated CSV is what Excel writes in locales whose decimal separator is a comma. In
# those locales a dot groups thousands, so a dot is refused there rather than guessed.
_NUMBER_DECIMAL_COMMA = re.compile(r"[0-9]{1,15}(?:,[0-9]{1,6})?", re.ASCII)
_WHOLE_NUMBER = re.compile(r"[0-9]{1,15}", re.ASCII)
CSV_DELIMITERS = (",", ";")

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


class UtilisationSource(StrEnum):
    """Where a server's utilisation figures came from, so sizing can weigh them."""

    NONE = "none"
    # Typed into the CSV template by the customer.
    DECLARED = "declared"
    # One point-in-time sample from RVTools' vCPU (Overall / Max MHz) and vMemory (Consumed /
    # Size MiB) tabs, not an average or a peak.
    RVTOOLS_SNAPSHOT = "rvtools_snapshot"


class SkipReason(StrEnum):
    """Why a vInfo row is not a server to migrate. Counted, and shown with the result."""

    TEMPLATE = "template"
    SRM_PLACEHOLDER = "srm_placeholder"
    CLUSTER_VM = "cluster_vm"
    UNREADABLE = "unreadable"


class PowerState(StrEnum):
    """A VM's power state as RVTools `Powerstate` reports it. CSV has no such column: unknown.

    Powered-off and suspended servers are left out of the estimate total (core/estimate.py);
    unknown counts as powered on.
    """

    ON = "on"
    OFF = "off"
    SUSPENDED = "suspended"
    UNKNOWN = "unknown"


_POWER_STATES = {
    "poweredon": PowerState.ON,
    "poweredoff": PowerState.OFF,
    "suspended": PowerState.SUSPENDED,
}


def _power_state(value: object) -> PowerState:
    if not isinstance(value, str):
        return PowerState.UNKNOWN
    return _POWER_STATES.get(value.strip().casefold(), PowerState.UNKNOWN)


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
    # Space the guest actually uses (vInfo "In Use MiB"), when the export has it. Exposed for the
    # sizing worker; storage_gb stays the costing basis.
    storage_in_use_gb: float | None = None
    utilisation_source: UtilisationSource = UtilisationSource.NONE
    power_state: PowerState = PowerState.UNKNOWN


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
    # Servers that received utilisation from the vCPU or vMemory tab.
    utilisation_matched: int = 0
    # vInfo rows left out on purpose, by reason. Blank rows are only in skipped_rows.
    skipped_by_reason: Mapping[SkipReason, int] = field(default_factory=dict)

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


def _decimal(value: object, decimal_comma: bool = False) -> Decimal:
    """Strictly parse a non-negative plain decimal from text or a spreadsheet number.

    Text uses a dot as the decimal separator, or with `decimal_comma` a comma and never a dot.
    Grouping separators are never accepted. A negative spreadsheet number, -0.0 included, is
    "out_of_range" (text cannot carry a sign: the pattern has none).
    """
    if isinstance(value, bool):
        raise _BadCellError("invalid_number")
    if isinstance(value, int):
        if value < 0:
            raise _BadCellError("out_of_range")
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _BadCellError("invalid_number")
        if math.copysign(1.0, value) < 0:
            raise _BadCellError("out_of_range")
        return Decimal(repr(value))
    if isinstance(value, str):
        if len(value) > MAX_CELL_LENGTH:
            raise _BadCellError("cell_too_long")
        text = value.strip(" ")
        if decimal_comma:
            if not _NUMBER_DECIMAL_COMMA.fullmatch(text):
                raise _BadCellError("invalid_number")
            return Decimal(text.replace(",", "."))
        if not _NUMBER.fullmatch(text):
            raise _BadCellError("invalid_number")
        return Decimal(text)
    raise _BadCellError("invalid_number")


def _in_range(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    if value < low or value > high:
        raise _BadCellError("out_of_range")
    return value


def _required_decimal(
    value: object,
    low: Decimal,
    high: Decimal,
    divisor: Decimal = Decimal(1),
    *,
    decimal_comma: bool = False,
) -> Decimal:
    if _is_blank(value):
        raise _BadCellError("missing_value")
    return _in_range(_decimal(value, decimal_comma) / divisor, low, high)


def _optional_utilisation(value: object, *, decimal_comma: bool = False) -> float | None:
    if _is_blank(value):
        return None
    return float(_in_range(_decimal(value, decimal_comma), UTILISATION_MIN, UTILISATION_MAX))


def _vcpu(value: object, *, decimal_comma: bool = False) -> int:
    if _is_blank(value):
        raise _BadCellError("missing_value")
    number = _decimal(value, decimal_comma)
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


def parse_csv(
    data: object,
    *,
    columns: RvToolsColumns | None = None,
    on_progress: Callable[[], None] | None = None,
) -> ParseResult:
    """Parse a CSV inventory. Never raises on bad input.

    Two layouts are accepted, told apart by the header row:

    * the MigrateIQ template (CSV_COLUMNS, at most MAX_CSV_COLUMNS columns);
    * the RVTools vInfo tab saved as CSV, read with the same column aliases, units and skip rules
      as the workbook (at most MAX_XLSX_COLUMNS columns).

    The delimiter is a comma, or a semicolon when only a semicolon makes the header recognisable
    (Excel in locales with a decimal comma). In a semicolon file numbers use a decimal comma.

    `on_progress` is called after every PROGRESS_EVERY_ROWS rows. Whatever it raises is raised
    from here unchanged, so a caller can use it to stop a parse that has run out of time.
    """
    try:
        return _parse_csv(data, columns or load_rvtools_columns(), on_progress)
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


_TEMPLATE = "template"
_RVTOOLS = "rvtools"


def _csv_layout(header: Sequence[str], columns: RvToolsColumns) -> str | None:
    """Which layout a normalised header row is: the template, RVTools vInfo, or neither."""
    if all(column in header for column in CSV_COLUMNS):
        return _TEMPLATE
    names = {_normalise_header(alias) for alias in columns.aliases_for("name")}
    if names.intersection(header):
        return _RVTOOLS
    return None


def _detect_delimiter(text: str, columns: RvToolsColumns) -> str:
    """A semicolon only when the first non-blank line is a recognised header with it and is not
    one with a comma. Anything else, including a line that is not valid CSV, stays a comma."""
    for line_number, line in enumerate(io.StringIO(text, newline=""), start=1):
        if line_number > MAX_SCAN_ROWS + 1:
            break
        if not line.strip(' \t\r\n,;"'):
            continue
        layouts: dict[str, str | None] = {}
        for delimiter in CSV_DELIMITERS:
            try:
                cells = next(csv.reader([line], delimiter=delimiter, strict=True), [])
            except csv.Error:
                cells = []
            layouts[delimiter] = _csv_layout([_normalise_header(c) for c in cells], columns)
        if layouts[","] is None and layouts[";"] is not None:
            return ";"
        break
    return ","


def _parse_csv(
    raw: object, columns: RvToolsColumns, on_progress: Callable[[], None] | None
) -> ParseResult:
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

    delimiter = _detect_delimiter(text, columns)
    decimal_comma = delimiter == ";"
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    collector = _Collector()
    servers: list[Server] = []
    header: list[str] | None = None
    layout: str | None = None
    positions: dict[str, int] = {}
    rv_positions: dict[str, list[int]] = {}
    visited = rows_read = skipped = non_blank = 0
    reasons: Counter[SkipReason] = Counter()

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
                if len(cells) > MAX_XLSX_COLUMNS:
                    return _file_error("too_many_columns", cells_visited=visited)
                header = [_normalise_header(c) for c in cells]
                layout = _csv_layout(header, columns)
                if layout == _RVTOOLS:
                    found = _rvtools_positions(header, columns)
                    if found is None:
                        return _file_error("duplicate_columns", cells_visited=visited)
                    missing = [n for n in columns.required_fields if not found[n]]
                    if missing:
                        return _header_error(columns, missing, visited)
                    rv_positions = found
                    continue
                if len(cells) > MAX_CSV_COLUMNS:
                    return _file_error("too_many_columns", cells_visited=visited)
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

            if layout == _RVTOOLS:
                if len(cells) != len(header):
                    rows_read += 1
                    collector.add(record_number, None, "wrong_cell_count")
                    continue
                row_cells = cells

                def rv_value(
                    name: str,
                    source: list[str] = row_cells,
                    index: dict[str, list[int]] = rv_positions,
                ) -> Any:
                    return _first_value(source, index[name])

                reason = _skip_reason(rv_positions, rv_value)
                if reason is not None:
                    skipped += 1
                    reasons[reason] += 1
                    continue
                rows_read += 1
                server = _rvtools_server(
                    record_number,
                    collector,
                    columns,
                    rv_value,
                    decimal_comma=decimal_comma,
                    whole_numbers=True,
                )
                if server is not None:
                    servers.append(server)
                continue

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

            vcpu = partial(_vcpu, decimal_comma=decimal_comma)
            amount = partial(_required_decimal, decimal_comma=decimal_comma)
            utilisation = partial(_optional_utilisation, decimal_comma=decimal_comma)
            values = _collect(
                record_number,
                collector,
                [
                    ("name", _required_text, cell("name")),
                    ("os", _text, cell("os")),
                    ("vcpu", vcpu, cell("vcpu")),
                    ("memory_gb", amount, cell("memory_gb"), MEMORY_GB_MIN, MEMORY_GB_MAX),
                    ("storage_gb", amount, cell("storage_gb"), STORAGE_GB_MIN, STORAGE_GB_MAX),
                    ("cpu_utilisation_pct", utilisation, cell("cpu_utilisation_pct")),
                    ("memory_utilisation_pct", utilisation, cell("memory_utilisation_pct")),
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
                        utilisation_source=(
                            UtilisationSource.NONE
                            if values["cpu_utilisation_pct"] is None
                            and values["memory_utilisation_pct"] is None
                            else UtilisationSource.DECLARED
                        ),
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
        skipped_by_reason=dict(reasons),
    )


def _required_text(value: object) -> str:
    text = _text(value)
    if not text:
        raise _BadCellError("missing_value")
    return text


# ---------------------------------------------------------------------------
# RVTools column configuration (data driven)
# ---------------------------------------------------------------------------

_KNOWN_FIELDS = (
    "name",
    "vcpu",
    "memory",
    "storage",
    "storage_in_use",
    "os",
    "template",
    "srm_placeholder",
    "powerstate",
    "connection_state",
    "vm_id",
    "sdk_uuid",
)
_CORE_FIELDS = ("name", "vcpu", "memory", "storage", "os")
# Rows flagged in these columns are not workloads: a template is an image, and an SRM placeholder
# is the recovery site's stand-in for a VM that is already in the protected site's inventory.
_SKIP_FLAGS = (
    ("template", SkipReason.TEMPLATE),
    ("srm_placeholder", SkipReason.SRM_PLACEHOLDER),
)
# The agent VMs vSphere creates and manages in every cluster (vSphere 7.0 U1 and later). The whole
# name must match, so a customer's own "vCLS-app" is kept.
_CLUSTER_VM_NAME = re.compile(
    r"vCLS(?: \([0-9]{1,6}\)|-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})",
    re.ASCII | re.IGNORECASE,
)
# vCenter's states for an entry whose files it can no longer read. "disconnected" is not one of
# them: that is a host out of reach, and its VMs still exist.
_UNREADABLE_STATES = frozenset({"inaccessible", "orphaned", "invalid"})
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


def _is_flag_set(value: object) -> bool:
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


def _rvtools_positions(
    header: Sequence[str], columns: RvToolsColumns
) -> dict[str, list[int]] | None:
    """Column indexes of each field, in alias order, or None if an alias appears twice.

    Same as the template: an ambiguous header is rejected, never guessed. Different aliases of
    one field are a fallback chain, read per row in the order the column definition lists them.
    """
    positions: dict[str, list[int]] = {}
    for name, spec in columns.fields.items():
        found: list[int] = []
        for alias in spec.aliases:
            normalised = _normalise_header(alias)
            if header.count(normalised) > 1:
                return None
            if normalised in header:
                found.append(header.index(normalised))
        positions[name] = found
    return positions


def _first_value(row: Sequence[Any], indexes: Sequence[int], offset: int = 0) -> Any:
    for index in indexes:
        value = row[index - offset]
        if not _is_blank(value):
            return value
    return None


def _no_size(value: object) -> bool:
    if isinstance(value, str):
        return value.strip() in {"", "0"}
    return value is None or (isinstance(value, int | float) and value == 0)


def _skip_reason(
    positions: Mapping[str, list[int]], value_of: Callable[[str], Any]
) -> SkipReason | None:
    """Why this vInfo row is not a server to migrate, or None to read it.

    An unreadable entry is left out only when vCenter says so and its CPU count or memory is
    missing or zero, or its disk size is missing (zero is a legal diskless VM). With all of them
    present it is read, and without that state it is a row error.
    """
    for name, reason in _SKIP_FLAGS:
        if positions.get(name) and _is_flag_set(value_of(name)):
            return reason
    vm_name = value_of("name")
    if (
        isinstance(vm_name, str)
        and len(vm_name) <= MAX_CELL_LENGTH
        and _CLUSTER_VM_NAME.fullmatch(vm_name.strip())
    ):
        return SkipReason.CLUSTER_VM
    state = value_of("connection_state") if positions.get("connection_state") else None
    if (
        isinstance(state, str)
        and state.strip().casefold() in _UNREADABLE_STATES
        and (
            _no_size(value_of("vcpu"))
            or _no_size(value_of("memory"))
            or _is_blank(value_of("storage"))
        )
    ):
        return SkipReason.UNREADABLE
    return None


def _whole_text(value: object) -> None:
    """Text in a count or MiB column must be a plain whole number."""
    if isinstance(value, str) and not _is_blank(value):
        if len(value) > MAX_CELL_LENGTH:
            raise _BadCellError("cell_too_long")
        if not _WHOLE_NUMBER.fullmatch(value.strip(" ")):
            raise _BadCellError("invalid_number")


def _rvtools_server(
    row_number: int,
    collector: _Collector,
    columns: RvToolsColumns,
    value_of: Callable[[str], Any],
    *,
    decimal_comma: bool = False,
    whole_numbers: bool = False,
) -> Server | None:
    """One vInfo row as a Server, or None after recording its errors. Shared by xlsx and CSV.

    With `whole_numbers` (a vInfo CSV), text in the vCPU column and in every field the column
    definition converts (a divisor other than 1, i.e. counted in MiB or MB) must be a whole
    number: RVTools writes them that way, so "102,400" is a row error and never 102.4. A field
    already in GB keeps its decimals.
    """

    def amount(value: object, low: Decimal, high: Decimal, divisor: Decimal) -> Decimal:
        if whole_numbers and divisor != 1:
            _whole_text(value)
        return _required_decimal(value, low, high, divisor, decimal_comma=decimal_comma)

    def vcpu(value: object) -> int:
        if whole_numbers:
            _whole_text(value)
        return _vcpu(value, decimal_comma=decimal_comma)

    values = _collect(
        row_number,
        collector,
        [
            ("name", _required_text, value_of("name")),
            ("os", _text, value_of("os")),
            ("vcpu", vcpu, value_of("vcpu")),
            (
                "memory",
                amount,
                value_of("memory"),
                RVTOOLS_MEMORY_GB_MIN,
                MEMORY_GB_MAX,
                columns.fields["memory"].divisor,
            ),
            (
                "storage",
                amount,
                value_of("storage"),
                STORAGE_GB_MIN,
                STORAGE_GB_MAX,
                columns.fields["storage"].divisor,
            ),
        ],
    )
    if values is None:
        return None
    in_use: float | None = None
    if "storage_in_use" in columns.fields:
        try:
            in_use = float(
                amount(
                    value_of("storage_in_use"),
                    STORAGE_GB_MIN,
                    STORAGE_GB_MAX,
                    columns.fields["storage_in_use"].divisor,
                )
            )
        except _BadCellError:
            in_use = None  # optional and not costed: unknown, never a row error
    return Server(
        name=values["name"],
        os=values["os"],
        vcpu=values["vcpu"],
        memory_gb=float(values["memory"]),
        storage_gb=float(values["storage"]),
        cpu_utilisation_pct=None,
        memory_utilisation_pct=None,
        environment=Environment.UNSPECIFIED,
        storage_in_use_gb=in_use,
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
    problem = _xlsx_safety.inspect_archive(data)
    if problem is not None:
        return _file_error(problem)
    _tick(on_progress)

    with warnings.catch_warnings():
        # openpyxl warns about single cells, with their value, and that would reach the logs.
        warnings.simplefilter("ignore")
        return _read_workbook(data, columns, on_progress)


def _read_workbook(
    data: bytes, columns: RvToolsColumns, on_progress: Callable[[], None] | None
) -> ParseResult:
    try:
        workbook = _xlsx_reader.open_workbook(
            data, (VINFO_SHEET, VCPU_SHEET, VMEMORY_SHEET), partial(_tick, on_progress)
        )
    except _ParseInterruptedError:
        raise
    except Exception as error:  # noqa: BLE001 - openpyxl raises many types; classified below
        return _file_error(_xlsx_safety.classify_openpyxl_error(error))
    try:
        if VINFO_SHEET not in workbook.sheetnames:
            return _file_error("sheet_not_found")
        sheet = workbook[VINFO_SHEET]
        # The row limit binds only the sheet we read: the other tabs of a full RVTools export
        # (vPartition, vDisk, vNetwork, vFileInfo) can legitimately be longer. The part name is
        # the one openpyxl resolved for this sheet (a private attribute of the pinned openpyxl;
        # if it is ever missing, the parse fails closed).
        part = getattr(sheet, "_worksheet_path", None)
        if not isinstance(part, str) or not _xlsx_safety.is_scanned_worksheet(part):
            return _file_error("unreadable_file")
        problem = _xlsx_safety.scan_worksheet_rows(data, part, MAX_SCAN_ROWS + 1)
        if problem is not None:
            return _file_error(problem)
        result, joins = _read_vinfo(sheet, columns, on_progress)
        if result.file_error is not None or not result.servers:
            return result
        return _with_utilisation(data, workbook, result, joins, on_progress)
    except _ParseInterruptedError:
        raise
    except Exception as error:  # noqa: BLE001
        return _file_error(_xlsx_safety.classify_openpyxl_error(error))
    finally:
        workbook.close()


@dataclass(frozen=True, slots=True)
class _JoinKeys:
    """How one parsed vInfo server can be found in the vCPU and vMemory tabs."""

    name: str | None
    vm_id: str | None
    sdk_uuid: str | None
    powered_on: bool


@dataclass(frozen=True, slots=True)
class _VinfoJoins:
    keys: tuple[_JoinKeys, ...]
    name_counts: Mapping[str, int]
    # Every vInfo row's (VM ID, VI SDK UUID) and bare VM ID, counted like name_counts.
    id_counts: Mapping[tuple[str, str], int]
    bare_id_counts: Mapping[str, int]
    has_vm_id: bool
    has_sdk_uuid: bool
    has_powerstate: bool


_NO_JOINS = _VinfoJoins((), {}, {}, {}, False, False, False)


def _key_text(value: object) -> str | None:
    """A join key: validated text or None. Never raises and never fails a row.

    A number cell reads as its plain text (1234 and 1234.0 as "1234"), so a numeric cell and a
    text cell with the same digits are the same key: counted together, and ambiguous together.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        value = str(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        value = str(int(value)) if value.is_integer() else repr(value)
    try:
        text = _text(value) if isinstance(value, str) else None
    except _BadCellError:
        return None
    return text or None


def _read_vinfo(
    sheet: Any, columns: RvToolsColumns, on_progress: Callable[[], None] | None
) -> tuple[ParseResult, _VinfoJoins]:
    header_rows = list(sheet.iter_rows(min_row=1, max_row=1, max_col=MAX_XLSX_COLUMNS + 1))
    header_cells = list(header_rows[0]) if header_rows else []
    for cell in header_cells:
        if getattr(cell, "data_type", None) == "f":
            return _no_joins(_file_error("formulas_not_allowed"))
    header = [_normalise_header(_cell_value(cell)) for cell in header_cells]
    width = max((i + 1 for i, text in enumerate(header) if text), default=0)
    if width == 0:
        return _no_joins(_file_error("empty_file"))
    if width > MAX_XLSX_COLUMNS:
        return _no_joins(_file_error("too_many_columns", cells_visited=width))
    header = header[:width]
    visited = width

    positions = _rvtools_positions(header, columns)
    if positions is None:
        return _no_joins(_file_error("duplicate_columns", cells_visited=visited))
    missing = [name for name in columns.required_fields if not positions[name]]
    if missing:
        return _no_joins(_header_error(columns, missing, visited))

    # Only the columns in use are read: from the first to the last of them. openpyxl still has
    # to parse the XML in between, but it no longer builds cell objects for the columns outside
    # the window or for the ones inside it. Formulas were rejected at archive level, so cell
    # types are not needed and plain values are enough.
    used = [index for indexes in positions.values() for index in indexes]
    first_index = min(used)
    window_width = max(used) - first_index + 1

    collector = _Collector()
    servers: list[Server] = []
    keys: list[_JoinKeys] = []
    name_counts: Counter[str] = Counter()
    id_counts: Counter[tuple[str, str]] = Counter()
    bare_id_counts: Counter[str] = Counter()
    reasons: Counter[SkipReason] = Counter()
    rows_read = skipped = non_blank = 0
    pending_blank_rows = pending_blank_cells = 0

    # An explicit row window means the declared <dimension> is never trusted. It reaches one row
    # past the limit: openpyxl yields that row (real or padding) only if the sheet has a row at or
    # beyond it, so reaching it means the sheet is too long. This repeats the archive-level row
    # scan from inside the reader. Blank rows are only counted once a later row has content, so
    # trailing padding does not distort the visit count.
    window = sheet.iter_rows(
        min_row=2,
        max_row=MAX_SCAN_ROWS + 2,
        min_col=first_index + 1,
        max_col=first_index + window_width,
        values_only=True,
    )
    for row_number, row in enumerate(window, start=2):
        if row_number > MAX_SCAN_ROWS + 1:
            return _no_joins(_file_error("too_many_rows", cells_visited=visited))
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
            return _no_joins(_file_error("too_many_cells", cells_visited=visited))

        non_blank += 1
        if non_blank > MAX_ROWS:
            return _no_joins(_file_error("too_many_rows", cells_visited=visited))

        def value_of(name: str, source: Sequence[Any] = row) -> Any:
            return _first_value(source, positions[name], first_index)

        # Every row's name counts, skipped ones too: a template that shares a VM's name makes
        # that name ambiguous in the other tabs.
        row_name = _key_text(value_of("name"))
        if row_name is not None:
            name_counts[row_name] += 1
        row_id = _key_text(value_of("vm_id")) if positions.get("vm_id") else None
        if row_id is not None:
            bare_id_counts[row_id] += 1
            row_sdk = _key_text(value_of("sdk_uuid")) if positions.get("sdk_uuid") else None
            id_counts[(row_id, row_sdk or "")] += 1
        reason = _skip_reason(positions, value_of)
        if reason is not None:
            skipped += 1
            reasons[reason] += 1
            continue
        rows_read += 1
        server = _rvtools_server(row_number, collector, columns, value_of)
        if server is not None:
            power = value_of("powerstate") if positions.get("powerstate") else None
            servers.append(replace(server, power_state=_power_state(power)))
            keys.append(
                _JoinKeys(
                    name=server.name,
                    vm_id=_key_text(value_of("vm_id")) if positions.get("vm_id") else None,
                    sdk_uuid=_key_text(value_of("sdk_uuid")) if positions.get("sdk_uuid") else None,
                    powered_on=isinstance(power, str) and power.strip().casefold() == "poweredon",
                )
            )

    if rows_read == 0 and not collector.errors:
        return _no_joins(_file_error("no_data_rows", cells_visited=visited, skipped_rows=skipped))
    result = ParseResult(
        servers=tuple(servers),
        errors=tuple(collector.errors),
        rows_read=rows_read,
        skipped_rows=skipped,
        cells_visited=visited,
        errors_truncated=collector.truncated,
        skipped_by_reason=dict(reasons),
    )
    joins = _VinfoJoins(
        keys=tuple(keys),
        name_counts=dict(name_counts),
        id_counts=dict(id_counts),
        bare_id_counts=dict(bare_id_counts),
        has_vm_id=bool(positions.get("vm_id")),
        has_sdk_uuid=bool(positions.get("sdk_uuid")),
        has_powerstate=bool(positions.get("powerstate")),
    )
    return result, joins


def _no_joins(result: ParseResult) -> tuple[ParseResult, _VinfoJoins]:
    return result, _NO_JOINS


# ---------------------------------------------------------------------------
# Utilisation from the vCPU and vMemory tabs
# ---------------------------------------------------------------------------

VCPU_SHEET = "vCPU"
VMEMORY_SHEET = "vMemory"
# Field -> accepted headers, per tab. "Max" and "Overall" are MHz; "Size MiB" and "Consumed"
# are MiB. Consumed (host memory backing the guest) is used rather than Active (a sampled
# working-set estimate that is often far below what the guest needs): undersizing memory is
# an outage, oversizing a cost, so the conservative figure is the default.
_VCPU_FIELDS: Mapping[str, tuple[str, ...]] = {
    "name": ("VM",),
    "max": ("Max",),
    "overall": ("Overall",),
    "vm_id": ("VM ID",),
    "sdk_uuid": ("VI SDK UUID",),
}
_VMEMORY_FIELDS: Mapping[str, tuple[str, ...]] = {
    "name": ("VM",),
    "size": ("Size MiB", "Size MB"),
    "consumed": ("Consumed", "Consumed MiB", "Consumed MB"),
    "vm_id": ("VM ID",),
    "sdk_uuid": ("VI SDK UUID",),
}
_PERCENT_STEP = Decimal("0.01")
_HUNDRED = Decimal(100)

_Key = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Lookup:
    """The rows of an optional tab as {field: raw value}, and which fields it has."""

    rows: tuple[Mapping[str, Any], ...]
    fields: frozenset[str]


def _read_lookup_sheet(
    data: bytes,
    workbook: Any,
    title: str,
    fields: Mapping[str, tuple[str, ...]],
    required: tuple[str, ...],
    on_progress: Callable[[], None] | None,
) -> _Lookup | ParseResult | None:
    """The tab's rows, None when it cannot be used, or a ParseResult with a file error when it
    breaks a limit.

    A missing tab, missing columns or an ambiguous header only mean no utilisation. The limits
    are those of vInfo (row scan, columns, rows, its own MAX_CELLS_VISITED budget), and breaking
    one rejects the file: the tab has one row per VM, as vInfo does.
    """
    if title not in workbook.sheetnames:
        return None
    sheet = workbook[title]
    part = getattr(sheet, "_worksheet_path", None)
    if not isinstance(part, str) or not _xlsx_safety.is_scanned_worksheet(part):
        return _file_error("unreadable_file")
    problem = _xlsx_safety.scan_worksheet_rows(data, part, MAX_SCAN_ROWS + 1)
    if problem is not None:
        return _file_error(problem)

    header_rows = list(sheet.iter_rows(min_row=1, max_row=1, max_col=MAX_XLSX_COLUMNS + 1))
    header = [_normalise_header(_cell_value(c)) for c in (header_rows[0] if header_rows else ())]
    width = max((i + 1 for i, text in enumerate(header) if text), default=0)
    if width > MAX_XLSX_COLUMNS:
        return _file_error("too_many_columns", cells_visited=width)
    header = header[:width]
    positions: dict[str, list[int]] = {}
    for name, aliases in fields.items():
        found: list[int] = []
        for alias in aliases:
            normalised = _normalise_header(alias)
            if header.count(normalised) > 1:
                return None
            if normalised in header:
                found.append(header.index(normalised))
        positions[name] = found
    if any(not positions[name] for name in required):
        return None

    used = [index for indexes in positions.values() for index in indexes]
    first_index = min(used)
    window = sheet.iter_rows(
        min_row=2,
        max_row=MAX_SCAN_ROWS + 2,
        min_col=first_index + 1,
        max_col=max(used) + 1,
        values_only=True,
    )
    rows: list[dict[str, Any]] = []
    visited = width
    pending_blank_cells = non_blank = 0
    for row_number, row in enumerate(window, start=2):
        if row_number > MAX_SCAN_ROWS + 1:
            return _file_error("too_many_rows")
        if row_number % PROGRESS_EVERY_ROWS == 0:
            _tick(on_progress)
        if all(_is_blank(value) for value in row):
            pending_blank_cells += width
            continue
        visited += pending_blank_cells + width
        pending_blank_cells = 0
        if visited > MAX_CELLS_VISITED:
            return _file_error("too_many_cells", cells_visited=visited)
        non_blank += 1
        if non_blank > MAX_ROWS:
            return _file_error("too_many_rows")
        rows.append(
            {name: _first_value(row, indexes, first_index) for name, indexes in positions.items()}
        )
    return _Lookup(tuple(rows), frozenset(name for name, indexes in positions.items() if indexes))


def _percent(part: object, whole: object) -> float | None:
    """part / whole as a percentage capped at 100, rounded up to 0.01, or None if either value
    is not a valid non-negative number or whole is zero."""
    try:
        numerator = _decimal(part)
        denominator = _decimal(whole)
    except _BadCellError:
        return None
    try:
        if denominator <= 0:
            return None
        value = min(numerator * _HUNDRED / denominator, UTILISATION_MAX)
        if value < UTILISATION_MIN:
            return None
        return float(value.quantize(_PERCENT_STEP, rounding=ROUND_CEILING))
    except (InvalidOperation, OverflowError):
        return None


def _lookup_index(
    lookup: _Lookup, joins: _VinfoJoins
) -> tuple[Callable[[_JoinKeys], _Key | None], dict[_Key, Mapping[str, Any]]]:
    """Index the tab by VM ID (and VI SDK UUID when both tabs have it) if both tabs have VM ID,
    otherwise by name. A key that appears more than once is dropped, never guessed."""
    by_id = joins.has_vm_id and "vm_id" in lookup.fields
    with_sdk = by_id and joins.has_sdk_uuid and "sdk_uuid" in lookup.fields

    def row_key(row: Mapping[str, Any]) -> _Key | None:
        if by_id:
            vm_id = _key_text(row["vm_id"])
            sdk = _key_text(row["sdk_uuid"]) if with_sdk else ""
            return None if vm_id is None or sdk is None else (vm_id, sdk)
        name = _key_text(row["name"])
        return None if name is None else (name,)

    def server_key(keys: _JoinKeys) -> _Key | None:
        # The key must be unique on the vInfo side too, counted over every row (templates and
        # rows with errors included): otherwise one tab row could be credited to the wrong VM.
        if by_id:
            if keys.vm_id is None:
                return None
            if with_sdk:
                if keys.sdk_uuid is None or joins.id_counts.get((keys.vm_id, keys.sdk_uuid)) != 1:
                    return None
                return (keys.vm_id, keys.sdk_uuid)
            if joins.bare_id_counts.get(keys.vm_id) != 1:
                return None
            return (keys.vm_id, "")
        if keys.name is None or joins.name_counts.get(keys.name, 0) != 1:
            return None
        return (keys.name,)

    counts: Counter[_Key] = Counter()
    index: dict[_Key, Mapping[str, Any]] = {}
    for row in lookup.rows:
        key = row_key(row)
        if key is not None:
            counts[key] += 1
            index[key] = row
    return server_key, {key: row for key, row in index.items() if counts[key] == 1}


def _with_utilisation(
    data: bytes,
    workbook: Any,
    result: ParseResult,
    joins: _VinfoJoins,
    on_progress: Callable[[], None] | None,
) -> ParseResult:
    """Attach CPU and memory utilisation from the vCPU and vMemory tabs to powered-on servers.

    A powered-off or suspended VM reads zero, which would size it down to the floor, so it gets
    none; so does every server when vInfo has no Powerstate column. A bad value leaves that one
    figure unknown and never fails the file.
    """
    if not joins.has_powerstate:
        return result
    figures: list[dict[str, float]] = [{} for _ in result.servers]
    tabs = (
        (VCPU_SHEET, _VCPU_FIELDS, ("name", "max", "overall"), "cpu", "overall", "max"),
        (
            VMEMORY_SHEET,
            _VMEMORY_FIELDS,
            ("name", "size", "consumed"),
            "memory",
            "consumed",
            "size",
        ),
    )
    for title, fields, required, figure, part_field, whole_field in tabs:
        lookup = _read_lookup_sheet(data, workbook, title, fields, required, on_progress)
        if isinstance(lookup, ParseResult):
            return lookup
        if lookup is None or not lookup.rows:
            continue
        server_key, index = _lookup_index(lookup, joins)
        for position, keys in enumerate(joins.keys):
            if not keys.powered_on:
                continue
            key = server_key(keys)
            row = index.get(key) if key is not None else None
            if row is None:
                continue
            value = _percent(row[part_field], row[whole_field])
            if value is not None:
                figures[position][figure] = value

    servers: list[Server] = []
    matched = 0
    for server, found in zip(result.servers, figures, strict=True):
        if not found:
            servers.append(server)
            continue
        matched += 1
        servers.append(
            replace(
                server,
                cpu_utilisation_pct=found.get("cpu"),
                memory_utilisation_pct=found.get("memory"),
                utilisation_source=UtilisationSource.RVTOOLS_SNAPSHOT,
            )
        )
    return replace(result, servers=tuple(servers), utilisation_matched=matched)


__all__ = [
    "MAX_CELLS_VISITED",
    "MAX_CELL_LENGTH",
    "MAX_ROWS",
    "ColumnConfigError",
    "Environment",
    "FileError",
    "ParseResult",
    "PowerState",
    "RowError",
    "RvToolsColumns",
    "Server",
    "SkipReason",
    "UtilisationSource",
    "load_rvtools_columns",
    "parse_csv",
    "parse_rvtools_xlsx",
]
