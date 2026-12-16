"""RVTools xlsx parsing, including hostile workbooks.

Every hostile file is generated in memory by xlsx_builders. Nothing malicious is committed.
"""

from __future__ import annotations

import io
import random
import re
import time
from typing import Any

import openpyxl
import pytest
from defusedxml.common import DefusedXmlException
from openpyxl.worksheet.formula import ArrayFormula

from core_helpers import assert_result_well_formed
from migrateiq.core import _xlsx_safety, inventory
from migrateiq.core.inventory import (
    MAX_ROWS,
    ColumnConfigError,
    Environment,
    RvToolsColumns,
    load_rvtools_columns,
    parse_rvtools_xlsx,
)
from xlsx_builders import (
    ENTITY_BOMB,
    RVTOOLS_HEADERS,
    build_workbook,
    build_workbook_with_formula_on_another_sheet,
    build_workbook_with_string_cell,
    duplicate_member_zip,
    lie_about_size,
    mark_encrypted,
    members,
    rewrite_zip,
    rvtools_row,
    with_prefix,
    with_sheet_xml,
    xxe_prefix,
    zeros_member_zip,
    zip_of,
)


def _error_code(result: Any) -> str | None:
    return result.file_error.code if result.file_error else None


# ---------------------------------------------------------------------------
# Valid workbooks
# ---------------------------------------------------------------------------


class TestValidWorkbooks:
    def test_rvtools_style_vinfo_sheet(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook(
                [
                    rvtools_row("web-01", cpus=4, memory_mib=16384, disk_mib=102400),
                    rvtools_row(
                        "db-01",
                        cpus=8,
                        memory_mib=65536,
                        disk_mib=512000,
                        os_config="Microsoft Windows Server 2022 (64-bit)",
                    ),
                ]
            )
        )
        assert result.ok
        first, second = result.servers
        assert (first.name, first.vcpu) == ("web-01", 4)
        assert first.memory_gb == 16.0  # MiB converted to GB
        assert first.storage_gb == 100.0
        assert first.os == "Red Hat Enterprise Linux 9 (64-bit)"
        assert second.os.startswith("Microsoft Windows")

    def test_vinfo_has_no_utilisation_so_it_is_unknown(self) -> None:
        server = parse_rvtools_xlsx(build_workbook()).servers[0]
        assert server.cpu_utilisation_pct is None
        assert server.memory_utilisation_pct is None
        assert server.environment is Environment.UNSPECIFIED

    def test_os_falls_back_to_the_second_column_per_row(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row(os_config="", os_tools="Ubuntu Linux (64-bit)")])
        )
        assert result.servers[0].os == "Ubuntu Linux (64-bit)"

    @pytest.mark.parametrize("flag", [True, "True", "true", "TRUE", 1])
    def test_template_rows_are_skipped_and_counted(self, flag: Any) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row("t", template=flag), rvtools_row("v")])
        )
        assert [s.name for s in result.servers] == ["v"]
        assert result.skipped_rows == 1

    def test_numbers_stored_as_text_or_floats_are_accepted(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row(cpus="4", memory_mib=16384.0, disk_mib="102400")])
        )
        assert result.ok
        assert result.servers[0].vcpu == 4

    def test_row_numbers_in_errors_match_the_spreadsheet(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row("ok"), rvtools_row("bad", cpus=0), rvtools_row("ok2")])
        )
        assert [s.name for s in result.servers] == ["ok", "ok2"]
        assert [(e.row, e.column) for e in result.errors] == [(3, "vcpu")]

    def test_hidden_columns_beyond_the_header_are_not_read(self) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "vInfo"
        ws.append(RVTOOLS_HEADERS)
        ws.append(rvtools_row())
        ws["Z2"] = "stray"
        buffer = io.BytesIO()
        wb.save(buffer)
        assert parse_rvtools_xlsx(buffer.getvalue()).ok


# ---------------------------------------------------------------------------
# Data-driven column aliases
# ---------------------------------------------------------------------------


class TestColumnAliases:
    def test_default_aliases_load_from_the_packaged_data_file(self) -> None:
        columns = load_rvtools_columns()
        assert {"name", "vcpu", "memory", "storage", "os"} <= set(columns.required_fields)
        assert "VM" in columns.aliases_for("name")

    def test_a_custom_alias_list_changes_what_is_recognised(self) -> None:
        columns = RvToolsColumns.from_mapping(
            {
                "version": 1,
                "fields": {
                    "name": {"required": True, "aliases": ["Hostname"]},
                    "vcpu": {"required": True, "aliases": ["Cores"]},
                    "memory": {"required": True, "aliases": ["RAM MiB"], "divisor": 1024},
                    "storage": {"required": True, "aliases": ["Disk MiB"], "divisor": 1024},
                    "os": {"required": True, "aliases": ["Guest OS"]},
                    "template": {"required": False, "aliases": ["Is Template"]},
                },
            }
        )
        data = build_workbook(
            [["h1", 2, 4096, 20480, "Debian 12", False]],
            headers=["Hostname", "Cores", "RAM MiB", "Disk MiB", "Guest OS", "Is Template"],
        )
        result = parse_rvtools_xlsx(data, columns=columns)
        assert result.ok
        assert result.servers[0].memory_gb == 4.0
        # The default aliases do not match this workbook.
        assert _error_code(parse_rvtools_xlsx(data)) == "missing_required_columns"

    def test_aliases_are_matched_ignoring_case_and_spacing(self) -> None:
        headers = [
            "  vm ",
            "POWERSTATE",
            "template",
            "cpus",
            " MEMORY",
            "total  disk capacity mib",
            "OS according to the CONFIGURATION file",
            "os according to the vmware tools",
        ]
        assert parse_rvtools_xlsx(build_workbook(headers=headers)).ok

    def test_missing_required_columns_are_named_in_a_file_level_error(self) -> None:
        headers = [h for h in RVTOOLS_HEADERS if h not in ("CPUs", "Memory")]
        rows = [[v for v, h in zip(rvtools_row(), RVTOOLS_HEADERS, strict=True) if h in headers]]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=headers))
        assert result.servers == ()
        assert result.file_error is not None
        assert result.file_error.code == "missing_required_columns"
        assert result.file_error.missing_columns == ("vcpu", "memory")
        assert "CPUs" in result.file_error.message  # the accepted header names are listed
        assert "Memory" in result.file_error.message

    def test_the_error_names_only_our_own_column_names_not_file_content(self) -> None:
        marker = "UNIQUE-HEADER-MARKER-77"
        headers = [marker if h == "CPUs" else h for h in RVTOOLS_HEADERS]
        result = parse_rvtools_xlsx(build_workbook(headers=headers))
        assert result.file_error is not None
        assert marker not in repr(result)

    @pytest.mark.parametrize(
        "mapping",
        [
            {},
            {"version": 1},
            {"version": 1, "fields": {}},
            {"version": 2, "fields": {"name": {"required": True, "aliases": ["VM"]}}},
            {"version": 1, "fields": {"nope": {"required": True, "aliases": ["x"]}}},
            {"version": 1, "fields": {"name": {"required": True, "aliases": []}}},
            {"version": 1, "fields": {"name": {"required": True, "aliases": [""]}}},
            {"version": 1, "fields": {"name": {"required": True, "aliases": [1]}}},
            {"version": 1, "fields": {"name": {"required": "yes", "aliases": ["VM"]}}},
            {
                "version": 1,
                "fields": {"memory": {"required": True, "aliases": ["M"], "divisor": 0}},
            },
            {"version": 1, "fields": {"name": {"required": True, "aliases": ["VM"], "extra": 1}}},
            {
                "version": 1,
                "fields": {
                    "name": {"required": True, "aliases": ["Same"]},
                    "os": {"required": True, "aliases": ["same "]},
                },
            },
        ],
    )
    def test_invalid_alias_data_is_rejected_when_loaded(self, mapping: Any) -> None:
        with pytest.raises(ColumnConfigError):
            RvToolsColumns.from_mapping(mapping)


# ---------------------------------------------------------------------------
# File-level problems
# ---------------------------------------------------------------------------


class TestFileLevelErrors:
    @pytest.mark.parametrize("sheet", ["Sheet1", "vinfo", "VInfo", "vInfo ", "Summary"])
    def test_wrong_sheet_name(self, sheet: str) -> None:
        result = parse_rvtools_xlsx(build_workbook(sheet=sheet))
        assert _error_code(result) == "sheet_not_found"
        assert result.servers == ()
        assert sheet.strip() not in result.file_error.message or sheet == "vInfo "

    def test_the_data_must_be_on_the_vinfo_sheet(self) -> None:
        result = parse_rvtools_xlsx(build_workbook(sheet="Summary", extra_sheets=["vInfo"]))
        assert _error_code(result) == "empty_file"

    def test_empty_and_non_workbook_input(self) -> None:
        assert _error_code(parse_rvtools_xlsx(b"")) == "empty_file"
        assert _error_code(parse_rvtools_xlsx(b"name,os\nweb,linux\n")) == "not_an_xlsx"
        assert _error_code(parse_rvtools_xlsx("text")) == "invalid_input"  # type: ignore[arg-type]
        assert _error_code(parse_rvtools_xlsx(None)) == "invalid_input"  # type: ignore[arg-type]

    def test_legacy_xls_and_encrypted_office_files_are_unsupported(self) -> None:
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600
        assert _error_code(parse_rvtools_xlsx(ole)) == "unsupported_format"

    def test_header_only_sheet(self) -> None:
        assert _error_code(parse_rvtools_xlsx(build_workbook([]))) == "no_data_rows"


# ---------------------------------------------------------------------------
# Formulas and text injection
# ---------------------------------------------------------------------------


class TestFormulas:
    @pytest.mark.parametrize(
        "formula",
        [
            "=1+1",
            "=cmd|' /C calc'!A0",
            '=HYPERLINK("http://evil.example","x")',
            "=SUM(A1:A3)",
            '=DDE("cmd";"/C calc";"x")',
        ],
    )
    def test_formula_cells_reject_the_whole_file(self, formula: str) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(name=formula)]))
        assert _error_code(result) == "formulas_not_allowed"
        assert result.servers == ()
        assert formula not in repr(result)

    def test_formula_in_a_numeric_column(self) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(cpus="=2+2")]))
        assert _error_code(result) == "formulas_not_allowed"

    def test_formula_in_the_header(self) -> None:
        headers = ["=1+1", *RVTOOLS_HEADERS[1:]]
        assert (
            _error_code(parse_rvtools_xlsx(build_workbook(headers=headers)))
            == "formulas_not_allowed"
        )

    def test_formula_in_a_column_the_parser_does_not_use(self) -> None:
        headers = [*RVTOOLS_HEADERS, "Annotation"]
        result = parse_rvtools_xlsx(build_workbook([[*rvtools_row(), "=1+1"]], headers=headers))
        assert _error_code(result) == "formulas_not_allowed"

    def test_array_formula(self) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "vInfo"
        ws.append(RVTOOLS_HEADERS)
        ws.append(rvtools_row())
        ws["A2"] = ArrayFormula("A2", "=1+1")
        buffer = io.BytesIO()
        wb.save(buffer)
        assert _error_code(parse_rvtools_xlsx(buffer.getvalue())) == "formulas_not_allowed"

    @pytest.mark.parametrize(
        "text", ["=1+1", "+1+1", "-2+3", "@SUM(A1)", "\t=1", "\r=1", " =1", "\u00a0=1"]
    )
    def test_text_cells_that_look_like_formulas_are_rejected_per_row(self, text: str) -> None:
        data = build_workbook_with_string_cell(text)
        result = parse_rvtools_xlsx(data)
        assert result.servers == ()
        assert [(e.row, e.column, e.code) for e in result.errors] == [(2, "name", "formula_like")]
        assert result.file_error is None

    def test_characters_inside_text_are_fine(self) -> None:
        assert parse_rvtools_xlsx(build_workbook([rvtools_row(name="web=01+a@b-c")])).ok


class TestFormulasAreRejectedAtArchiveLevel:
    """Formulas are found in the worksheet XML before any cell is read, wherever they sit."""

    @pytest.mark.parametrize(
        "element",
        [
            "<f>1+1</f>",
            '<f t="shared" ref="A2:A9" si="0">1+1</f>',
            '<f t="shared" si="0"/>',
            '<f t="array" ref="A2">1+1</f>',
            '<f t="dataTable" ref="A2" dt2D="1"/>',
            "<x:f>1+1</x:f>",
            "<ns0:f t='array'>1+1</ns0:f>",
            "<f\n>1+1</f>",
        ],
    )
    def test_every_form_of_the_formula_element(self, element: str) -> None:
        data = with_sheet_xml(
            build_workbook(),
            lambda xml: xml.replace(
                "</sheetData>", f'<row r="9"><c r="A9">{element}</c></row></sheetData>'
            ),
        )
        assert _error_code(parse_rvtools_xlsx(data)) == "formulas_not_allowed"

    def test_a_formula_in_a_column_beyond_the_header_is_rejected(self) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "vInfo"
        ws.append(RVTOOLS_HEADERS)
        ws.append(rvtools_row())
        ws["Z2"] = "=1+1"
        buffer = io.BytesIO()
        wb.save(buffer)
        assert _error_code(parse_rvtools_xlsx(buffer.getvalue())) == "formulas_not_allowed"

    def test_a_formula_on_a_sheet_the_parser_does_not_read_is_rejected(self) -> None:
        data = build_workbook_with_formula_on_another_sheet()
        assert _error_code(parse_rvtools_xlsx(data)) == "formulas_not_allowed"

    def test_a_header_formula_is_still_stopped_when_the_archive_scan_misses_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The header cells are also checked one by one, as a second layer."""
        monkeypatch.setattr(_xlsx_safety, "_FORMULA_TAG", re.compile(rb"(?!x)x"))
        headers = ["=1+1", *RVTOOLS_HEADERS[1:]]
        data = build_workbook(headers=headers)
        assert _error_code(parse_rvtools_xlsx(data)) == "formulas_not_allowed"

    def test_a_formula_in_a_data_cell_is_still_stopped_by_the_text_rule(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With the archive scan off, the leading-character rule still rejects the row."""
        monkeypatch.setattr(_xlsx_safety, "_FORMULA_TAG", re.compile(rb"(?!x)x"))
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(name="=1+1"), rvtools_row("ok")]))
        assert [s.name for s in result.servers] == ["ok"]
        assert [(e.row, e.column, e.code) for e in result.errors] == [(2, "name", "formula_like")]

    def test_lookalike_elements_are_not_formulas(self) -> None:
        lookalikes = "<font/><fill/><filterColumn/><fitToPage/><formula1>1</formula1><fx/>"
        data = with_sheet_xml(
            build_workbook(), lambda xml: xml.replace("</sheetData>", "</sheetData>" + lookalikes)
        )
        assert _error_code(parse_rvtools_xlsx(data)) != "formulas_not_allowed"

    def test_the_check_still_runs_when_the_element_straddles_a_read_boundary(self) -> None:
        padding = '<row r="3"/>' * 5000  # pushes the formula across 64 KiB read windows
        for extra in range(0, 4096, 509):
            data = with_sheet_xml(
                build_workbook(),
                lambda xml, extra=extra: xml.replace(
                    "</sheetData>", padding + " " * extra + '<c r="A9"><f>1+1</f></c></sheetData>'
                ),
            )
            assert _error_code(parse_rvtools_xlsx(data)) in {
                "formulas_not_allowed",
                "too_many_rows",
            }


class TestOnlyTheColumnsInUseAreRead:
    def test_the_work_bound_counts_every_cell_the_xml_parser_must_handle(self) -> None:
        """A narrow read window does not make a wide sheet cheap, so the bound must not shrink."""
        extra = [f"extra{n}" for n in range(32)]
        rows = [[*rvtools_row(f"s{n}"), *([None] * len(extra))] for n in range(3)]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=[*RVTOOLS_HEADERS, *extra]))
        assert result.ok
        assert len(result.servers) == 3
        # 40 columns in the header, so 40 cells for the header and 40 for each of the 3 rows
        assert result.cells_visited == 40 * 4

    def test_a_wide_sheet_with_few_columns_in_use_still_hits_the_work_bound(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_CELLS_VISITED", 500)
        extra = [f"extra{n}" for n in range(92)]  # 100 columns, only the first 8 in use
        rows = [[*rvtools_row(f"s{n}"), *([None] * len(extra))] for n in range(10)]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=[*RVTOOLS_HEADERS, *extra]))
        assert _error_code(result) == "too_many_cells"
        assert result.cells_visited == 100 * 6  # header plus five rows reach 600, above the 500

    def test_the_window_runs_from_the_first_to_the_last_column_in_use(self) -> None:
        filler_left = [f"left{n}" for n in range(10)]
        filler_right = [f"right{n}" for n in range(20)]
        headers = [*filler_left, *RVTOOLS_HEADERS, *filler_right]
        rows = [[*([None] * 10), *rvtools_row(f"s{n}"), *([None] * 20)] for n in range(4)]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=headers))
        assert [s.name for s in result.servers] == [f"s{n}" for n in range(4)]
        assert result.cells_visited == len(headers) * 5

    def test_values_come_from_the_right_columns_when_the_window_is_offset(self) -> None:
        headers = ["note", "other", *RVTOOLS_HEADERS, "tail"]
        rows = [["n", "o", *rvtools_row("offset-vm", cpus=6, memory_mib=8192), "t"]]
        server = parse_rvtools_xlsx(build_workbook(rows, headers=headers)).servers[0]
        assert (server.name, server.vcpu, server.memory_gb) == ("offset-vm", 6, 8.0)

    def test_a_row_with_data_only_outside_the_window_is_skipped_not_misread(self) -> None:
        headers = [*RVTOOLS_HEADERS, "annotation"]
        rows = [
            rvtools_row("a") + ["x"],
            [None] * 8 + ["only an annotation"],
            rvtools_row("b") + [None],
        ]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=headers))
        assert [s.name for s in result.servers] == ["a", "b"]
        assert result.errors == ()


class TestCellValues:
    @pytest.mark.parametrize(
        "value",
        [True, False, "#DIV/0!", "#N/A", -4, 0, 1025, 4.5, 10**30, 1e308, "1_0", "٤", "inf"],
    )
    def test_bad_vcpu_values(self, value: Any) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(cpus=value)]))
        assert result.servers == (), value
        assert [(e.row, e.column) for e in result.errors] == [(2, "vcpu")]

    def test_dates_are_not_numbers(self) -> None:
        import datetime

        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row(memory_mib=datetime.datetime(2024, 1, 1))])
        )
        assert [(e.row, e.column) for e in result.errors] == [(2, "memory")]

    @pytest.mark.parametrize("memory", [-1, 0, 100, 10**12, 1e300])
    def test_bad_memory_values(self, memory: Any) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(memory_mib=memory)]))
        assert [(e.row, e.column) for e in result.errors] == [(2, "memory")]

    @pytest.mark.parametrize("disk", [-1, 10**15, 1e300])
    def test_bad_storage_values(self, disk: Any) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(disk_mib=disk)]))
        assert [(e.row, e.column) for e in result.errors] == [(2, "storage")]

    @pytest.mark.parametrize(
        "name",
        ["web\u202e01", "web\u200b01", "web\ufeff01", "web\u00ad01", "web\u202801", "web\ue00001"],
    )
    def test_dangerous_code_points_in_text(self, name: str) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(name=name)]))
        assert result.servers == ()
        assert [(e.row, e.column) for e in result.errors] == [(2, "name")]

    def test_escaped_control_characters_never_survive(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row(name="web_x0007_01"), rvtools_row("ok")])
        )
        assert_result_well_formed(result)

    def test_cell_length_limit(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row(name="a" * 256), rvtools_row(name="a" * 257)])
        )
        assert len(result.servers) == 1
        assert [(e.row, e.column, e.code) for e in result.errors] == [(3, "name", "cell_too_long")]

    def test_a_huge_string_cell_is_bounded(self) -> None:
        started = time.perf_counter()
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(name="a" * 2_000_000)]))
        assert time.perf_counter() - started < 5
        assert result.servers == ()
        assert result.errors[0].code == "cell_too_long"

    def test_unicode_names_are_accepted_and_normalised(self) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(name="cafe\u0301-サーバー")]))
        assert result.servers[0].name == "caf\u00e9-サーバー"


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------


class TestLimits:
    def test_oversized_file_is_rejected_before_anything_is_opened(self) -> None:
        result = parse_rvtools_xlsx(b"PK\x03\x04" + b"\x00" * inventory.MAX_XLSX_BYTES)
        assert _error_code(result) == "file_too_large"

    def test_exactly_the_maximum_number_of_rows(self) -> None:
        rows = [rvtools_row(f"srv-{n}") for n in range(MAX_ROWS)]
        result = parse_rvtools_xlsx(build_workbook(rows))
        assert result.ok
        assert len(result.servers) == MAX_ROWS

    def test_one_row_over_the_maximum(self) -> None:
        rows = [rvtools_row(f"srv-{n}") for n in range(MAX_ROWS + 1)]
        result = parse_rvtools_xlsx(build_workbook(rows))
        assert _error_code(result) == "too_many_rows"
        assert result.servers == ()

    def test_exactly_the_maximum_number_of_columns(self) -> None:
        extra = [f"extra{n}" for n in range(inventory.MAX_XLSX_COLUMNS - len(RVTOOLS_HEADERS))]
        headers = [*RVTOOLS_HEADERS, *extra]
        rows = [[*rvtools_row(), *([None] * len(extra))]]
        assert parse_rvtools_xlsx(build_workbook(rows, headers=headers)).ok

    def test_one_column_over_the_maximum(self) -> None:
        extra = [f"extra{n}" for n in range(inventory.MAX_XLSX_COLUMNS - len(RVTOOLS_HEADERS) + 1)]
        headers = [*RVTOOLS_HEADERS, *extra]
        rows = [[*rvtools_row(), *([None] * len(extra))]]
        assert (
            _error_code(parse_rvtools_xlsx(build_workbook(rows, headers=headers)))
            == "too_many_columns"
        )

    def test_a_declared_giant_dimension_does_not_cause_a_giant_scan(self) -> None:
        data = build_workbook()
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        assert 'ref="A1:H2"' in sheet
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace(
                    'ref="A1:H2"', 'ref="A1:XFD1048576"'
                ).encode()
            },
        )
        started = time.perf_counter()
        result = parse_rvtools_xlsx(patched)
        assert time.perf_counter() - started < 3
        assert result.ok
        assert result.cells_visited < 100

    def test_a_flood_of_cell_less_rows_is_rejected_not_ignored(self) -> None:
        data = build_workbook()
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        flood = "".join(f'<row r="{n}"/>' for n in range(3, 100_000))
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace(
                    "</sheetData>", flood + "</sheetData>"
                ).encode()
            },
        )
        started = time.perf_counter()
        result = parse_rvtools_xlsx(patched)
        assert time.perf_counter() - started < 5
        assert _error_code(result) == "too_many_rows"
        assert result.servers == ()

    def test_a_flood_of_rows_with_blank_cells_is_rejected(self) -> None:
        data = build_workbook()
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        flood = "".join(
            f'<row r="{n}"><c r="A{n}" t="inlineStr">'
            '<is><t xml:space="preserve"> </t></is></c></row>'
            for n in range(3, 30_000)
        )
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace(
                    "</sheetData>", flood + "</sheetData>"
                ).encode()
            },
        )
        started = time.perf_counter()
        result = parse_rvtools_xlsx(patched)
        assert time.perf_counter() - started < 10
        assert _error_code(result) == "too_many_rows"

    def test_rows_without_row_numbers_are_still_counted(self) -> None:
        data = build_workbook()
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        flood = '<row><c t="inlineStr"><is><t>x</t></is></c></row>' * 12_000
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace(
                    "</sheetData>", flood + "</sheetData>"
                ).encode()
            },
        )
        assert _error_code(parse_rvtools_xlsx(patched)) == "too_many_rows"

    def test_data_far_below_the_declared_dimension_is_rejected_not_ignored(self) -> None:
        data = build_workbook()
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        far = '<row r="900000"><c r="A900000" t="inlineStr"><is><t>far-away</t></is></c></row>'
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace(
                    "</sheetData>", far + "</sheetData>"
                ).encode()
            },
        )
        assert _error_code(parse_rvtools_xlsx(patched)) == "too_many_rows"

    def test_data_beyond_a_too_small_declared_dimension_is_still_read(self) -> None:
        data = build_workbook([rvtools_row("a"), rvtools_row("b"), rvtools_row("c")])
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        assert 'ref="A1:H4"' in sheet
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace('ref="A1:H4"', 'ref="A1:H2"').encode()
            },
        )
        result = parse_rvtools_xlsx(patched)
        assert [s.name for s in result.servers] == ["a", "b", "c"]

    def test_blank_rows_inside_the_window_are_counted_only_before_content(self) -> None:
        rows = [rvtools_row("a"), [None] * 8, [None] * 8, rvtools_row("b")]
        result = parse_rvtools_xlsx(build_workbook(rows))
        assert [s.name for s in result.servers] == ["a", "b"]
        assert result.skipped_rows == 2
        assert result.cells_visited == 8 * 5  # header + a + two blank + b

    def test_trailing_blank_rows_are_not_counted(self) -> None:
        rows = [rvtools_row("a"), [None] * 8, [None] * 8]
        result = parse_rvtools_xlsx(build_workbook(rows))
        assert result.skipped_rows == 0
        assert result.cells_visited == 8 * 2


class TestCellsVisited:
    def test_parsing_work_is_bounded_deterministically(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_CELLS_VISITED", 100)
        data = build_workbook([rvtools_row(f"srv-{n}") for n in range(50)])
        first = parse_rvtools_xlsx(data)
        second = parse_rvtools_xlsx(data)
        assert _error_code(first) == "too_many_cells"
        assert first.servers == ()
        # header (8) plus whole rows of 8: the first total above 100 is 8 + 8 * 12
        assert first.cells_visited == 104
        assert second.cells_visited == 104
        assert second.file_error == first.file_error

    def test_a_normal_workbook_stays_inside_the_budget(self) -> None:
        result = parse_rvtools_xlsx(
            build_workbook([rvtools_row(f"srv-{n}") for n in range(MAX_ROWS)])
        )
        assert result.cells_visited == 8 * (MAX_ROWS + 1)
        assert result.cells_visited < inventory.MAX_CELLS_VISITED


# ---------------------------------------------------------------------------
# Archive safety: macros, links, bombs
# ---------------------------------------------------------------------------


FORBIDDEN_PARTS = [
    "xl/vbaProject.bin",
    "xl/macrosheets/sheet1.xml",
    "xl/dialogsheets/sheet1.xml",
    "xl/externalLinks/externalLink1.xml",
    "xl/embeddings/oleObject1.bin",
    "xl/activeX/activeX1.xml",
    "xl/connections.xml",
    "xl/queryTables/queryTable1.xml",
    "docProps/payload.zip",
    "docProps/payload.xlsx",
    "docProps/payload.docm",
    "docProps/payload.jar",
]


class TestForbiddenParts:
    @pytest.mark.parametrize("part", FORBIDDEN_PARTS)
    def test_forbidden_parts_are_rejected(self, part: str) -> None:
        result = parse_rvtools_xlsx(rewrite_zip(build_workbook(), add={part: b"<x/>"}))
        assert _error_code(result) == "forbidden_part", part
        assert result.servers == ()

    def test_macro_enabled_content_type(self) -> None:
        data = build_workbook()
        content_types = members(data)["[Content_Types].xml"].decode()
        patched = content_types.replace(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
            "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
        )
        assert patched != content_types
        result = parse_rvtools_xlsx(
            rewrite_zip(data, replace={"[Content_Types].xml": patched.encode()})
        )
        assert _error_code(result) == "forbidden_part"

    def test_vba_project_content_type_override(self) -> None:
        data = build_workbook()
        content_types = (
            members(data)["[Content_Types].xml"]
            .decode()
            .replace(
                "</Types>",
                '<Default Extension="bin" '
                'ContentType="application/vnd.ms-office.vbaProject"/></Types>',
            )
        )
        result = parse_rvtools_xlsx(
            rewrite_zip(data, replace={"[Content_Types].xml": content_types.encode()})
        )
        assert _error_code(result) == "forbidden_part"


class TestArchiveStructure:
    def test_zip_bomb_by_declared_size(self) -> None:
        data = zeros_member_zip(build_workbook(), "docProps/custom.xml", 70 * 1024 * 1024)
        assert len(data) < 1024 * 1024  # it is small on disk
        started = time.perf_counter()
        result = parse_rvtools_xlsx(data)
        assert time.perf_counter() - started < 3
        assert _error_code(result) == "archive_too_large"

    def test_zip_bomb_by_compression_ratio(self) -> None:
        data = zeros_member_zip(build_workbook(), "docProps/custom.xml", 40 * 1024 * 1024)
        result = parse_rvtools_xlsx(data)
        assert _error_code(result) == "suspicious_compression_ratio"

    def test_total_uncompressed_size_cap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_xlsx_safety, "MAX_UNCOMPRESSED_BYTES", 10_000)
        result = parse_rvtools_xlsx(build_workbook([rvtools_row(f"s{n}") for n in range(500)]))
        assert _error_code(result) == "archive_too_large"

    def test_a_member_that_lies_about_its_size(self) -> None:
        data = zeros_member_zip(build_workbook(), "docProps/custom.xml", 5 * 1024 * 1024)
        liar = lie_about_size(data, "docProps/custom.xml", 100)
        started = time.perf_counter()
        result = parse_rvtools_xlsx(liar)
        assert time.perf_counter() - started < 5
        assert result.file_error is not None
        assert result.servers == ()

    def test_too_many_members(self) -> None:
        extra = {f"docProps/f{n}.txt": b"x" for n in range(_xlsx_safety.MAX_MEMBERS + 5)}
        assert (
            _error_code(parse_rvtools_xlsx(rewrite_zip(build_workbook(), add=extra)))
            == "too_many_members"
        )

    def test_duplicate_member_names(self) -> None:
        data = duplicate_member_zip(build_workbook(), "xl/worksheets/sheet1.xml")
        assert _error_code(parse_rvtools_xlsx(data)) == "duplicate_members"

    @pytest.mark.parametrize(
        "name",
        [
            "../evil.xml",
            "/etc/passwd",
            "xl/../../evil.xml",
            "C:\\evil.xml",
            "xl\\..\\evil.xml",
            "xl/./a/../../b.xml",
        ],
    )
    def test_unsafe_member_names(self, name: str) -> None:
        data = zip_of({**members(build_workbook()), name: b"x"})
        assert _error_code(parse_rvtools_xlsx(data)) == "unsafe_member_name"

    def test_encrypted_members_are_rejected(self) -> None:
        data = mark_encrypted(build_workbook())
        assert _error_code(parse_rvtools_xlsx(data)) == "encrypted_member"

    def test_truncated_zip(self) -> None:
        data = build_workbook()
        assert _error_code(parse_rvtools_xlsx(data[: len(data) // 2])) == "not_an_xlsx"

    def test_a_zip_header_followed_by_garbage(self) -> None:
        assert (
            _error_code(parse_rvtools_xlsx(b"PK\x03\x04" + bytes(range(256)) * 4)) == "not_an_xlsx"
        )

    def test_a_zip_that_is_not_a_workbook(self) -> None:
        assert _error_code(parse_rvtools_xlsx(zip_of({"hello.txt": b"hi"}))) == "not_an_xlsx"

    def test_a_zip_without_a_workbook_part(self) -> None:
        data = rewrite_zip(build_workbook(), remove=["xl/workbook.xml"])
        assert _error_code(parse_rvtools_xlsx(data)) == "not_an_xlsx"


# ---------------------------------------------------------------------------
# XML attacks. These go through the real openpyxl code path.
# ---------------------------------------------------------------------------

XML_PARTS = [
    "xl/worksheets/sheet1.xml",
    "xl/workbook.xml",
    "[Content_Types].xml",
    "docProps/core.xml",
]


def _chain(exc: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    while exc is not None and exc not in chain:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    return chain


def _load_through_openpyxl(data: bytes) -> None:
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    try:
        for _ in workbook["vInfo"].iter_rows(values_only=True):
            pass
    finally:
        workbook.close()


class TestOpenpyxlDefenceCanary:
    """The installed openpyxl really refuses entity attacks. If this fails, nothing else is safe."""

    @pytest.mark.parametrize("part", XML_PARTS)
    @pytest.mark.parametrize("label", ["bomb", "xxe"])
    def test_openpyxl_rejects_entities_through_defusedxml(self, part: str, label: str) -> None:
        prefix = ENTITY_BOMB if label == "bomb" else xxe_prefix("/etc/hostname")
        data = with_prefix(build_workbook(), part, prefix)
        started = time.perf_counter()
        with pytest.raises(Exception) as excinfo:  # noqa: B017 - the exact type is the point below
            _load_through_openpyxl(data)
        assert time.perf_counter() - started < 3
        assert any(isinstance(e, DefusedXmlException) for e in _chain(excinfo.value))

    def test_the_defence_flag_is_on(self) -> None:
        assert openpyxl.DEFUSEDXML is True


class TestEntityAttacksThroughOurParser:
    @pytest.mark.parametrize("part", XML_PARTS)
    @pytest.mark.parametrize("label", ["bomb", "xxe"])
    def test_layer_one_the_prescan_rejects_any_dtd(self, part: str, label: str) -> None:
        prefix = ENTITY_BOMB if label == "bomb" else xxe_prefix("/etc/hostname")
        started = time.perf_counter()
        result = parse_rvtools_xlsx(with_prefix(build_workbook(), part, prefix))
        assert time.perf_counter() - started < 3
        assert _error_code(result) == "unsafe_xml"
        assert result.servers == ()

    @pytest.mark.parametrize("part", ["xl/worksheets/sheet1.xml", "xl/workbook.xml"])
    @pytest.mark.parametrize("label", ["bomb", "xxe"])
    def test_layer_two_openpyxl_and_defusedxml_reject_it_when_the_prescan_is_off(
        self, part: str, label: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_xlsx_safety, "_DTD_MARKERS", ())
        prefix = ENTITY_BOMB if label == "bomb" else xxe_prefix("/etc/hostname")
        started = time.perf_counter()
        result = parse_rvtools_xlsx(with_prefix(build_workbook(), part, prefix))
        assert time.perf_counter() - started < 3
        assert _error_code(result) == "unsafe_xml"
        assert result.servers == ()

    @pytest.mark.parametrize("label", ["bomb", "xxe"])
    def test_layer_one_alone_covers_parts_that_openpyxl_never_parses(
        self, label: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The theme part is stored but never parsed by openpyxl, so only the prescan sees it."""
        prefix = ENTITY_BOMB if label == "bomb" else xxe_prefix("/etc/hostname")
        data = with_prefix(build_workbook(), "xl/theme/theme1.xml", prefix)
        assert _error_code(parse_rvtools_xlsx(data)) == "unsafe_xml"
        monkeypatch.setattr(_xlsx_safety, "_DTD_MARKERS", ())
        unprotected = parse_rvtools_xlsx(data)
        assert unprotected.file_error is None  # proves layer two does not cover this part

    def test_xxe_never_reads_the_target_file(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = tmp_path / "secret.txt"
        secret.write_text("TOP-SECRET-MARKER-5c1e")
        data = build_workbook([rvtools_row(name="&xxe;")])
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        patched = rewrite_zip(
            data, replace={"xl/worksheets/sheet1.xml": (xxe_prefix(str(secret)) + sheet).encode()}
        )
        for prescan_on in (True, False):
            if not prescan_on:
                monkeypatch.setattr(_xlsx_safety, "_DTD_MARKERS", ())
            result = parse_rvtools_xlsx(patched)
            assert "TOP-SECRET-MARKER-5c1e" not in repr(result)
            assert _error_code(result) == "unsafe_xml"

    def test_the_parser_refuses_to_run_without_the_xml_defence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(openpyxl, "DEFUSEDXML", False)
        result = parse_rvtools_xlsx(build_workbook())
        assert _error_code(result) == "unsafe_configuration"
        assert result.servers == ()


# ---------------------------------------------------------------------------
# Never raises
# ---------------------------------------------------------------------------


class TestNeverRaises:
    def test_random_byte_mutations_of_a_valid_workbook(self) -> None:
        base = build_workbook([rvtools_row(f"srv-{n}") for n in range(20)])
        rng = random.Random(20260102)  # noqa: S311 - deterministic fuzzing, not cryptography
        started = time.perf_counter()
        for _ in range(150):
            data = bytearray(base)
            for _ in range(rng.randint(1, 8)):
                position = rng.randrange(len(data))
                kind = rng.choice(["flip", "drop", "insert", "truncate"])
                if kind == "flip":
                    data[position] = rng.randrange(256)
                elif kind == "drop":
                    del data[position]
                elif kind == "insert":
                    data.insert(position, rng.randrange(256))
                else:
                    del data[position:]
            assert_result_well_formed(parse_rvtools_xlsx(bytes(data)))
        assert time.perf_counter() - started < 60

    def test_random_mutations_inside_the_xml_parts(self) -> None:
        base = build_workbook([rvtools_row(f"srv-{n}") for n in range(20)])
        parts = members(base)
        rng = random.Random(20260103)  # noqa: S311 - deterministic fuzzing, not cryptography
        for _ in range(120):
            mutated = dict(parts)
            name = rng.choice(
                ["xl/worksheets/sheet1.xml", "xl/workbook.xml", "[Content_Types].xml"]
            )
            payload = bytearray(mutated[name])
            for _ in range(rng.randint(1, 6)):
                position = rng.randrange(len(payload))
                if rng.random() < 0.5:
                    payload[position] = rng.randrange(256)
                else:
                    del payload[position]
            mutated[name] = bytes(payload)
            assert_result_well_formed(parse_rvtools_xlsx(zip_of(mutated)))

    @pytest.mark.parametrize(
        "data", [b"\x00" * 64, b"PK\x05\x06" + b"\x00" * 18, b"PK\x03\x04", b"\xff" * 1000]
    )
    def test_garbage(self, data: bytes) -> None:
        assert_result_well_formed(parse_rvtools_xlsx(data))
