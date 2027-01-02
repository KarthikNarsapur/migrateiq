"""core/report.py: rule 13 refusal, rule 6 formula escaping and PDF string injection."""

from __future__ import annotations

import csv
import io
import re
import time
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
    DISCLAIMER,
    FORMULA_TRIGGERS,
    MAX_REPORT_SERVERS,
    MAX_TEXT_LENGTH,
    NOT_CHECKED,
    NOTE_TEXT,
    PDF_CONTENT_TYPE,
    ReportDataError,
    ReportRefusedError,
    _csv_bytes,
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
        assert row["Required memory GiB"] == "10.00"
        assert row["Required vCPU"] == "250.00"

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


class TestOtherSeparators:
    """A spreadsheet that takes `;` or a tab for the separator ignores our quotes, so a part of a
    cell can become a cell."""

    @pytest.mark.parametrize(
        ("value", "safe"),
        [
            ("a;=1+1", "a;'=1+1"),
            ("a; =1", "a; '=1"),
            ("a;;-1;+2", "a;;'-1;'+2"),
            ('a;"=1+1&', "a;\"'=1+1&"),  # written as `a;""=1+1&`, which is `=1+1&`
            ("a;\u200b@x", "a;\u200b'@x"),
            ("a;\uff1d1", "a;'\uff1d1"),
            ("a\t=1", "a\t'=1"),
            ("a\n=1", "a\n'=1"),
            ("a\r\n=1", "a\r\n'=1"),
            ("=1;=2", "'=1;'=2"),
            ("\t=1", "'\t'=1"),
            (";=1", ";'=1"),
        ],
    )
    def test_a_formula_after_a_separator_gets_a_quote(self, value: str, safe: str) -> None:
        cells = csv_cells(_csv_bytes([(value, value)]))
        assert cells == [[safe, safe]]

    @pytest.mark.parametrize("separator", [";", "\t"])
    def test_no_cell_is_a_formula_when_read_with_that_separator(self, separator: str) -> None:
        names = [f"a{separator}{more}=1+1" for more in ("", " ", '"', '""', "\n", "\r\n")]
        text = _csv_bytes([(name, "x", name) for name in names]).decode("utf-8-sig")
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
        cells = [cell.strip() for row in rows for cell in row]
        assert len(cells) > len(names)
        assert not [cell for cell in cells if cell[:1] in FORMULA_TRIGGERS]

    @pytest.mark.parametrize(
        "value",
        ["web-01;db-02", "a; b", "Red Hat; 9.4", "a,=1", "a b=c", "a|b-c", "x;y=1", "-", "a;'=1"],
    )
    def test_normal_names_stay_as_they_are(self, value: str) -> None:
        plain = "'-" if value == "-" else value
        assert csv_cells(_csv_bytes([(value,)])) == [[plain]]


class TestSource:
    def test_both_reports_say_beside_the_totals_that_nobody_checked_the_figures(self) -> None:
        reports = build_reports(document(), generated_at=GENERATED_AT)
        text = " ".join(pdf_text(reports.pdf))
        assert text.index("Total cost of ownership") < text.index(NOT_CHECKED)
        assert text.index(NOT_CHECKED) < text.index("Current monthly cost")
        rows = csv_cells(reports.csv)
        place = rows.index([NOT_CHECKED])
        assert rows[place - 1][0] == "Total cost of ownership"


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
        # After a tab or a line break there is one more quote, in front of the sign.
        inside = re.sub(r"([\t\r\n])([=+@-])", r"\1'\2", payload)
        assert row[0] == "'" + inside.replace("\x0b", "?")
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

    def test_licence_and_os_counts_are_in_the_summary(self) -> None:
        servers = [server_doc("a", notes=["database_licence_not_priced"])]
        doc = document(servers, servers_licence_not_priced=4, servers_os_unrecognised=2)
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        values = {row[0]: row[1] for row in cells if len(row) == 2}
        assert values["Servers with a licence not priced"] == "4"
        assert values["Servers with an unrecognised operating system"] == "2"
        assert (
            values["SQL Server or Oracle Database licence not included (detected from the VM name)"]
            == "1"
        )

    def test_older_results_without_the_counts_still_build(self) -> None:
        cells = csv_cells(build_csv(document(), generated_at=GENERATED_AT))
        values = {row[0]: row[1] for row in cells if len(row) == 2}
        assert values["Servers with a licence not priced"] == ""

    def test_the_disclaimer_names_oracle_and_no_stale_note_text_remains(self) -> None:
        from migrateiq.core import report

        assert "Oracle Database" in report.DISCLAIMER
        assert "family_fallback" not in report.NOTE_TEXT

    def test_output_is_deterministic(self) -> None:
        doc = document()
        assert build_csv(doc, generated_at=GENERATED_AT) == build_csv(
            doc, generated_at=GENERATED_AT
        )


class TestSavingsPlanUnavailable:
    """Servers without a Savings Plan rate: no Savings Plan figure anywhere, only the reason."""

    REASON = "AWS publishes Savings Plan rates outside the Price List API"
    SP_LABELS = (
        "AWS monthly cost, 1-year Compute Savings Plan",
        "Monthly saving, 1-year Savings Plan",
        "Annual saving, 1-year Savings Plan",
        "Saving, 1-year Savings Plan",
    )

    def _unavailable(self) -> dict[str, Any]:
        return document(
            [server_doc(f"s{n}", one_year_sp_monthly=None) for n in range(2)],
            aws_one_year_sp_monthly=None,
            saving_one_year_sp_monthly=None,
            saving_one_year_sp_pct=None,
            saving_one_year_sp_annual=None,
            cheaper_on_aws_one_year_sp=None,
            savings_plan_available=False,
            servers_without_sp_rate=2,
        )

    def _legacy(self) -> dict[str, Any]:
        """Stored earlier: on-demand numbers sitting under the Savings Plan names."""
        return document(
            [server_doc(f"s{n}", one_year_sp_monthly="123.45") for n in range(2)],
            aws_one_year_sp_monthly="777.77",
            saving_one_year_sp_monthly="222.23",
            saving_one_year_sp_pct="22.22",
            saving_one_year_sp_annual="2666.76",
            servers_without_sp_rate=2,
        )

    @pytest.mark.parametrize("make", ["_unavailable", "_legacy"])
    def test_csv_says_not_available_and_shows_no_figure(self, make: str) -> None:
        cells = csv_cells(build_csv(getattr(self, make)(), generated_at=GENERATED_AT))
        values = {row[0]: row[1] for row in cells if len(row) == 2}
        for label in self.SP_LABELS:
            assert values[label] == "Not available", label
        assert self.REASON in values["Savings Plan figures: not available"]
        assert values["Servers without a Savings Plan rate"] == "2"
        flat = "".join(cell for row in cells for cell in row)
        for figure in ("777.77", "222.23", "22.22", "2666.76", "123.45", "322.65"):
            assert figure not in flat
        header = next(
            row for row in cells if "1-year Savings Plan monthly (storage included)" in row
        )
        column = header.index("1-year Savings Plan monthly (storage included)")
        rows = [row for row in cells if row[:1] in (["s0"], ["s1"])]
        assert rows and all(row[column] == "Not available" for row in rows)

    @pytest.mark.parametrize("make", ["_unavailable", "_legacy"])
    def test_pdf_says_not_available_and_shows_no_figure(self, make: str) -> None:
        runs = pdf_text(build_pdf(getattr(self, make)(), generated_at=GENERATED_AT))
        text = " ".join(runs)
        assert "Not available" in runs
        assert self.REASON in text
        for figure in ("777.77", "222.23", "22.22", "2666.76", "123.45"):
            assert figure not in text

    def test_available_figures_are_still_shown(self) -> None:
        doc = document()
        values = {
            row[0]: row[1]
            for row in csv_cells(build_csv(doc, generated_at=GENERATED_AT))
            if len(row) == 2
        }
        assert values["AWS monthly cost, 1-year Compute Savings Plan"] == "322.65 USD"
        assert values["Saving, 1-year Savings Plan"] == "67.74 %"
        assert "Savings Plan figures: not available" not in values
        runs = pdf_text(build_pdf(doc, generated_at=GENERATED_AT))
        assert "322.65 USD" in runs
        assert "Not available" not in runs

    def test_a_real_worker_document_without_rates_has_no_savings_plan_numbers(self) -> None:
        doc = _real_document(StaticProvider(savings_plan=False))
        assert doc["tco"]["aws_one_year_sp_monthly"] is None
        assert doc["tco"]["savings_plan_available"] is False
        assert all(s["one_year_sp_monthly"] is None for s in doc["servers"])
        assert doc["tco"]["servers_without_sp_rate"] == 3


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
        assert len(shown) == 2 and all(len(t) < 30 for t in shown)  # two lines, the last one cut
        assert shown[1].endswith("...")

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


# ---------------------------------------------------------------------------
# Review round: real worker output with fractional figures, performance, Unicode edge cases


RVTOOLS_HEADERS = [
    "VM",
    "Powerstate",
    "Template",
    "CPUs",
    "Memory",
    "Provisioned MiB",
    "In use MiB",
    "OS according to the configuration file",
    "VM UUID",
]


def _documents_from(servers: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    report = size_servers(servers, make_presentable(monkeypatch))
    tco = compute_tco(Decimal("1000.00"), report)
    assert tco.customer_presentable is True
    return result_document("0b0e8f4e-5b7a-4bd5-9a43-2f9d7f0ad001", servers, report, tco)


def _server_row(cells: list[list[str]], index: int = 0) -> dict[str, str]:
    header = next(i for i, row in enumerate(cells) if row[:1] == ["Server"])
    return dict(zip(cells[header], cells[header + 1 + index], strict=True))


class TestRealWorkerFigures:
    """The worker writes required capacity as str(Decimal.normalize()), with many decimals."""

    def test_fractional_utilisation_from_a_csv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rows = [csv_row("a", vcpu="3", memory_gb="3.808594", cpu="33.333333", memory="47.123456")]
        parsed = inventory.parse_csv(to_csv(rows))
        assert not parsed.errors and parsed.file_error is None
        doc = _documents_from(parsed.servers, monkeypatch)
        assert len(doc["servers"][0]["required_vcpu"].split(".")[1]) > 6  # the case that broke
        reports = build_reports(doc, generated_at=GENERATED_AT)
        row = _server_row(csv_cells(reports.csv))
        assert row["Required vCPU"] == "1.25"
        assert row["Memory GiB"] == "3.81"
        assert "3.81" in pdf_text(reports.pdf)  # the PDF table shows memory, not required vCPU

    @pytest.mark.parametrize(
        ("mib", "shown"), [(3900, "3.81"), (2047, "2.00"), (16384, "16.00"), (256, "0.25")]
    )
    def test_rvtools_memory_in_mib(
        self, monkeypatch: pytest.MonkeyPatch, mib: int, shown: str
    ) -> None:
        from xlsx_builders import build_workbook

        row = ["vm-1", "poweredOn", False, 2, mib, 102400, 51200, "Ubuntu Linux (64-bit)", "u-0"]
        parsed = inventory.parse_rvtools_xlsx(build_workbook([row], headers=RVTOOLS_HEADERS))
        assert not parsed.errors and parsed.file_error is None
        doc = _documents_from(parsed.servers, monkeypatch)
        reports = build_reports(doc, generated_at=GENERATED_AT)
        server = _server_row(csv_cells(reports.csv))
        assert server["Memory GiB"] == shown
        assert server["Required memory GiB"] == shown

    @pytest.mark.parametrize("vcpu", ["1", "3", "7", "1024"])
    @pytest.mark.parametrize("memory", ["0.25", "0.333333", "3.808594", "1.999023", "24576"])
    @pytest.mark.parametrize("utilisation", ["", "0", "0.000001", "12.345678", "99.999999", "100"])
    @pytest.mark.parametrize("storage", ["0", "0.000001", "999999.999999", "1000000"])
    def test_sweep_of_the_parsers_accepted_ranges(
        self,
        monkeypatch: pytest.MonkeyPatch,
        vcpu: str,
        memory: str,
        utilisation: str,
        storage: str,
    ) -> None:
        rows = [csv_row("s", vcpu=vcpu, memory_gb=memory, storage_gb=storage,
                        cpu=utilisation, memory=utilisation)]  # fmt: skip
        parsed = inventory.parse_csv(to_csv(rows))
        assert not parsed.errors and parsed.file_error is None
        reports = build_reports(
            _documents_from(parsed.servers, monkeypatch), generated_at=GENERATED_AT
        )
        server = _server_row(csv_cells(reports.csv))
        for column in ("Memory GiB", "Storage GiB", "Required vCPU", "Required memory GiB"):
            value = server[column]
            assert re.fullmatch(r"[0-9]+\.[0-9]{2}", value), (column, value)

    @pytest.mark.parametrize(
        ("raw", "shown"),
        [("1.19999988", "1.20"), ("1.9990234375", "2.00"), ("3.80859375", "3.81"), (2, "2.00")],
    )
    def test_capacities_are_shown_with_two_decimals(self, raw: Any, shown: str) -> None:
        doc = document(
            [server_doc(required_vcpu=raw, required_memory_gb=raw, memory_gb=3.80859375)]
        )
        row = _server_row(csv_cells(build_csv(doc, generated_at=GENERATED_AT)))
        assert row["Required vCPU"] == shown and row["Required memory GiB"] == shown
        assert row["Memory GiB"] == "3.81"

    @pytest.mark.parametrize(
        "value",
        [
            "1E+999",
            "1" * 41,
            "1E-50",
            "Infinity",
            "-Infinity",
            "sNaN",
            "1_000",
            "١٢",
            "0x10",
            "1e5",
        ],
    )
    def test_unbounded_or_odd_numbers_are_refused(self, value: str) -> None:
        with pytest.raises(ReportDataError):
            build_reports(document([server_doc(required_vcpu=value)]), generated_at=GENERATED_AT)

    def test_money_is_never_a_float(self) -> None:
        with pytest.raises(ReportDataError):
            build_reports(document([server_doc(on_demand_monthly=1.5)]), generated_at=GENERATED_AT)


class TestProgress:
    def test_on_progress_runs_between_the_steps_and_can_stop_them(self) -> None:
        calls: list[int] = []
        build_reports(document(), generated_at=GENERATED_AT, on_progress=lambda: calls.append(1))
        assert len(calls) == 3

        class StopError(Exception):
            pass

        def stop() -> None:
            raise StopError

        with pytest.raises(StopError):
            build_reports(document(), generated_at=GENERATED_AT, on_progress=stop)


@pytest.mark.benchmark
class TestWorstCasePerformance:
    def test_five_thousand_rows_of_maximum_length_wide_text(self) -> None:
        servers = [
            server_doc(("W" * 255) + str(n % 10), os="@" * 256, notes=list(NOTE_TEXT))
            for n in range(MAX_REPORT_SERVERS)
        ]
        started = time.perf_counter()
        reports = build_reports(document(servers), generated_at=GENERATED_AT)
        elapsed = time.perf_counter() - started
        assert elapsed < 6, f"{elapsed:.1f} s"  # about 1.6 s on a developer machine
        assert len(reports.pdf) < 5_000_000


class TestUnicodeEdgeCases:
    @pytest.mark.parametrize(
        "value",
        [
            "\u0301=1",  # combining acute accent in front
            "\u0301\u0308 +1",
            "\u22121",  # minus sign
            "\ufe621",  # small plus sign
            "\ufe631",  # small hyphen-minus
            " \u2212x",
        ],
    )
    def test_more_formula_triggers(self, value: str) -> None:
        assert neutralise_cell(value) == "'" + value

    @pytest.mark.parametrize(
        "control", ["\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067",
                    "\u2068", "\u2069", "\u200e", "\u200f"],
    )  # fmt: skip
    def test_bidi_controls_are_replaced_in_both_formats(self, control: str) -> None:
        name = f"ab{control}cd"
        reports = build_reports(document([server_doc(name)]), generated_at=GENERATED_AT)
        assert _server_row(csv_cells(reports.csv))["Server"] == "ab?cd"
        assert "ab?cd" in pdf_text(reports.pdf)
        assert control not in reports.csv.decode("utf-8")

    def test_a_bidi_control_in_front_of_a_formula_is_still_neutralised(self) -> None:
        reports = build_reports(document([server_doc("\u202e=1+1")]), generated_at=GENERATED_AT)
        assert _server_row(csv_cells(reports.csv))["Server"] == "'?=1+1"


class TestStreamLayout:
    def test_length_excludes_the_end_of_line_before_endstream(self) -> None:
        data = build_pdf(document(), generated_at=GENERATED_AT)
        for stream in pdf_streams(data):  # pdf_streams checks body == stream + b"\nendstream"
            assert not stream.endswith(b"\n")


class TestNothingIsCutOff:
    """Our own words reach the reader whole, in both formats (seen cut off on dev, 2026-12-22)."""

    @pytest.fixture
    def doc(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        doc = _real_document(make_presentable(monkeypatch))
        doc["servers"][0]["os"] = "Red Hat Enterprise Linux 8 (64-bit)"
        doc["servers"][0]["notes"] = list(NOTE_TEXT)
        doc["tco"]["savings_plan_available"] = False
        assert max(len(a["text"]) for a in doc["assumptions"]) > MAX_TEXT_LENGTH
        return doc

    def test_csv(self, doc: dict[str, Any]) -> None:
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        shown = {cell for row in cells for cell in row}
        for assumption in doc["assumptions"]:
            assert assumption["text"] in shown
        assert DISCLAIMER in shown
        assert "; ".join(NOTE_TEXT.values()) in shown

    def test_pdf(self, doc: dict[str, Any]) -> None:
        runs = pdf_text(build_pdf(doc, generated_at=GENERATED_AT))
        # A paragraph may go on to the next page: the footer between its lines is not part of it.
        footer = re.compile(r"MigrateIQ assessment \S+ - page [0-9]+ of [0-9]+")
        runs = [run for run in runs if not footer.fullmatch(run)]
        assert [run for run in runs if run.endswith("...")] == []
        text = " ".join(" ".join(runs).split())
        for words in (*(a["text"] for a in doc["assumptions"]), DISCLAIMER, *NOTE_TEXT.values()):
            assert words in text
        for title in ("vCPU", "Mem GiB", "On-Demand/mo", "1-yr SP/mo"):
            assert title in runs

    def test_inventory_text_is_still_bounded(self) -> None:
        cells = csv_cells(build_csv(document([server_doc("n" * 900)]), generated_at=GENERATED_AT))
        assert _server_row(cells)["Server"] == "n" * MAX_TEXT_LENGTH

    def test_a_wrapped_row_at_the_end_of_a_page_stays_whole(self) -> None:
        long = "Microsoft Windows Server 2019 Datacenter (64-bit)"
        servers = [server_doc(f"srv-{n:03d}", os=long) for n in range(120)]
        data = build_pdf(document(servers), generated_at=GENERATED_AT)
        assert len(pdf_streams(data)) > 2
        for stream in pdf_streams(data):
            heights = [float(m) for m in re.findall(rb" ([0-9.]+) Td ", stream)]
            assert min(heights) >= 40
            body = [h for h in heights if h != 40]
            assert min(body) >= 64 - 5
            assert stream.count(b"(Microsoft Windows") == stream.count(b"(srv-")
            assert stream.count(b"(\\(64-bit\\)") == stream.count(b"(srv-")

    @pytest.mark.parametrize(
        "name",
        [
            "Microsoft Windows Server 2016 or later (64-bit)",
            "Microsoft Windows Server 2019 Datacenter (64-bit)",
            "Red Hat Enterprise Linux 8 (64-bit)",
            "SUSE Linux Enterprise 15 (64-bit)",
        ],
    )
    def test_common_operating_systems_are_whole(self, name: str) -> None:
        runs = pdf_text(build_pdf(document([server_doc(os=name)]), generated_at=GENERATED_AT))
        assert name in " ".join(runs)
        assert not any(run.endswith("...") for run in runs)

    def test_names_that_differ_late_can_be_told_apart(self) -> None:
        names = [f"prod-app-server-mumbai-{n:02d}.corp" for n in (1, 2)]
        servers = [server_doc(name) for name in names]
        text = "".join(pdf_text(build_pdf(document(servers), generated_at=GENERATED_AT)))
        assert all(name in text for name in names)

    def test_wrapping_does_not_depend_on_the_spacing(self) -> None:
        servers = [server_doc("i " * 128, os="i " * 128) for _ in range(MAX_REPORT_SERVERS)]
        start = time.perf_counter()
        build_reports(document(servers), generated_at=GENERATED_AT)
        assert time.perf_counter() - start < 15  # 240 s is the worker's budget
