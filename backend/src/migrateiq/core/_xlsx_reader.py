"""Opens a workbook with openpyxl, but builds only what the parser uses, with limits on all of it.

openpyxl turns every style, name and property of a workbook into an object, in calls that cannot be
interrupted. So this reader:

* counts the tags of each part before that part becomes a tree;
* takes from the styles only which of them are dates, and never looks at themes, properties,
  defined names, chart sheets or the tabs that nobody asked for;
* reads the strings and the rows as a stream, calls `tick` on the way (it may raise, to stop) and
  drops what it has read.

Call it only after _xlsx_safety.inspect_archive passed. The classes of openpyxl used here are not
all public: its version is pinned, and tests/test_xlsx_limits.py compares the values with its own.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Collection, Iterator
from typing import Any

from defusedxml.ElementTree import fromstring, iterparse
from openpyxl.packaging.relationship import get_rels_path
from openpyxl.reader.excel import ExcelReader, _find_workbook_part
from openpyxl.styles.numbers import builtin_format_code, is_date_format, is_timedelta_format
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from openpyxl.worksheet._reader import WorkSheetParser
from openpyxl.xml.constants import ARC_CONTENT_TYPES, ARC_STYLE, SHARED_STRINGS, SHEET_MAIN_NS

from migrateiq.core._xlsx_safety import WorkbookLimitError, is_scanned_worksheet, read_chunks

# Tags count opening and closing ones. An archive has at most 100 parts, and these two list parts.
MAX_LIST_TAGS = 2_000
# 100,000 defined names, which is far more than a workbook with an inventory has.
MAX_WORKBOOK_TAGS = 200_000
# Excel allows 64,000 cell formats. With an alignment each has 3 tags, and there is a second list
# of the same size for the named styles. The rest is for fonts, fills and borders.
MAX_STYLE_TAGS = 600_000
# A plain string has 4 tags, so this is 1.5 million different strings.
MAX_STRING_TAGS = 6_000_000
# Of one tab. A cell has at most 3 elements (4 with a formatted text), and the parser stops at
# 1,000,000 cells.
MAX_SHEET_ELEMENTS = 5_000_000
# In one row or one string, or between two rows: 16,384 columns with 3 elements each, or the 65,530
# links that Excel allows on a sheet.
MAX_GROUP_ELEMENTS = 100_000
TICK_EVERY_ELEMENTS = 50_000
# A row has two (worksheet and sheetData), a string has one.
MAX_PARENTS = 10
# No cell may be longer than 256 characters (inventory.MAX_CELL_LENGTH). A longer string is cut
# here, because any number of cells can show the same one.
MAX_STRING_LENGTH = 1_000
# Excel allows 255 characters in a number format.
MAX_FORMAT_LENGTH = 255
# Different number formats in use. Excel offers about 250.
MAX_FORMATS = 5_000

Tick = Callable[[], None]


def _tag(name: str) -> str:
    return f"{{{SHEET_MAIN_NS}}}{name}"


_STRING, _TEXT, _RUN, _ROW = _tag("si"), _tag("t"), _tag("r"), _tag("row")


def _elements(source: Any, tag: str, tick: Tick) -> Iterator[Any]:
    """Each complete element called `tag`. Everything read so far is dropped when the next one is
    asked for, also what stands between two of them."""
    total = group = 0
    parents: list[Any] = []
    for event, element in iterparse(source, events=("start", "end")):
        if event == "start":
            parents.append(element)
            total += 1
            group += 1
            if group > MAX_GROUP_ELEMENTS or total > MAX_SHEET_ELEMENTS:
                raise WorkbookLimitError
            if total % TICK_EVERY_ELEMENTS == 0:
                tick()
            continue
        parents.pop()
        if element.tag == tag:
            if len(parents) > MAX_PARENTS:
                raise WorkbookLimitError
            yield element
            for parent in parents:
                parent.clear()
            group = 0


def _string(item: Any) -> str:
    """The text without its formatting, as openpyxl reads it."""
    text = (item.findtext(_TEXT) or "") + "".join(
        run.findtext(_TEXT) or "" for run in item.iterfind(_RUN)
    )
    text = text.replace("x005F_", "")
    if len(text) > MAX_STRING_LENGTH:
        text = (text.strip() if text[:MAX_STRING_LENGTH].isspace() else text)[:MAX_STRING_LENGTH]
    return text


class _RowParser(WorkSheetParser):  # type: ignore[misc]
    """Reads the rows and nothing else of a sheet (merged cells, links, rules, print settings)."""

    tick: Tick

    def parse(self) -> Iterator[tuple[int, list[dict[str, Any]]]]:
        for row in _elements(self.source, _ROW, self.tick):
            yield self.parse_row(row)


class _Sheet(ReadOnlyWorksheet):  # type: ignore[misc]
    def _get_size(self) -> None:
        """The declared size is never trusted: callers of iter_rows always give a window."""

    def _cells_by_row(
        self, min_col: int, min_row: int, max_col: int, max_row: int, values_only: bool = False
    ) -> Iterator[tuple[Any, ...]]:
        """As in openpyxl, with our row parser."""
        empty = self._get_row([], min_col, max_col, values_only)
        counter = min_row
        index = 1
        with self._get_source() as source:
            book = self.parent
            parser = _RowParser(
                source,
                self._shared_strings,
                epoch=book.epoch,
                date_formats=book._date_formats,
                timedelta_formats=book._timedelta_formats,
            )
            parser.tick = book.tick
            for index, row in parser.parse():
                if index > max_row:
                    break
                for _ in range(counter, index):
                    counter += 1
                    yield empty
                if counter <= index:
                    counter += 1
                    yield self._get_row(row, min_col, max_col, values_only)
        if max_row < index:
            for _ in range(counter, max_row + 1):
                yield empty


class _Reader(ExcelReader):  # type: ignore[misc]
    def __init__(self, data: bytes, tabs: Collection[str], tick: Tick) -> None:
        super().__init__(io.BytesIO(data), read_only=True, keep_links=False)
        self.tabs = tabs
        self.tick = tick

    def _check(self, part: str, max_tags: int) -> None:
        with self.archive.open(part) as stream:
            for _ in read_chunks(stream, max_tags):
                pass

    def _tree(self, part: str, max_tags: int) -> Any:
        self._check(part, max_tags)
        return fromstring(self.archive.read(part))

    def read(self) -> None:
        self._check(ARC_CONTENT_TYPES, MAX_LIST_TAGS)
        self.read_manifest()
        self.read_strings()
        self.read_workbook()
        self.read_date_styles()
        self.read_worksheets()

    def read_strings(self) -> None:
        part = self.package.find(SHARED_STRINGS)
        if part is not None:
            name = part.PartName[1:]
            self._check(name, MAX_STRING_TAGS)
            with self.archive.open(name) as source:
                self.shared_strings = [_string(s) for s in _elements(source, _STRING, self.tick)]

    def read_workbook(self) -> None:
        name = _find_workbook_part(self.package).PartName[1:]
        self._check(name, MAX_WORKBOOK_TAGS)
        self._check(get_rels_path(name), MAX_LIST_TAGS)
        super().read_workbook()
        self.wb.tick = self.tick

    def read_date_styles(self) -> None:
        """Which cell formats show a number as a date or as a duration."""
        dates: set[int] = set()
        durations: set[int] = set()
        if ARC_STYLE in self.valid_files:
            root = self._tree(ARC_STYLE, MAX_STYLE_TAGS)
            custom = {
                int(item.get("numFmtId")): item.get("formatCode", "")[:MAX_FORMAT_LENGTH]
                for item in root.iterfind(f"{_tag('numFmts')}/{_tag('numFmt')}")
            }
            kinds: dict[int, tuple[bool, bool]] = {}
            for index, xf in enumerate(root.iterfind(f"{_tag('cellXfs')}/{_tag('xf')}")):
                number = int(xf.get("numFmtId", 0))
                if number not in kinds:
                    if len(kinds) >= MAX_FORMATS:
                        raise WorkbookLimitError
                    code = custom.get(number) or builtin_format_code(number)
                    kinds[number] = (is_date_format(code), is_timedelta_format(code))
                if kinds[number][0]:
                    dates.add(index)
                if kinds[number][1]:
                    durations.add(index)
        self.wb._date_formats = dates
        self.wb._timedelta_formats = durations

    def read_worksheets(self) -> None:
        """Only the tabs asked for, each once, and never two that are stored in the same part."""
        for sheet, link in self.parser.find_sheets():
            if sheet.name not in self.tabs or sheet.name in self.wb.sheetnames:
                continue
            part = link.target
            if "chartsheet" in link.Type or part not in self.valid_files:
                continue
            if not is_scanned_worksheet(part) or any(
                part == other._worksheet_path for other in self.wb._sheets
            ):
                raise ValueError("unexpected worksheet part")
            self.wb._sheets.append(_Sheet(self.wb, sheet.name, part, self.shared_strings))


def open_workbook(data: bytes, tabs: Collection[str], tick: Tick) -> Any:
    """The workbook with those of `tabs` that it has. Raises on anything it cannot read."""
    reader = _Reader(data, tabs, tick)
    try:
        reader.read()
    except BaseException:
        reader.archive.close()
        raise
    return reader.wb
