"""The limits on what a workbook may hold, and that our reader gives the same values as openpyxl."""

from __future__ import annotations

import io
import re
import tracemalloc
import warnings
from datetime import date, datetime, time, timedelta
from typing import Any

import openpyxl
import pytest
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from migrateiq.core import _xlsx_reader, inventory
from rvtools_builders import Vm, build_rvtools_workbook
from xlsx_builders import RVTOOLS_HEADERS, build_workbook, members, rewrite_zip, rvtools_row

SHEET = "xl/worksheets/sheet1.xml"
STYLES = "xl/styles.xml"
STRINGS = "xl/sharedStrings.xml"
WORKBOOK = "xl/workbook.xml"
TYPES = "[Content_Types].xml"
NS = b'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def no_tick() -> None:
    return None


def with_part(name: str, old: bytes, new: bytes, data: bytes | None = None) -> bytes:
    base = build_workbook() if data is None else data
    part = members(base)[name]
    assert old in part
    return rewrite_zip(base, replace={name: part.replace(old, new, 1)})


def with_formats(xfs: bytes) -> bytes:
    base = build_workbook()
    lists = re.sub(
        rb"<cellXfs.*?</cellXfs>",
        lambda _: b"<cellXfs>" + xfs + b"</cellXfs>",
        members(base)[STYLES],
        flags=re.S,
    )
    return rewrite_zip(base, replace={STYLES: lists})


def after_rows(content: bytes) -> bytes:
    return with_part(SHEET, b"</sheetData>", b"</sheetData>" + content)


def with_strings_type(types: bytes) -> bytes:
    return types.replace(
        b"</Types>",
        b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
        b'officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
    )


def code_of(data: bytes) -> str | None:
    result = inventory.parse_rvtools_xlsx(data)
    return None if result.file_error is None else result.file_error.code


class TestRealWorkbooksPass:
    def test_all_cell_formats_that_excel_allows(self) -> None:
        xf = b'<xf numFmtId="0" fontId="0" fillId="0" borderId="0"><alignment wrapText="1"/></xf>'
        styles = re.sub(
            rb"<cellXfs.*?</cellXfs>",
            lambda _: b"<cellXfs>" + xf * 64_000 + b"</cellXfs>",
            members(build_workbook())[STYLES],
            flags=re.S,
        )
        styles = re.sub(
            rb"<cellStyleXfs.*?</cellStyleXfs>",
            lambda _: b"<cellStyleXfs>" + xf * 64_000 + b"</cellStyleXfs>",
            styles,
            flags=re.S,
        )
        tags = styles.count(b"<")
        assert tags < _xlsx_reader.MAX_STYLE_TAGS
        # Real styles do not compress a hundred to one, so the part is checked without the archive.
        assert tags > 64_000 * 6

    def test_many_links_names_and_merged_cells(self) -> None:
        links = b"".join(b'<hyperlink ref="A%d" location="B1"/>' % n for n in range(1, 65_531))
        assert code_of(after_rows(b"<hyperlinks>" + links + b"</hyperlinks>")) is None
        names = b"".join(b'<definedName name="n%d">1</definedName>' % n for n in range(20_000))
        named = with_part(
            WORKBOOK, b"</sheets>", b"</sheets><definedNames>" + names + b"</definedNames>"
        )
        assert code_of(named) is None

    def test_a_row_formatted_to_the_last_column(self) -> None:
        row = b"<row>" + b"<c><v>1</v></c>" * 16_384 + b"</row>"
        data = with_part(SHEET, b"</sheetData>", b"<!-- -->" + row + b"</sheetData>")
        result = inventory.parse_rvtools_xlsx(data)
        assert result.file_error is None


class TestLimits:
    def test_too_many_styles_are_refused_before_a_tree_is_built(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real, seen = _xlsx_reader.fromstring, []
        monkeypatch.setattr(_xlsx_reader, "fromstring", lambda d: seen.append(len(d)) or real(d))
        data = with_formats(b"<xf/>" * 150_000)
        monkeypatch.setattr(_xlsx_reader, "MAX_STYLE_TAGS", 100_000)
        assert code_of(data) == "archive_too_large"
        assert seen == []

    def test_every_part_that_is_read_has_a_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        base = build_workbook()
        strings = rewrite_zip(
            base,
            replace={
                STRINGS: b"<sst " + NS + b">" + b"<si><t>a</t></si>" * 100 + b"</sst>",
                TYPES: with_strings_type(members(base)[TYPES]),
            },
        )
        assert code_of(strings) is None
        for limit in (
            "MAX_LIST_TAGS",
            "MAX_WORKBOOK_TAGS",
            "MAX_STYLE_TAGS",
            "MAX_STRING_TAGS",
            "MAX_SHEET_ELEMENTS",
            "MAX_GROUP_ELEMENTS",
        ):
            with monkeypatch.context() as patch:
                patch.setattr(_xlsx_reader, limit, 3)
                assert code_of(strings) == "archive_too_large", limit

    def test_too_many_elements_after_the_rows(self) -> None:
        assert code_of(after_rows(b"<a/>" * 100_500)) == "archive_too_large"

    def test_too_many_number_formats(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert code_of(with_formats(b'<xf numFmtId="14"/>')) is None
        monkeypatch.setattr(_xlsx_reader, "MAX_FORMATS", 5)
        xfs = b"".join(b'<xf numFmtId="%d"/>' % (200 + n) for n in range(6))
        data = with_formats(xfs)
        assert code_of(data) == "archive_too_large"

    def test_a_text_or_a_tag_longer_than_any_real_one(self) -> None:
        # The random-looking part keeps the archive below the limit on its compression.
        long = b"x" * 300_000
        assert code_of(after_rows(b'<a b="' + long + b'"/>')) == "archive_too_large"
        data = with_part(STYLES, b"<cellXfs", b"<!--" + long + b"--><cellXfs")
        assert code_of(data) == "archive_too_large"

    def test_deep_nesting_ends_without_an_error_or_with_the_limit(self) -> None:
        assert code_of(after_rows(b"<a>" * 90_000 + b"</a>" * 90_000)) is None
        assert code_of(after_rows(b"<a>" * 110_000 + b"</a>" * 110_000)) == "archive_too_large"

    def test_the_time_budget_stops_a_single_huge_row_list(self) -> None:
        class StopError(Exception):
            pass

        def stop() -> None:
            stop.calls += 1  # type: ignore[attr-defined]
            if stop.calls > 1:  # type: ignore[attr-defined]
                raise StopError

        stop.calls = 0  # type: ignore[attr-defined]
        row = b"<row>" + b"<c/>" * 1_000 + b"</row>"
        data = with_part(SHEET, b"</sheetData>", row * 150 + b"</sheetData>")
        with pytest.raises(StopError):  # fewer rows than PROGRESS_EVERY_ROWS
            inventory.parse_rvtools_xlsx(data, on_progress=stop)

    def test_long_shared_strings_are_cut_and_still_too_long(self) -> None:
        long = _xlsx_reader.MAX_STRING_LENGTH * 3
        item = _xlsx_reader.fromstring
        for text, expected in (
            ("a" * long, "a" * _xlsx_reader.MAX_STRING_LENGTH),
            (" " * long, ""),
            (" " * long + "b", "b"),
        ):
            node = item(f"<si {NS.decode()}><t>{text}</t></si>".encode())
            assert _xlsx_reader._string(node) == expected
        assert inventory.MAX_CELL_LENGTH < _xlsx_reader.MAX_STRING_LENGTH


class TestOnlyTheTabsInUse:
    def test_other_tabs_are_not_opened(self) -> None:
        data = build_rvtools_workbook([Vm("a")], other_tabs=["vCPU", "vDisk", "vNetwork"])
        book = _xlsx_reader.open_workbook(data, ("vInfo", "vCPU"), no_tick)
        assert sorted(book.sheetnames) == ["vCPU", "vInfo"]
        book.close()

    def test_many_sheet_entries_for_one_name_open_one_sheet(self) -> None:
        entry = re.search(rb"<sheet [^>]*/>", members(build_workbook())[WORKBOOK])
        assert entry is not None
        data = with_part(WORKBOOK, b"</sheets>", entry.group() * 500 + b"</sheets>")
        book = _xlsx_reader.open_workbook(data, ("vInfo",), no_tick)
        assert book.sheetnames == ["vInfo"]
        book.close()

    def test_two_tabs_in_one_part_are_refused(self) -> None:
        entry = re.search(rb"<sheet [^>]*/>", members(build_workbook())[WORKBOOK])
        assert entry is not None
        twin = entry.group().replace(b"vInfo", b"vCPU")
        data = with_part(WORKBOOK, b"</sheets>", twin + b"</sheets>")
        assert code_of(data) == "unreadable_file"

    def test_a_warning_never_repeats_a_cell(self, capsys: pytest.CaptureFixture[str]) -> None:
        base = with_formats(b'<xf numFmtId="14"/>')
        row = b'<row><c s="0"><v>99999999999</v></c></row>'
        data = with_part(SHEET, b"</sheetData>", row + b"</sheetData>", base)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = inventory.parse_rvtools_xlsx(data)
        assert result.file_error is None
        assert caught == []
        assert "99999999999" not in capsys.readouterr().err


def _values(sheet: Any, *, plain: bool) -> list[Any]:
    rows = list(sheet.iter_rows(min_row=1, max_row=40, min_col=1, max_col=12, values_only=plain))
    return rows if plain else [[(c.value, c.data_type) for c in row if c.value] for row in rows]


def _with_shared_strings(data: bytes) -> bytes:
    """openpyxl writes every text into its cell. Excel writes a table, also for formatted texts."""
    items: list[bytes] = []

    def move(cell: re.Match[bytes]) -> bytes:
        text = cell.group(2)
        if b"last" in text:
            text = (
                b'<r><rPr><b/></rPr><t>bo</t></r><r><t>th</t></r><rPh sb="0" eb="1"><t>no</t></rPh>'
            )
        items.append(b"<si>" + text + b"</si>")
        return b'<c%bt="s"><v>%d</v></c>' % (cell.group(1), len(items) - 1)

    parts = members(data)
    sheet = re.sub(
        rb'<c([^>]*)t="inlineStr"[^>]*><is>(.*?)</is></c>', move, parts[SHEET], flags=re.S
    )
    assert len(items) > 10
    return rewrite_zip(
        data,
        replace={
            SHEET: sheet,
            STRINGS: b"<sst " + NS + b">" + b"".join(items) + b"</sst>",
            TYPES: with_strings_type(parts[TYPES]),
        },
    )


@pytest.mark.parametrize("inline", [False, True])
def test_the_reader_gives_the_values_openpyxl_gives(inline: bool) -> None:
    book = openpyxl.Workbook(write_only=inline)
    sheet = book.create_sheet("vInfo") if inline else book.active
    sheet.title = "vInfo"
    sheet.append(RVTOOLS_HEADERS)
    sheet.append(rvtools_row("ünï <&> \U0001f600"))
    sheet.append([1, 1.5, -2, True, None, date(2026, 1, 2), datetime(2026, 1, 2, 3, 4), time(5, 6)])
    sheet.append([timedelta(hours=30), " padded ", "line\nbreak", "#N/A", "x005F_y"])
    if not inline:
        sheet["C9"] = 45_000
        sheet["C9"].number_format = '[Red]yyyy\\-mm "day";@'
        sheet["D9"] = 3.25
        sheet["D9"].number_format = "[h]:mm"
        sheet["E9"] = 7
        sheet["E9"].number_format = '"my days" 0.00'
        sheet["E9"].font = Font(bold=True)
        sheet["E9"].alignment = Alignment(wrap_text=True)
        sheet.merge_cells("A12:C14")
        sheet["K20"] = "last"
    buffer = io.BytesIO()
    book.save(buffer)
    data = buffer.getvalue()
    if not inline:
        data = _with_shared_strings(data)
    theirs = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    ours = _xlsx_reader.open_workbook(data, ("vInfo",), no_tick)
    for plain in (True, False):
        assert _values(ours["vInfo"], plain=plain) == _values(theirs["vInfo"], plain=plain)
    if not inline:
        assert ours["vInfo"]["K20"].value == "both"
    assert isinstance(ours["vInfo"], ReadOnlyWorksheet)
    assert ours._date_formats == set(theirs._date_formats)
    assert ours._timedelta_formats == set(theirs._timedelta_formats)
    theirs.close()
    ours.close()


def _read(content: bytes, tag: str) -> int:
    source = io.BytesIO(b"<worksheet " + NS + b">" + content + b"</worksheet>")
    return sum(1 for _ in _xlsx_reader._elements(source, tag, no_tick))


FILLER = b"<a b='1'/>" * 400


@pytest.mark.parametrize(
    "one",
    [
        b"<sheetData>" + b"<row><c/></row>" * 400 + b"</sheetData>",
        b"<sheetData>" + FILLER + b"<row/></sheetData>",
        FILLER + b"<sheetData><row/></sheetData>",
    ],
    ids=["rows", "between rows", "between lists of rows"],
)
def test_what_was_read_does_not_stay_in_memory(one: bytes) -> None:
    def peak(times: int) -> int:
        tracemalloc.start()
        try:
            assert _read(one * times, _xlsx_reader._ROW) >= times
            return tracemalloc.get_traced_memory()[1] - 3 * len(one) * times
        finally:
            tracemalloc.stop()

    few = peak(20)
    assert peak(200) < few + 1_000_000


def test_the_group_limit_starts_again_after_each_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_xlsx_reader, "MAX_GROUP_ELEMENTS", 20)
    assert (
        _read(b"<sheetData>" + b"<row><c/></row>" * 100 + b"</sheetData>", _xlsx_reader._ROW) == 100
    )


def test_a_row_deep_inside_other_elements_is_refused() -> None:
    with pytest.raises(_xlsx_reader.WorkbookLimitError):
        _read(b"<a>" * 11 + b"<row/>" + b"</a>" * 11, _xlsx_reader._ROW)


def test_dates_counted_from_1904_are_read_as_openpyxl_reads_them() -> None:
    book = openpyxl.Workbook()
    book.epoch = openpyxl.utils.datetime.CALENDAR_MAC_1904
    book.active.title = "vInfo"
    book.active.append([datetime(2026, 12, 21, 10, 30)])
    data = io.BytesIO()
    book.save(data)
    sheet = _xlsx_reader.open_workbook(data.getvalue(), {"vInfo"}, no_tick)["vInfo"]
    row = next(sheet.iter_rows(min_row=1, max_row=1, min_col=1, max_col=1, values_only=True))
    assert row == (datetime(2026, 12, 21, 10, 30),)
