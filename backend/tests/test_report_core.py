"""core/report.py: rule 13 refusal, rule 6 formula escaping and PDF string injection."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from core_helpers import csv_row, to_csv
from migrateiq.core import inventory
from migrateiq.core.pricing import JsonPricingProvider
from migrateiq.core.report import (
    CSV_CONTENT_TYPE,
    FORMULA_TRIGGERS,
    MAX_REPORT_SERVERS,
    PDF_CONTENT_TYPE,
    ReportDataError,
    ReportRefusedError,
    build_csv,
    build_pdf,
    build_reports,
    neutralise_cell,
)
from migrateiq.core.sizing import size_servers
from migrateiq.core.tco import compute_tco
from migrateiq.services.processing import result_document
from pricing_stub import StaticProvider, make_presentable
from report_helpers import (
    GENERATED_AT,
    csv_cells,
    document,
    pdf_objects,
    pdf_streams,
    pdf_text,
    pdf_text_runs,
    server_doc,
)

FIXTURE = Path(__file__).parent / "fixtures" / "pricing_fixture.json"
BUILDERS = [build_pdf, build_csv, build_reports]


def _real_document(provider: Any, rows: int = 3) -> dict[str, Any]:
    """A document produced by the same code the worker runs."""
    parsed = inventory.parse_csv(to_csv([csv_row(f"srv-{n}") for n in range(rows)]))
    assert not parsed.errors and parsed.file_error is None
    report = size_servers(parsed.servers, provider)
    tco = compute_tco(Decimal("1000.00"), report)
    return result_document("0b0e8f4e-5b7a-4bd5-9a43-2f9d7f0ad001", parsed.servers, report, tco)


# ---------------------------------------------------------------------------
# Rule 13


class TestRefusal:
    def test_a_fixture_priced_result_cannot_produce_a_report(self) -> None:
        fixture = _real_document(JsonPricingProvider.from_path(FIXTURE))
        assert fixture["tco"]["customer_presentable"] is False
        assert fixture["tco"]["pricing_source"] == "fixture"
        for build in BUILDERS:
            with pytest.raises(ReportRefusedError):
                build(fixture, generated_at=GENERATED_AT)

    def test_a_non_presentable_stub_cannot_produce_a_report(self) -> None:
        stub = _real_document(StaticProvider(source="aws-price-list"))
        # The source string alone is not enough: presentability comes from the provider type.
        assert stub["tco"]["customer_presentable"] is False
        for build in BUILDERS:
            with pytest.raises(ReportRefusedError):
                build(stub, generated_at=GENERATED_AT)

    def test_a_presentable_result_produces_both(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real = _real_document(make_presentable(monkeypatch))
        reports = build_reports(real, generated_at=GENERATED_AT)
        assert reports.pdf.startswith(b"%PDF-1.4")
        assert csv_cells(reports.csv)[0] == ["MigrateIQ migration assessment"]

    @pytest.mark.parametrize(
        "tampered",
        [
            {"customer_presentable": False},
            {"customer_presentable": "true"},
            {"customer_presentable": 1},
            {"customer_presentable": None},
            {"pricing_source": "fixture"},
            {"pricing_source": "AWS-PRICE-LIST"},
            {"pricing_source": "aws-price-list "},
            {"pricing_source": None},
        ],
    )
    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_any_flag_that_is_not_exactly_presentable_is_refused(
        self, tampered: dict[str, Any], build: Any
    ) -> None:
        with pytest.raises(ReportRefusedError):
            build(document(**tampered), generated_at=GENERATED_AT)

    @pytest.mark.parametrize("missing", ["customer_presentable", "pricing_source"])
    def test_missing_flags_are_refused(self, missing: str) -> None:
        doc = document()
        del doc["tco"][missing]
        with pytest.raises(ReportRefusedError):
            build_reports(doc, generated_at=GENERATED_AT)

    def test_refusal_comes_before_any_other_check(self) -> None:
        doc = {"assessment_id": "not-a-uuid", "servers": "nope", "tco": {"pricing_source": "x"}}
        with pytest.raises(ReportRefusedError):
            build_reports(doc, generated_at=GENERATED_AT)

    @pytest.mark.parametrize(
        "broken",
        [
            None,
            [],
            {"assessment_id": "x"},
            {"tco": "x"},
        ],
    )
    def test_a_document_without_a_tco_is_a_data_error(self, broken: Any) -> None:
        with pytest.raises(ReportDataError):
            build_reports(broken, generated_at=GENERATED_AT)


class TestDataValidation:
    def test_assessment_id_must_be_a_uuid(self) -> None:
        with pytest.raises(ReportDataError):
            build_reports(document(assessment_id="../x"), generated_at=GENERATED_AT)

    def test_servers_must_be_a_list_of_mappings(self) -> None:
        doc = document()
        doc["servers"] = ["srv"]
        with pytest.raises(ReportDataError):
            build_reports(doc, generated_at=GENERATED_AT)

    def test_too_many_servers_are_refused(self) -> None:
        doc = document([server_doc()] * (MAX_REPORT_SERVERS + 1))
        with pytest.raises(ReportDataError):
            build_reports(doc, generated_at=GENERATED_AT)

    @pytest.mark.parametrize("value", ["=1+1", "1e5", "NaN", " 10", True, 1.5, {"a": 1}])
    def test_amounts_must_be_plain_decimals(self, value: Any) -> None:
        with pytest.raises(ReportDataError):
            build_reports(document(current_monthly=value), generated_at=GENERATED_AT)

    def test_normalised_decimals_print_in_plain_notation(self) -> None:
        doc = document([server_doc(required_memory_gb="1E+1", required_vcpu="2.5E+2")])
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        header = next(i for i, row in enumerate(cells) if row[:1] == ["Server"])
        row = dict(zip(cells[header], cells[header + 1], strict=True))
        assert row["Required memory GiB"] == "10"
        assert row["Required vCPU"] == "250"

    def test_generated_at_needs_a_timezone(self) -> None:
        with pytest.raises(ReportDataError):
            build_reports(document(), generated_at=datetime(2026, 1, 1))

    def test_content_types(self) -> None:
        assert PDF_CONTENT_TYPE == "application/pdf"
        assert CSV_CONTENT_TYPE == "text/csv; charset=utf-8"


# ---------------------------------------------------------------------------
# Rule 6: formula escaping


FORMULAS = ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", "=cmd|' /C calc'!A0"]
WHITESPACE_PREFIXED = [
    " =1+1",
    "  +1",
    "\n-1",
    "\u00a0@x",  # no-break space
    "\u2003=x",  # em space
    "\u200b=x",  # zero-width space (format character)
    "\ufeff=x",  # byte order mark
    " \t=1",
    "\x0b=1",
]
FULL_WIDTH = ["\uff1d1+1", "\uff0b1", "\uff0d1", "\uff20x"]
SAFE = ["web-01", "1=1", "a+b", "x@y", "'=already", "", " web", "10.5", "Ubuntu 22.04"]


class TestNeutralise:
    @pytest.mark.parametrize("value", FORMULAS + WHITESPACE_PREFIXED + FULL_WIDTH)
    def test_formula_like_cells_get_a_leading_quote(self, value: str) -> None:
        assert neutralise_cell(value) == "'" + value

    @pytest.mark.parametrize("value", SAFE)
    def test_other_cells_are_unchanged(self, value: str) -> None:
        assert neutralise_cell(value) == value

    def test_all_six_rule_characters_are_triggers(self) -> None:
        assert set("=+-@\t\r") <= FORMULA_TRIGGERS

    @pytest.mark.parametrize("char", sorted("=+-@\t\r"))
    def test_each_rule_character_alone(self, char: str) -> None:
        assert neutralise_cell(char) == "'" + char
        assert neutralise_cell(char + "x") == "'" + char + "x"


def _all_cells_are_safe(cells: list[list[str]]) -> None:
    for row in cells:
        for cell in row:
            stripped = cell.lstrip()
            assert not (stripped and stripped[0] in FORMULA_TRIGGERS), repr(cell)
            assert not (cell and cell[0] in FORMULA_TRIGGERS), repr(cell)


class TestCsv:
    @pytest.mark.parametrize("payload", FORMULAS + WHITESPACE_PREFIXED + FULL_WIDTH)
    def test_formula_like_names_and_os_are_neutralised(self, payload: str) -> None:
        doc = document([server_doc(payload, os=payload)])
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        header_index = next(i for i, row in enumerate(cells) if row[:1] == ["Server"])
        row = cells[header_index + 1]
        assert row[0] == "'" + payload.replace("\x0b", "?")
        assert row[1] == row[0]
        _all_cells_are_safe(cells)

    def test_a_formula_like_note_code_is_neutralised(self) -> None:
        doc = document([server_doc(notes=['=HYPERLINK("http://x")'])])
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        _all_cells_are_safe(cells)
        assert any(c.startswith("'=HYPERLINK") for row in cells for c in row)

    def test_negative_amounts_are_escaped_too(self) -> None:
        doc = document(saving_on_demand_monthly="-120.00", saving_on_demand_pct="-12.00")
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        values = {row[0]: row[1] for row in cells if len(row) == 2}
        assert values["Monthly saving, On-Demand"] == "'-120.00 USD"
        assert values["Saving, On-Demand"] == "'-12.00 %"
        _all_cells_are_safe(cells)

    def test_every_cell_of_a_real_report_is_safe(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cells = csv_cells(
            build_csv(_real_document(make_presentable(monkeypatch)), generated_at=GENERATED_AT)
        )
        _all_cells_are_safe(cells)
        assert ["Assessment", "0b0e8f4e-5b7a-4bd5-9a43-2f9d7f0ad001"] in cells

    def test_quotes_commas_and_newlines_stay_inside_one_cell(self) -> None:
        name = 'a,"b"\nc'
        cells = csv_cells(build_csv(document([server_doc(name)]), generated_at=GENERATED_AT))
        header_index = next(i for i, row in enumerate(cells) if row[:1] == ["Server"])
        assert cells[header_index + 1][0] == name
        assert len(cells[header_index + 1]) == len(cells[header_index])

    def test_control_characters_are_replaced(self) -> None:
        cells = csv_cells(
            build_csv(document([server_doc("a\x00b\x07c")]), generated_at=GENERATED_AT)
        )
        assert any(row[:1] == ["a?b?c"] for row in cells)

    def test_sections_and_findings(self) -> None:
        servers = [
            server_doc("a", notes=["cpu_utilisation_missing", "os_unrecognised"]),
            server_doc("b", status="no_fit", notes=["exceeds_largest_instance"]),
            server_doc("c", notes=["cpu_utilisation_missing"]),
        ]
        cells = csv_cells(
            build_csv(document(servers, is_complete=False), generated_at=GENERATED_AT)
        )
        values = {row[0]: row[1] for row in cells if len(row) == 2}
        assert values["Servers: Sized"] == "2"
        assert values["Servers: No fit"] == "1"
        assert values["CPU utilisation missing: sized on allocated vCPU"] == "2"
        assert values["Totals exclude servers that could not be sized"] == "yes"
        assert values["Current monthly cost"] == "1000.00 USD"

    def test_output_is_deterministic(self) -> None:
        doc = document()
        assert build_csv(doc, generated_at=GENERATED_AT) == build_csv(
            doc, generated_at=GENERATED_AT
        )


# ---------------------------------------------------------------------------
# PDF


INJECTIONS = [
    ") Tj ET BT /F1 99 Tf 0 0 Td (pwned",
    "x) Tj ET\nBT /F2 50 Tf (y",
    "\\) Tj ET (",
    "\\\\) Tj (",
    "(nested (parens) here)",
    "unbalanced ((((",
    "))))",
    "line\nbreak) Tj",
    "cr\rbreak",
    "endstream endobj 9 0 obj",
    "%comment) Tj",
    "<</JS (app.alert(1))>>",
    "\x00\x01\x1f",
    "\u2028sep\u2029",
]


def _strings(data: bytes) -> list[bytes]:
    return [text for _, _, text in pdf_text_runs(data)]


class TestPdfInjection:
    @pytest.mark.parametrize("payload", INJECTIONS)
    def test_untrusted_strings_cannot_add_operators(self, payload: str) -> None:
        doc = document([server_doc(payload, os=payload, notes=[payload], status="no_fit")])
        data = build_pdf(doc, generated_at=GENERATED_AT)
        runs = pdf_text_runs(data)  # every line must be exactly one text run or the shading
        sizes = {size for _, size, _ in runs}
        assert sizes <= {16, 12, 9, 8, 7.5, 7}, sizes
        assert all(font in ("F1", "F2") for font, _, _ in runs)

    @pytest.mark.parametrize("payload", INJECTIONS)
    def test_the_text_is_shown_not_executed(self, payload: str) -> None:
        name = payload[:12]
        data = build_pdf(document([server_doc(name)]), generated_at=GENERATED_AT)
        expected = "".join(
            " " if c in "\u2028\u2029" else ("?" if ord(c) < 0x20 else c) for c in name
        ).encode("cp1252")
        assert expected in _strings(data)

    def test_non_latin_text_is_replaced_safely(self) -> None:
        name = "серверż漢字€é😀"
        data = build_pdf(document([server_doc(name)]), generated_at=GENERATED_AT)
        assert "?????????€é?" in pdf_text(data)  # "ż" is not in WinAnsi; € and é are

    def test_the_content_streams_are_printable_ascii(self) -> None:
        doc = document([server_doc("é€\x00(\\)")])
        for stream in pdf_streams(build_pdf(doc, generated_at=GENERATED_AT)):
            assert all(0x20 <= b <= 0x7E or b == 0x0A for b in stream)

    def test_long_names_are_truncated_within_their_column(self) -> None:
        name = "W" * 200
        data = build_pdf(document([server_doc(name)]), generated_at=GENERATED_AT)
        shown = [t for t in pdf_text(data) if t.startswith("WW")]
        assert shown and all(t.endswith("...") and len(t) < 30 for t in shown)

    def test_title_in_the_info_dictionary_is_escaped(self) -> None:
        data = build_pdf(document(), generated_at=GENERATED_AT)
        assert b"/Title (MigrateIQ assessment " in pdf_objects(data)[5]


class TestPdfStructure:
    def test_cross_reference_table_and_streams_are_exact(self) -> None:
        data = build_pdf(document(), generated_at=GENERATED_AT)
        objects = pdf_objects(data)
        assert b"/BaseFont /Helvetica " in objects[3]
        assert b"/BaseFont /Helvetica-Bold " in objects[4]
        assert len(pdf_streams(data)) == 1

    def test_content(self) -> None:
        doc = document(assessment_id="0b0e8f4e-5b7a-4bd5-9a43-2f9d7f0ad001")
        text = pdf_text(build_pdf(doc, generated_at=GENERATED_AT))
        for expected in (
            "MigrateIQ migration assessment",
            "0b0e8f4e-5b7a-4bd5-9a43-2f9d7f0ad001",
            "2026-12-17 09:30 UTC",
            "AWS Price List",
            "Total cost of ownership",
            "Readiness findings",
            "Sizing",
            "1000.00 USD",
            "srv-0",
            "m.xlarge",
            "150.16",
        ):
            assert expected in text, expected

    def test_many_servers_paginate_with_a_header_on_every_page(self) -> None:
        servers = [server_doc(f"srv-{n:04d}") for n in range(300)]
        data = build_pdf(document(servers), generated_at=GENERATED_AT)
        streams = pdf_streams(data)
        assert len(streams) > 4
        total = len(streams)
        for number, stream in enumerate(streams, start=1):
            assert f"page {number} of {total}".encode() in stream
        # Every page after the first holds table rows and so repeats the bold header.
        for stream in streams[1:-1]:
            assert b"/F2 7.5 Tf" in stream and b"(Server) Tj" in stream
        names = [t for t in pdf_text(data) if t.startswith("srv-")]
        assert names == [f"srv-{n:04d}" for n in range(300)]

    def test_five_thousand_servers(self) -> None:
        servers = [server_doc(f"srv-{n}") for n in range(5000)]
        data = build_pdf(document(servers), generated_at=GENERATED_AT)
        assert len(data) < 3_000_000
        assert len(pdf_streams(data)) > 50

    def test_output_is_deterministic(self) -> None:
        doc = document()
        first = build_pdf(doc, generated_at=GENERATED_AT)
        assert first == build_pdf(doc, generated_at=GENERATED_AT)
