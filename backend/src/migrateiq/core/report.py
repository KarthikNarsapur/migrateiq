"""Customer reports of a completed assessment: a PDF and a CSV. Pure: no AWS, no I/O.

Input is the result document the worker stores (`assessment_id`, `tco`, `servers`). It is our
own output, but the server names and operating systems in it come from the customer's file and
are untrusted, so every string is treated as hostile on the way out.

CLAUDE.md rule 13: `build_reports`, `build_pdf` and `build_csv` refuse (raise ReportRefusedError,
never produce bytes) unless `tco.customer_presentable` is exactly True and `tco.pricing_source` is
exactly the AWS Price List. A fixture-priced result can therefore never become a report.

CLAUDE.md rule 6: every CSV cell, labels and headers included, goes through `neutralise_cell`,
which prefixes a single quote to any cell that starts (after optional whitespace or invisible
characters or combining marks) with = + - @ tab or carriage return, their full-width forms,
the minus sign U+2212, or the small plus and hyphen-minus U+FE62 and U+FE63. Negative amounts
are escaped too: the rule has no exception for numbers, so a negative saving reads '-120.00.

PDF: a small PDF 1.4 writer with the built-in Helvetica fonts (WinAnsiEncoding), no dependency.
Every piece of text reaches the content stream only through `_pdf_literal`, which emits printable
ASCII only: ( ) and backslash are escaped, every other byte outside 0x20-0x7e is written as an
octal escape, and characters that WinAnsi cannot show become "?". A string can therefore never
end early, so no input can add PDF operators. Output is deterministic for a given input and
`generated_at` (no timestamps of its own, no compression, no random IDs).
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from migrateiq.core.inventory import MAX_ROWS
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE
from migrateiq.core.tco import (
    NO_COMPARISON_REASON,
    SP_UNAVAILABLE_REASON,
    suppress_unavailable_savings_plan,
)

PDF_CONTENT_TYPE = "application/pdf"
CSV_CONTENT_TYPE = "text/csv; charset=utf-8"
MAX_REPORT_SERVERS = MAX_ROWS
MAX_TEXT_LENGTH = 256
# Our own explanations (the assumptions) are longer than anything from an inventory.
MAX_PROSE_LENGTH = 2048
# A rendered CSV cell. Every field is bounded when it is read. The longest cells join up to 32
# findings, or the 20 resources of a blocker in an AWS account (core/account_report.py).
MAX_CELL_LENGTH = 8192

# Characters that make a spreadsheet treat a cell as a formula (OWASP CSV injection), and the
# full-width forms some spreadsheet programs normalise to them.
FORMULA_TRIGGERS = frozenset("=+-@\t\r\uff1d\uff0b\uff0d\uff20\u2212\ufe62\ufe63")
# Of columns, apart from the comma that we write, and of rows.
_OTHER_SEPARATORS = frozenset(";\t\r\n")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII)
# The shape of a number as the worker writes it (str(Decimal), possibly normalised to "1E+1").
# Only the characters are checked here; the value itself is bounded as a Decimal in _number.
_NUMBER_SHAPE = re.compile(r"-?[0-9]+(?:\.[0-9]+)?(?:E[+-]?[0-9]+)?", re.ASCII)
MAX_NUMBER_TEXT = 40
# Largest magnitude accepted (well above any money or capacity figure) and the finest precision.
_MAX_MAGNITUDE = Decimal(10) ** 15
_MIN_EXPONENT = -20
_QUANTITY = Decimal("0.01")  # vCPU and GiB are shown with two decimals
# Bidirectional controls can reorder what a reader sees; they are replaced in both formats.
BIDI_CONTROLS = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")

NOTE_TEXT = {
    "cpu_utilisation_missing": "CPU utilisation missing: sized on allocated vCPU",
    "memory_utilisation_missing": "Memory utilisation missing: sized on allocated memory",
    "utilisation_snapshot_not_used": (
        "Utilisation in the RVTools export is a single sample, not a peak: sized on allocated"
        " capacity"
    ),
    "os_unrecognised": "Operating system not recognised: priced as Linux",
    "os_licence_not_priced": "Red Hat or SUSE licence premium not included",
    "sql_licence_not_priced": "SQL Server licence not included",
    "database_licence_not_priced": (
        "SQL Server or Oracle Database licence not included (detected from the VM name)"
    ),
    "burstable_for_light_non_production": "Burstable instance: lightly used, not production",
    "exceeds_largest_instance": "Larger than the largest instance in the catalogue: not sized",
    "no_price_for_os": "No price for this operating system: not priced",
}
STATUS_TEXT = {"sized": "Sized", "no_fit": "No fit", "unpriced": "Not priced"}

# An uploaded file can be changed by hand, and a report can be forwarded.
NOT_CHECKED = (
    "These figures come from an uploaded file and a current cost that a user entered. MigrateIQ did"
    " not check them against the real servers or a bill."
)


def source_note(provider: str, *, connected: bool) -> str:
    """Where the figures of a cloud account come from. It stands beside the main figure."""
    if connected:
        return f"MigrateIQ read the data for these figures from {provider} itself."
    return (
        "These figures come from an uploaded file, which MigrateIQ did not check against"
        f" {provider}."
    )


DISCLAIMER = (
    "Estimates use AWS public On-Demand prices for compute and gp3 storage only; 1-year Compute "
    "Savings Plan figures are shown only when every priced server has a Savings Plan rate. "
    "Licence premiums for Red Hat, SUSE, SQL Server and Oracle Database, data transfer, backup "
    "and support are not included. Servers that could not be sized, and servers that are powered "
    "off or suspended, are excluded from the totals."
)
POWER_STATE_TEXT = {
    "on": "Powered on",
    "off": "Powered off",
    "suspended": "Suspended",
    "unknown": "Unknown (treated as on)",
}
MAX_ASSUMPTIONS = 32
MAX_SERVICE_LINES = 32
MAX_LICENCE_KINDS = 16


class ReportRefusedError(ValueError):
    """The result must not be shown to a customer (rule 13). The message is a fixed slug."""


class ReportDataError(ValueError):
    """The result document is not in the shape the worker writes. The message is a fixed slug."""


# ---------------------------------------------------------------------------
# Input


@dataclass(frozen=True, slots=True)
class _Server:
    name: str
    os: str
    vcpu: str
    memory_gb: str
    storage_gb: str
    status: str
    instance_type: str
    category: str
    architecture: str
    required_vcpu: str
    required_memory_gb: str
    sized_on_allocated: bool
    confidence: str
    notes: tuple[str, ...]
    on_demand_monthly: str
    one_year_sp_monthly: str
    storage_monthly: str
    # Absent in results stored before the pilot defaults: such a server is in the estimate.
    included: bool = True
    power_state: str = ""
    storage_in_use_gb: str = ""


@dataclass(frozen=True, slots=True)
class _ServiceLine:
    service: str
    servers: str
    monthly: str


@dataclass(frozen=True, slots=True)
class _Report:
    assessment_id: str
    tco: Mapping[str, Any]
    servers: tuple[_Server, ...]
    generated: str
    # None / empty for results stored before these existed: the sections are then left out.
    services: tuple[_ServiceLine, ...] = ()
    services_total: str = ""
    licences: tuple[tuple[str, str], ...] = ()
    has_licences: bool = False
    assumptions: tuple[tuple[str, str], ...] = ()
    region: str = ""

    @property
    def included(self) -> tuple[_Server, ...]:
        return tuple(s for s in self.servers if s.included)

    @property
    def excluded(self) -> tuple[_Server, ...]:
        return tuple(s for s in self.servers if not s.included)


def _require_presentable(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Rule 13, checked before anything else is read."""
    tco = document.get("tco")
    if not isinstance(tco, Mapping):
        raise ReportDataError("tco_missing")
    if tco.get("customer_presentable") is not True:
        raise ReportRefusedError("not_customer_presentable")
    source = tco.get("pricing_source")
    if not isinstance(source, str) or source != AWS_PRICE_LIST_SOURCE:
        raise ReportRefusedError("not_customer_presentable")
    return tco


def _text(value: object, limit: int = MAX_TEXT_LENGTH) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return value[:limit]
    raise ReportDataError("unexpected_value_type")


def _number(value: object, *, allow_float: bool = False) -> Decimal:
    """A finite, bounded Decimal from an int, a plain decimal string or (capacities only, which
    the worker writes as parsed floats) a float. Money is never a float."""
    if isinstance(value, bool):
        raise ReportDataError("unexpected_value_type")
    if isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float) and allow_float:
        number = Decimal(repr(value))
    elif (
        isinstance(value, str) and len(value) <= MAX_NUMBER_TEXT and _NUMBER_SHAPE.fullmatch(value)
    ):
        number = Decimal(value)
    else:
        raise ReportDataError("invalid_amount")
    if not number.is_finite() or abs(number) >= _MAX_MAGNITUDE:
        raise ReportDataError("invalid_amount")
    exponent = number.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < _MIN_EXPONENT:
        raise ReportDataError("invalid_amount")
    return number


def _amount(value: object) -> str:
    """A money, percentage or count figure in plain notation at its own precision, or nothing."""
    if value is None:
        return ""
    return format(_number(value), "f")


def _quantity(value: object) -> str:
    """A capacity (vCPU, GiB) rounded half-up to two decimals, or nothing.

    One that is not zero is never shown as zero: a 4 MiB appliance reads 0.01. It stays a plain
    number, so the CSV columns can still be added up.
    """
    if value is None:
        return ""
    number = _number(value, allow_float=True)
    rounded = number.quantize(_QUANTITY, rounding=ROUND_HALF_UP)
    if rounded == 0 and number > 0:
        rounded = _QUANTITY
    return format(rounded, "f")


def _server(raw: object) -> _Server:
    if not isinstance(raw, Mapping):
        raise ReportDataError("server_not_a_mapping")
    notes = raw.get("notes", [])
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        raise ReportDataError("invalid_notes")
    return _Server(
        name=_text(raw.get("name")),
        os=_text(raw.get("os")),
        vcpu=_amount(raw.get("vcpu")),
        memory_gb=_quantity(raw.get("memory_gb")),
        storage_gb=_quantity(raw.get("storage_gb")),
        status=_text(raw.get("status")),
        instance_type=_text(raw.get("instance_type")),
        category=_text(raw.get("category")),
        architecture=_text(raw.get("architecture")),
        required_vcpu=_quantity(raw.get("required_vcpu")),
        required_memory_gb=_quantity(raw.get("required_memory_gb")),
        sized_on_allocated=raw.get("sized_on_allocated_capacity") is True,
        confidence=_text(raw.get("confidence")),
        notes=tuple(n[:64] for n in notes[:32]),
        on_demand_monthly=_amount(raw.get("on_demand_monthly")),
        one_year_sp_monthly=_amount(raw.get("one_year_sp_monthly")),
        storage_monthly=_amount(raw.get("storage_monthly")),
        included=raw.get("included") is not False,
        power_state=_text(raw.get("power_state")),
        storage_in_use_gb=_quantity(raw.get("storage_in_use_gb")),
    )


def _mapping_list(value: object, limit: int) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        raise ReportDataError("invalid_block")
    if not all(isinstance(item, Mapping) for item in value):
        raise ReportDataError("invalid_block")
    return value


def _services(document: Mapping[str, Any]) -> tuple[tuple[_ServiceLine, ...], str]:
    block = document.get("service_summary")
    if block is None:
        return (), ""
    if not isinstance(block, Mapping):
        raise ReportDataError("invalid_block")
    lines = tuple(
        _ServiceLine(
            service=_text(item.get("service")),
            servers=_amount(item.get("servers")),
            monthly=_amount(item.get("monthly")),
        )
        for item in _mapping_list(block.get("lines"), MAX_SERVICE_LINES)
    )
    return lines, _amount(block.get("total_monthly"))


def _licences(document: Mapping[str, Any]) -> tuple[tuple[tuple[str, str], ...], bool]:
    block = document.get("licences_not_included")
    if block is None:
        return (), False
    if not isinstance(block, Mapping):
        raise ReportDataError("invalid_block")
    rows = tuple(
        (_text(item.get("label")), _amount(item.get("servers")))
        for item in _mapping_list(block.get("by_kind"), MAX_LICENCE_KINDS)
    )
    return rows, True


def _assumptions(document: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(
        (_text(item.get("text"), MAX_PROSE_LENGTH), _text(item.get("value")))
        for item in _mapping_list(document.get("assumptions"), MAX_ASSUMPTIONS)
    )


def _region(document: Mapping[str, Any]) -> str:
    """Name and code of the Region whose prices were used, or nothing."""
    block = document.get("pricing_region")
    if block is None:
        return ""
    if not isinstance(block, Mapping):
        raise ReportDataError("invalid_block")
    name, code = block.get("name"), block.get("code")
    if not (isinstance(name, str) and isinstance(code, str) and name and code):
        raise ReportDataError("invalid_block")
    name, code = _text(name), _text(code)
    return name if name == code else f"{name}, {code}"


def _load(document: object, generated_at: datetime) -> _Report:
    if not isinstance(document, Mapping):
        raise ReportDataError("document_not_a_mapping")
    tco = _require_presentable(document)
    assessment_id = document.get("assessment_id")
    if not isinstance(assessment_id, str) or not _UUID.fullmatch(assessment_id):
        raise ReportDataError("invalid_assessment_id")
    servers = document.get("servers")
    if not isinstance(servers, list):
        raise ReportDataError("servers_missing")
    if len(servers) > MAX_REPORT_SERVERS:
        raise ReportDataError("too_many_servers")
    if not isinstance(generated_at, datetime) or generated_at.tzinfo is None:
        raise ReportDataError("generated_at_needs_a_timezone")
    # Results stored before Savings Plan figures were withheld: never print their on-demand
    # numbers under the Savings Plan names.
    tco, servers = suppress_unavailable_savings_plan(tco, servers)
    services, services_total = _services(document)
    licences, has_licences = _licences(document)
    return _Report(
        assessment_id=assessment_id,
        tco=tco,
        servers=tuple(_server(s) for s in servers),
        generated=generated_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        services=services,
        services_total=services_total,
        licences=licences,
        has_licences=has_licences,
        assumptions=_assumptions(document),
        region=_region(document),
    )


# ---------------------------------------------------------------------------
# Content shared by both formats


def _money(value: str, currency: str) -> str:
    return f"{value} {currency}" if value else "n/a"


def _pct(value: str) -> str:
    return f"{value} %" if value else "n/a"


NOT_AVAILABLE = "Not available"


def _sp_money(value: str, currency: str) -> str:
    return _money(value, currency) if value else NOT_AVAILABLE


def _sp_pct(value: str) -> str:
    return _pct(value) if value else NOT_AVAILABLE


def _summary_rows(report: _Report) -> list[tuple[str, str]]:
    tco = report.tco
    currency = _text(tco.get("currency")) or "USD"
    amount = {
        name: _amount(tco.get(name))
        for name in (
            "current_monthly",
            "aws_on_demand_monthly",
            "aws_one_year_sp_monthly",
            "saving_on_demand_monthly",
            "saving_one_year_sp_monthly",
            "saving_on_demand_annual",
            "saving_one_year_sp_annual",
            "saving_on_demand_pct",
            "saving_one_year_sp_pct",
            "low_confidence_share_pct",
            "servers_total",
            "servers_priced",
            "servers_unsized",
            "servers_without_sp_rate",
            "servers_sized_on_allocated",
            "servers_licence_not_priced",
            "servers_os_unrecognised",
            "servers_excluded",
            "excluded_would_add_monthly",
        )
    }
    sp_available = bool(amount["aws_one_year_sp_monthly"])
    rows = [
        ("Current monthly cost", _money(amount["current_monthly"], currency)),
        ("AWS monthly cost, On-Demand", _money(amount["aws_on_demand_monthly"], currency)),
        (
            "AWS monthly cost, 1-year Compute Savings Plan",
            _sp_money(amount["aws_one_year_sp_monthly"], currency),
        ),
        ("Monthly saving, On-Demand", _money(amount["saving_on_demand_monthly"], currency)),
        (
            "Monthly saving, 1-year Savings Plan",
            _sp_money(amount["saving_one_year_sp_monthly"], currency),
        ),
        ("Annual saving, On-Demand", _money(amount["saving_on_demand_annual"], currency)),
        (
            "Annual saving, 1-year Savings Plan",
            _sp_money(amount["saving_one_year_sp_annual"], currency),
        ),
        ("Saving, On-Demand", _pct(amount["saving_on_demand_pct"])),
        ("Saving, 1-year Savings Plan", _sp_pct(amount["saving_one_year_sp_pct"])),
        ("Servers in the inventory", amount["servers_total"]),
        ("Servers sized and priced", amount["servers_priced"]),
        ("Servers not sized", amount["servers_unsized"]),
        ("Servers without a Savings Plan rate", amount["servers_without_sp_rate"]),
        ("Servers sized on allocated capacity", amount["servers_sized_on_allocated"]),
        ("Share of AWS cost sized on allocated capacity", _pct(amount["low_confidence_share_pct"])),
        ("Servers with a licence not priced", amount["servers_licence_not_priced"]),
        ("Servers with an unrecognised operating system", amount["servers_os_unrecognised"]),
    ]
    if not sp_available:
        rows.insert(9, ("Savings Plan figures: not available", SP_UNAVAILABLE_REASON))
    if report.tco.get("comparison_available") is False:
        rows.insert(
            1,
            (
                "Comparison with current cost: not available",
                _text(report.tco.get("comparison_unavailable_reason")) or NO_COMPARISON_REASON,
            ),
        )
    if report.region:
        rows.insert(0, ("AWS Region of the prices", report.region))
    if amount["servers_excluded"]:
        rows.extend(
            [
                (
                    "Servers left out: powered off or suspended",
                    f"{amount['servers_excluded']} (not in any total above)",
                ),
                (
                    "Would add per month if migrated, On-Demand",
                    _money(amount["excluded_would_add_monthly"], currency),
                ),
            ]
        )
    return rows


def _service_rows(report: _Report) -> list[tuple[str, str, str]]:
    """Service, servers, monthly On-Demand cost; the last row is the total."""
    currency = _text(report.tco.get("currency")) or "USD"
    rows = [(s.service, s.servers, _money(s.monthly, currency)) for s in report.services]
    rows.append(
        ("Total (equals AWS On-Demand monthly cost)", "", _money(report.services_total, currency))
    )
    return rows


def _excluded_rows(report: _Report) -> list[tuple[str, ...]]:
    """Name, power state, vCPU, memory, storage, would-be monthly cost of each left-out server."""
    currency = _text(report.tco.get("currency")) or "USD"
    return [
        (
            s.name,
            POWER_STATE_TEXT.get(s.power_state, s.power_state),
            s.vcpu,
            s.memory_gb,
            s.storage_gb,
            _money(s.on_demand_monthly, currency) if s.on_demand_monthly else "not priced",
        )
        for s in report.excluded
    ]


def _note_text(code: str) -> str:
    return NOTE_TEXT.get(code, code)


def _findings(report: _Report) -> list[tuple[str, str]]:
    """Readiness findings: how many servers each status and note applies to, in a fixed order."""
    # Servers left out of the total (powered off or suspended) are not part of the findings.
    servers = report.included
    statuses = Counter(s.status for s in servers)
    notes = Counter(code for s in servers for code in dict.fromkeys(s.notes))
    rows = [
        (f"Servers: {STATUS_TEXT.get(status, status)}", str(statuses[status]))
        for status in sorted(statuses, key=lambda s: (s not in STATUS_TEXT, s))
    ]
    known = [code for code in NOTE_TEXT if code in notes]
    unknown = sorted(code for code in notes if code not in NOTE_TEXT)
    rows.extend((_note_text(code), str(notes[code])) for code in known + unknown)
    if report.tco.get("is_complete") is not True:
        rows.append(("Totals exclude servers that could not be sized", "yes"))
    return rows


# ---------------------------------------------------------------------------
# CSV


def neutralise_cell(value: str) -> str:
    """Prefix a single quote when a spreadsheet could read the cell as a formula (rule 6)."""
    if not value:
        return value
    if value[0] in FORMULA_TRIGGERS:
        return "'" + value
    for char in value:
        if char in FORMULA_TRIGGERS:
            return "'" + value
        if not _invisible(char):
            break
    return value


def _invisible(char: str) -> bool:
    """Whether it can sit in front of a trigger without being seen: whitespace, control and format
    characters and combining marks."""
    return char.isspace() or unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp", "Mn")


def _neutralise_parts(text: str) -> str:
    """The same inside a cell. A spreadsheet that separates columns with `;` or a tab ignores our
    quotes, and a part of a cell after one of these or a line break is then a cell of its own."""
    out = []
    begins = False
    for char in text:
        if char in _OTHER_SEPARATORS:
            begins = True
        elif begins and char in FORMULA_TRIGGERS:
            out.append("'")
            begins = False
        elif begins and char != '"' and not _invisible(char):  # a quote vanishes when it is read
            begins = False
        out.append(char)
    return "".join(out)


def _csv_cell(value: object) -> str:
    text = _neutralise_parts(neutralise_cell(_text(value, MAX_CELL_LENGTH)))
    # NUL and other control characters (but not tab, CR, LF, which quoting handles) and
    # bidirectional controls become "?".
    return "".join(
        "?" if (unicodedata.category(c) == "Cc" and c not in "\t\r\n") or c in BIDI_CONTROLS else c
        for c in text
    )


SERVER_COLUMNS = (
    "Server",
    "Operating system",
    "vCPU",
    "Memory GiB",
    "Storage GiB",
    "Status",
    "Instance type",
    "Category",
    "Architecture",
    "Required vCPU",
    "Required memory GiB",
    "Sized on allocated capacity",
    "Confidence",
    "On-Demand monthly (storage included)",
    "1-year Savings Plan monthly (storage included)",
    "Storage part of the monthly cost",
    "Findings",
    "Power state",
    "Storage in use GiB (information only)",
)


EXCLUDED_COLUMNS = (
    "Server",
    "Power state",
    "vCPU",
    "Memory GiB",
    "Storage GiB",
    "Would cost per month if migrated",
)


def _server_row(server: _Server) -> list[object]:
    return [
        server.name,
        server.os,
        server.vcpu,
        server.memory_gb,
        server.storage_gb,
        STATUS_TEXT.get(server.status, server.status),
        server.instance_type,
        server.category,
        server.architecture,
        server.required_vcpu,
        server.required_memory_gb,
        server.sized_on_allocated,
        server.confidence,
        server.on_demand_monthly,
        server.one_year_sp_monthly or NOT_AVAILABLE,
        server.storage_monthly,
        "; ".join(_note_text(code) for code in server.notes),
        POWER_STATE_TEXT.get(server.power_state, server.power_state),
        server.storage_in_use_gb,
    ]


def _csv_rows(report: _Report) -> Iterable[Sequence[object]]:
    yield ("MigrateIQ migration assessment",)
    yield ("Assessment", report.assessment_id)
    yield ("Generated", report.generated)
    yield ("Pricing source", "AWS Price List")
    yield ("Currency", _text(report.tco.get("currency")) or "USD")
    yield ()
    yield ("Total cost of ownership", "")
    yield (NOT_CHECKED,)
    yield from _summary_rows(report)
    if report.services:
        yield ()
        yield ("Monthly cost by AWS service, On-Demand", "", "")
        yield ("Service", "Servers", "Monthly cost")
        yield from _service_rows(report)
    if report.excluded:
        yield ()
        yield ("Servers left out of the total: powered off or suspended",)
        yield (
            "These servers are not in any total above. The last column is what each would cost "
            "per month, On-Demand, if migrated.",
        )
        yield EXCLUDED_COLUMNS
        yield from _excluded_rows(report)
    if report.has_licences:
        yield ()
        yield ("Licences not included in the total", "Servers")
        yield from report.licences
    if report.assumptions:
        yield ()
        yield ("Assumption", "Value")
        yield from report.assumptions
    yield ()
    yield ("Readiness finding", "Servers")
    yield from _findings(report)
    yield ()
    yield SERVER_COLUMNS
    for server in report.included:
        yield _server_row(server)
    yield ()
    yield ("Note", DISCLAIMER)


def _csv_bytes(rows: Iterable[Sequence[object]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for row in rows:
        writer.writerow([_csv_cell(cell) for cell in row])
    # A byte order mark so that spreadsheet programs read the file as UTF-8.
    return b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")


def _render_csv(report: _Report) -> bytes:
    return _csv_bytes(_csv_rows(report))


# ---------------------------------------------------------------------------
# PDF

PAGE_WIDTH = 595
PAGE_HEIGHT = 842
MARGIN = 40
_CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN
_BOTTOM = MARGIN + 24  # space for the footer

# Helvetica advance widths (1/1000 em) for 0x20-0x7e, from the standard AFM metrics. Bytes from
# 0x80 up use 1000, at least as wide as any WinAnsi glyph, so a measured string never overflows.
_HELVETICA_WIDTHS = (
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
    1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
    333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
    556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
)  # fmt: skip
# The same for Helvetica-Bold.
_HELVETICA_BOLD_WIDTHS = (
    278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611,
    975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556,
    333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611,
    611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584,
)  # fmt: skip


def _winansi(text: str) -> bytes:
    """Text as WinAnsi bytes. Control, format, private and unassigned characters and anything
    WinAnsi cannot show become "?"; line and paragraph separators become spaces."""
    out = bytearray()
    for char in text:
        category = unicodedata.category(char)
        if category in ("Zl", "Zp"):
            out += b" "
            continue
        if category[0] == "C":
            out += b"?"
            continue
        try:
            out += char.encode("cp1252")
        except UnicodeEncodeError:
            out += b"?"
    return bytes(out)


def _width(data: bytes, size: float, bold: bool) -> float:
    widths = _HELVETICA_BOLD_WIDTHS if bold else _HELVETICA_WIDTHS
    units = sum(widths[b - 0x20] if 0x20 <= b <= 0x7E else 1000 for b in data)
    return units * size / 1000


def _fit(text: str, max_width: float, size: float, bold: bool = False) -> bytes:
    """The text, or its longest prefix plus "..." that fits. One pass over the characters."""
    return _fit_bytes(_winansi(text), max_width, size, bold)


def _fit_bytes(data: bytes, max_width: float, size: float, bold: bool = False) -> bytes:
    if _width(data, size, bold) <= max_width:
        return data
    ellipsis = b"..."
    room = max_width - _width(ellipsis, size, bold)
    used = 0.0
    for index in range(len(data)):
        used += _width(data[index : index + 1], size, bold)
        if used > room:
            return data[:index] + ellipsis
    return data + ellipsis  # not reached: the whole text was measured as too wide above


def _wrap(text: str, max_width: float, size: float, max_lines: int) -> list[bytes]:
    """The text on up to `max_lines` lines, broken at the last space that fits, or inside a word
    longer than a line. What is left over is cut with "...". Each character is measured at most
    twice per line, however the text is spaced."""
    data = _winansi(text)
    if _width(data, size, False) <= max_width:
        return [data]
    rest = b" ".join(data.split())
    lines: list[bytes] = []
    while len(lines) < max_lines - 1 and _width(rest, size, False) > max_width:
        used = 0.0
        end = 0
        while end < len(rest):
            used += _width(rest[end : end + 1], size, False)
            if used > max_width:
                break
            end += 1
        space = rest.rfind(b" ", 0, end + 1)
        end = space if space > 0 else max(end, 1)
        lines.append(rest[:end])
        rest = rest[end:].lstrip(b" ")
    lines.append(_fit_bytes(rest, max_width, size))
    return lines


def _pdf_literal(data: bytes) -> str:
    """A PDF literal string that is printable ASCII only and cannot end early."""
    parts = ["("]
    for byte in data:
        if byte in (0x28, 0x29, 0x5C):  # ( ) \
            parts.append("\\" + chr(byte))
        elif 0x20 <= byte <= 0x7E:
            parts.append(chr(byte))
        else:
            parts.append(f"\\{byte:03o}")
    parts.append(")")
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class _Column:
    title: str
    width: float
    right: bool = False
    lines: int = 1


_TABLE = (
    _Column("Server", 99, lines=2),
    _Column("Operating system", 92, lines=3),
    _Column("vCPU", 28, True),
    _Column("Mem GiB", 40, True),
    _Column("Instance", 70),
    _Column("Status", 44),
    _Column("Conf.", 33),
    _Column("On-Demand/mo", 62, True),
    _Column("1-yr SP/mo", 47, True),
)
_CELL_PADDING = 3
MAX_LINES_BELOW = 24


class _Pages:
    """Lays text out top to bottom and starts a new page when one is full."""

    def __init__(self) -> None:
        self.pages: list[list[str]] = []
        self.y = 0.0
        self._new_page()

    def _new_page(self) -> None:
        self.pages.append([])
        self.y = PAGE_HEIGHT - MARGIN

    def ensure(self, height: float) -> bool:
        """Make room for `height` points. True if a new page was started."""
        if self.y - height < _BOTTOM:
            self._new_page()
            return True
        return False

    def text(
        self, x: float, data: bytes, size: float, *, bold: bool = False, down: float = 0
    ) -> None:
        font = "F2" if bold else "F1"
        self.pages[-1].append(
            f"BT /{font} {size:g} Tf {x:.2f} {self.y - down:.2f} Td {_pdf_literal(data)} Tj ET"
        )

    def shade(self, height: float, up: float = -3) -> None:
        self.pages[-1].append(
            f"0.9 g {MARGIN} {self.y + up:.2f} {_CONTENT_WIDTH} {height:.2f} re f 0 g"
        )

    def advance(self, height: float) -> None:
        self.y -= height


def _heading(pages: _Pages, title: str) -> None:
    pages.ensure(34)
    pages.advance(14)
    pages.text(MARGIN, _fit(title, _CONTENT_WIDTH, 12, True), 12, bold=True)
    pages.advance(18)


def _paragraph(pages: _Pages, text: str, size: float = 9) -> None:
    """Wrap on spaces; a word longer than the line is truncated."""
    line: list[str] = []
    lines: list[str] = []
    for word in text.split():
        candidate = " ".join([*line, word])
        if line and _width(_winansi(candidate), size, False) > _CONTENT_WIDTH:
            lines.append(" ".join(line))
            line = [word]
        else:
            line.append(word)
    if line:
        lines.append(" ".join(line))
    for item in lines:
        pages.ensure(size + 4)
        pages.text(MARGIN, _fit(item, _CONTENT_WIDTH, size), size)
        pages.advance(size + 4)


def _pairs(pages: _Pages, rows: Iterable[tuple[str, str]], size: float = 9) -> None:
    label_width = 300
    for label, value in rows:
        labels = _wrap(label, label_width - 6, size, 3)
        values = _wrap(value, _CONTENT_WIDTH - label_width, size, 3)
        height = max(len(labels), len(values)) * (size + 4)
        pages.ensure(height)
        for x, lines in ((MARGIN, labels), (MARGIN + label_width, values)):
            for index, data in enumerate(lines):
                pages.text(x, data, size, down=index * (size + 4))
        pages.advance(height)


_EXCLUDED_TABLE = (
    _Column("Server", 150),
    _Column("Power state", 90),
    _Column("vCPU", 45, True),
    _Column("Mem GiB", 60, True),
    _Column("Storage GiB", 70, True),
    _Column("Would cost/mo", 100, True),
)
_SERVICE_TABLE = (
    _Column("Service", 300),
    _Column("Servers", 80, True),
    _Column("Monthly cost", 135, True),
)


def _table_header(pages: _Pages, size: float, table: Sequence[_Column] = _TABLE) -> None:
    pages.shade(size + 5)
    _table_row(pages, [c.title for c in table], size, bold=True, table=table)


def _cell_lines(
    cell: str | tuple[str, ...], column: _Column, size: float, bold: bool
) -> list[bytes]:
    """The lines of a cell. Each part of a tuple starts on a line of its own."""
    room = column.width - 2 * _CELL_PADDING
    parts = (cell,) if isinstance(cell, str) else cell
    if column.lines == 1 or bold:
        return [_fit(part, room, size, bold) for part in parts]
    return [line for part in parts for line in _wrap(part, room, size, column.lines)]


def _table_row(
    pages: _Pages,
    cells: Sequence[str | tuple[str, ...]],
    size: float,
    *,
    bold: bool = False,
    table: Sequence[_Column] = _TABLE,
    below: str | None = None,
) -> None:
    """One row. A row that does not fit starts a new page, with the header again. With `below`,
    the row has a line above it, and that text under its cells over the whole width."""
    step = size + 2
    laid_out = [
        _cell_lines(cell, column, size, bold) for column, cell in zip(table, cells, strict=True)
    ]
    cell_lines = max(len(lines) for lines in laid_out)
    room = _CONTENT_WIDTH - 2 * _CELL_PADDING
    more = _wrap(below, room, size, MAX_LINES_BELOW) if below else []
    height = size + 5 + (cell_lines + len(more) - 1) * step
    if not bold and pages.ensure(height):
        _table_header(pages, size, table)
    if below is not None:
        pages.shade(0.5, size + 1)
    x = float(MARGIN)
    for column, lines in zip(table, laid_out, strict=True):
        for index, data in enumerate(lines):
            left = x + _CELL_PADDING
            if column.right:
                left = x + column.width - _CELL_PADDING - _width(data, size, bold)
            pages.text(left, data, size, bold=bold, down=index * step)
        x += column.width
    for index, data in enumerate(more, start=cell_lines):
        pages.text(MARGIN + _CELL_PADDING, data, size, down=index * step)
    pages.advance(height)


def _sizing_table(pages: _Pages, servers: Sequence[_Server]) -> None:
    size = 7.5
    pages.ensure(4 * (size + 5))  # the header and the tallest first row
    _table_header(pages, size)
    for server in servers:
        _table_row(
            pages,
            [
                server.name,
                server.os,
                server.vcpu,
                server.memory_gb,
                server.instance_type or "-",
                STATUS_TEXT.get(server.status, server.status),
                server.confidence,
                server.on_demand_monthly or "-",
                server.one_year_sp_monthly or "n/a",
            ],
            size,
        )


def _simple_table(
    pages: _Pages, table: Sequence[_Column], rows: Sequence[Sequence[str]], size: float = 8.0
) -> None:
    pages.ensure(2 * (size + 5))
    _table_header(pages, size, table)
    for row in rows:
        _table_row(pages, row, size, table=table)


def _unsized(pages: _Pages, servers: Sequence[_Server]) -> None:
    missing = [s for s in servers if s.status != "sized"]
    if not missing:
        return
    _heading(pages, "Servers that could not be sized")
    size = 8.0
    for server in missing:
        reasons = [c for c in server.notes if c in ("exceeds_largest_instance", "no_price_for_os")]
        reason = "; ".join(_note_text(c) for c in reasons) or STATUS_TEXT.get(
            server.status, server.status
        )
        lines = _wrap(reason, _CONTENT_WIDTH - 186, size, 2)
        pages.ensure(len(lines) * (size + 4))
        pages.text(MARGIN, _fit(server.name, 180, size), size)
        for index, data in enumerate(lines):
            pages.text(MARGIN + 186, data, size, down=index * (size + 4))
        pages.advance(len(lines) * (size + 4))


def _with_footers(pages: _Pages, assessment_id: str) -> list[list[str]]:
    total = len(pages.pages)
    for number, operations in enumerate(pages.pages, start=1):
        footer = f"MigrateIQ assessment {assessment_id} - page {number} of {total}"
        operations.append(
            f"BT /F1 7 Tf {MARGIN} {MARGIN:.2f} Td {_pdf_literal(_winansi(footer))} Tj ET"
        )
    return pages.pages


def _layout(report: _Report) -> list[list[str]]:
    pages = _Pages()
    pages.text(
        MARGIN, _fit("MigrateIQ migration assessment", _CONTENT_WIDTH, 16, True), 16, bold=True
    )
    pages.advance(24)
    _pairs(
        pages,
        [
            ("Assessment", report.assessment_id),
            ("Generated", report.generated),
            ("Pricing source", "AWS Price List"),
            ("Servers", str(len(report.servers))),
        ],
    )
    _heading(pages, "Total cost of ownership")
    _paragraph(pages, NOT_CHECKED)
    _pairs(pages, _summary_rows(report))
    if report.services:
        _heading(pages, "Monthly cost by AWS service, On-Demand")
        _simple_table(pages, _SERVICE_TABLE, _service_rows(report))
    if report.excluded:
        _heading(pages, "Servers left out of the total: powered off or suspended")
        _paragraph(
            pages,
            "These servers are not running, so they are not in any total in this report. The "
            "last column is what each would cost per month, On-Demand, if migrated.",
        )
        _simple_table(pages, _EXCLUDED_TABLE, _excluded_rows(report), 7.5)
    if report.has_licences:
        _heading(pages, "Licences not included in the total")
        _paragraph(
            pages,
            "Prices are bring-your-own-licence: base operating system rates without these "
            "licences. Servers in the total, by kind:",
        )
        _pairs(pages, list(report.licences))
    if report.assumptions:
        _heading(pages, "Assumptions")
        for text, value in report.assumptions:
            _paragraph(pages, f"{value}: {text}")
    _heading(pages, "Readiness findings")
    _pairs(pages, [(label, count) for label, count in _findings(report)])
    _unsized(pages, report.included)
    _heading(pages, "Sizing")
    _paragraph(pages, "The monthly cost of each server is for compute and its gp3 storage.")
    _sizing_table(pages, report.included)
    _heading(pages, "Notes")
    if report.tco.get("savings_plan_available") is False:
        _paragraph(pages, f"Savings Plan figures are not available: {SP_UNAVAILABLE_REASON}.")
    _paragraph(pages, DISCLAIMER)
    return _with_footers(pages, report.assessment_id)


def _assemble(pages: Sequence[Sequence[str]], title: str) -> bytes:
    """Write the objects, the cross-reference table and the trailer."""
    page_count = len(pages)
    first_page = 6
    kids = " ".join(f"{first_page + 2 * i} 0 R" for i in range(page_count))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        f"<< /Title {_pdf_literal(_winansi(title))} /Producer (MigrateIQ) >>".encode("ascii"),
    ]
    for index, operations in enumerate(pages):
        contents = first_page + 2 * index + 1
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 "
                f"{PAGE_WIDTH} {PAGE_HEIGHT}] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                f"/Contents {contents} 0 R >>"
            ).encode("ascii")
        )
        stream = "\n".join(operations).encode("ascii")
        objects.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 5 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def _render_pdf(report: _Report) -> bytes:
    return _assemble(_layout(report), f"MigrateIQ assessment {report.assessment_id}")


# ---------------------------------------------------------------------------
# Public API


@dataclass(frozen=True, slots=True)
class Reports:
    pdf: bytes
    csv: bytes


def build_pdf(document: object, *, generated_at: datetime) -> bytes:
    return _render_pdf(_load(document, generated_at))


def build_csv(document: object, *, generated_at: datetime) -> bytes:
    return _render_csv(_load(document, generated_at))


def build_reports(
    document: object,
    *,
    generated_at: datetime,
    on_progress: Callable[[], None] | None = None,
) -> Reports:
    """Both reports, or ReportRefusedError for a result that may not be shown to a customer.

    `on_progress` is called between the steps (the worker passes its deadline check); whatever it
    raises propagates unchanged.
    """
    check = on_progress or (lambda: None)
    report = _load(document, generated_at)
    check()
    pdf = _render_pdf(report)
    check()
    csv_bytes = _render_csv(report)
    check()
    return Reports(pdf=pdf, csv=csv_bytes)
