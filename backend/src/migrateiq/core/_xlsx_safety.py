"""Checks run on an uploaded workbook before openpyxl is allowed to look at it.

The file is untrusted. Nothing here extracts to disk, executes or evaluates content. The checks
read the zip directory, then stream every member through a bounded decompression pass that
counts the bytes actually produced, so header sizes are never trusted.

Each function returns a short error code, or None when the file passed.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from collections.abc import Iterator
from typing import IO

import openpyxl
from defusedxml.common import DefusedXmlException

MAX_MEMBERS = 100
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
RATIO_MIN_BYTES = 1024 * 1024
CONTENT_TYPES_SCAN_BYTES = 1024 * 1024
_CHUNK = 64 * 1024
# The longest run without a "<" in a part that openpyxl parses. Excel allows 32,767 characters in a
# cell, which is at most 6 bytes each, and the longest attribute is shorter.
MAX_TAG_GAP = 256 * 1024

# Case-insensitive markers of an XML document type declaration. Entity definitions live inside
# one, so rejecting it up front removes billion-laughs and XXE input before any parser runs.
_DTD_MARKERS: tuple[bytes, ...] = (b"<!doctype", b"<!entity")

_FORBIDDEN_PREFIXES = (
    "xl/macrosheets/",
    "xl/dialogsheets/",
    "xl/externallinks/",
    "xl/embeddings/",
    "xl/activex/",
    "xl/querytables/",
    "xl/ctrlprops/",
)
_FORBIDDEN_EXACT = frozenset(
    {"xl/connections.xml", "xl/vbaproject.bin", "xl/vbaprojectsignature.bin"}
)
_FORBIDDEN_SUFFIXES = (
    ".zip",
    ".xlsx",
    ".xlsm",
    ".xlsb",
    ".xls",
    ".docx",
    ".docm",
    ".pptx",
    ".pptm",
    ".jar",
    ".gz",
    ".tar",
    ".7z",
    ".rar",
    ".ole",
    ".exe",
    ".dll",
    ".js",
    ".vbs",
    ".ps1",
    ".bat",
    ".sh",
    ".com",
    ".scr",
)
_PRINTER_SETTINGS_PREFIX = "xl/printersettings/"
_XML_SUFFIXES = (".xml", ".rels", ".vml")
# Every byte pattern here assumes an ASCII-compatible encoding. UTF-16 and UTF-32 put NULs between
# the ASCII characters, so <f> and <!DOCTYPE would be invisible, yet the XML parser reads them.
# Excel and the libraries that write xlsx use UTF-8, so an XML part that starts with a UTF-16 or
# UTF-32 byte order mark, or holds any NUL byte (never valid in XML, and present in every wide
# encoding of ASCII text, BOM or not), is unsafe_xml.
_WIDE_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")
_CONTENT_TYPES = "[content_types].xml"
_WORKBOOK = "xl/workbook.xml"
_DRIVE = re.compile(r"[A-Za-z]:")
_WORKSHEET_PREFIX = "xl/worksheets/"
# Element names may carry a namespace prefix (<x:row>, written by the Open XML SDK and EPPlus).
# The prefix is bounded so every pattern has a known maximum length, which the read-window tails
# below must cover. Real writers use short prefixes (x, x14ac, mc); a worksheet tag whose name
# runs past the bound is rejected outright (_LONG_NAME), so a long prefix cannot hide a formula.
_MAX_PREFIX = 32
_ELEMENT_PREFIX = rb"(?:[A-Za-z_][\w.\-]{0,%d}:)?" % (_MAX_PREFIX - 1)
# A worksheet tag is refused (unsafe_xml) when its name runs past the prefix bound, or contains a
# non-ASCII byte: XML allows non-ASCII names (<\u00fc:f>), which the ASCII patterns below would not
# see, and Excel, EPPlus, the Open XML SDK and NPOI never write them. Text and attribute values
# cannot contain a raw "<", so only tags match.
_LONG_NAME = re.compile(rb"</?[A-Za-z_][\w.\-]{%d}" % _MAX_PREFIX)
# Possessive, so a name is read once and never backtracked. Only run on a window holding a
# non-ASCII byte (bytes.isascii is cheap), so plain-ASCII sheets pay nothing for it.
_NON_ASCII_NAME = re.compile(rb"</?[\w.\-:]{0,%d}+[\x80-\xff]" % (2 * _MAX_PREFIX + 2))
_ROW_TAG = re.compile(rb"<" + _ELEMENT_PREFIX + rb"row[\s/>]")
# A formula is an <f> element inside a cell, with or without a namespace prefix. Every kind
# (plain, shared, array, data table) uses it, and the character after "f" cannot continue a
# longer element name, so <font>, <fill> and <formula1> do not match.
_FORMULA_TAG = re.compile(rb"<" + _ELEMENT_PREFIX + rb"f[\s/>]")
# A row start tag longer than this tail can straddle two reads unseen; the reader's own row
# limit (inventory._read_vinfo) still catches such a row.
_ROW_TAIL = 4096
# The r attribute of a row start tag, with any quoting and whitespace XML allows. The attribute
# run is bounded and cannot cross another "<" or ">", so a flood of unclosed tags costs linear
# time, not quadratic. Any value is captured; one that is not plain digits counts as too many
# rows (openpyxl could not read it as a row number either).
# A row start tag may be at most _MAX_ROW_TAG bytes after its name (real ones are under 200);
# a longer one is unsafe_xml (_LONG_ROW_TAG). Every run inside _ROW_NUMBER is bounded by that, so
# a whole row start tag, and its r attribute however spaced, always fits the _ROW_TAIL window.
_MAX_ROW_TAG = 3072
_LONG_ROW_TAG = re.compile(rb"<" + _ELEMENT_PREFIX + rb"row[\s/][^<>]{%d}" % _MAX_ROW_TAG)
_ROW_NUMBER = re.compile(
    rb"<"
    + _ELEMENT_PREFIX
    + rb"row\b[^<>]{0,%d}?\sr\s{0,%d}=\s{0,%d}[\"']([^\"'<>]{1,64})[\"']"
    % (_MAX_ROW_TAG, _MAX_ROW_TAG, _MAX_ROW_TAG)
)
_ROW_DIGITS = re.compile(rb"[0-9]{1,12}")
# Covers "<" + prefix + ":" + "f" + one character, _LONG_NAME and _NON_ASCII_NAME.
_FORMULA_TAIL = 2 * _MAX_PREFIX + 8

_READ_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    OSError,
    ValueError,
    NotImplementedError,
    RuntimeError,
    OverflowError,
)


class WorkbookLimitError(Exception):
    """A part holds more than the limits allow. Carries nothing of the file."""


def read_chunks(stream: IO[bytes], max_tags: int | None = None) -> Iterator[bytes]:
    """The bytes of an XML part, read once in chunks. Raises WorkbookLimitError above `max_tags`
    tags, or for a longer text, attribute or comment than any real one (MAX_TAG_GAP).

    Every element needs its own "<", so the count is never too low, and no tree is built for it.
    """
    tags = gap = 0
    while chunk := stream.read(_CHUNK):
        first = chunk.find(b"<")
        if gap + (len(chunk) if first < 0 else first) > MAX_TAG_GAP:
            raise WorkbookLimitError
        gap = gap + len(chunk) if first < 0 else len(chunk) - 1 - chunk.rfind(b"<")
        if max_tags is not None:
            tags += chunk.count(b"<")
            if tags > max_tags:
                raise WorkbookLimitError
        yield chunk


def xml_defence_active() -> bool:
    """True when openpyxl parses workbook XML through defusedxml.

    openpyxl prefers lxml when it is importable, and then parses workbook.xml, the content types
    and docProps with lxml instead of defusedxml. The Lambda package has no lxml
    (tests/test_xml_backend.py); this refuses to run if one ever appears.
    """
    return openpyxl.DEFUSEDXML is True and openpyxl.LXML is False


def classify_openpyxl_error(error: BaseException) -> str:
    """Name a failure raised while openpyxl read the workbook.

    openpyxl wraps parser errors in a plain ValueError, so the real cause is found by walking
    the exception chain.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, DefusedXmlException):
            return "unsafe_xml"
        if isinstance(current, zipfile.BadZipFile):
            return "not_an_xlsx"
        if isinstance(current, WorkbookLimitError):
            return "archive_too_large"
        current = current.__cause__ or current.__context__
    return "unreadable_file"


def _normalised(name: str) -> str:
    return name.replace("\\", "/")


def _unsafe_name(name: str) -> bool:
    if not name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return True
    normalised = _normalised(name)
    if normalised.startswith("/") or _DRIVE.match(normalised):
        return True
    return ".." in normalised.split("/")


def _forbidden(lowered: str) -> bool:
    if lowered in _FORBIDDEN_EXACT or lowered.startswith(_FORBIDDEN_PREFIXES):
        return True
    if lowered.endswith(".bin"):
        return not lowered.startswith(_PRINTER_SETTINGS_PREFIX)
    return lowered.endswith(_FORBIDDEN_SUFFIXES)


def is_scanned_worksheet(name: str) -> bool:
    """True for the part names the formula scan covers: .xml parts under xl/worksheets/.

    The parser reads only sheets whose part passes this, so no part it reads escapes the scan.
    """
    if _unsafe_name(name):
        return False
    lowered = _normalised(name).lower()
    return lowered.startswith(_WORKSHEET_PREFIX) and lowered.endswith(".xml")


def inspect_archive(data: bytes) -> str | None:
    """Return an error code if the workbook archive is unsafe, otherwise None.

    Any worksheet part (an .xml part under xl/worksheets/, see is_scanned_worksheet) that
    contains a formula is rejected with "formulas_not_allowed", on any sheet and in any column,
    before a cell is read. That is cheaper than inspecting every cell and also covers columns the
    parser never reads. The parser refuses to read a sheet stored anywhere else.

    Row limits are not checked here: a full RVTools export has tabs (vPartition, vDisk,
    vNetwork, vFileInfo) with several rows per VM, and only the sheet the parser reads is bound
    by the row limit. The parser calls scan_worksheet_rows for that one part.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except _READ_ERRORS:
        return "not_an_xlsx"
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            return "too_many_members"

        seen: set[str] = set()
        for info in infos:
            if info.flag_bits & 0x1:
                return "encrypted_member"
            if _unsafe_name(info.filename):
                return "unsafe_member_name"
            lowered = _normalised(info.filename).lower()
            if lowered in seen:
                return "duplicate_members"
            seen.add(lowered)
            if _forbidden(lowered):
                return "forbidden_part"

        total_declared = 0
        for info in infos:
            total_declared += info.file_size
            if info.file_size > MAX_UNCOMPRESSED_BYTES or total_declared > MAX_UNCOMPRESSED_BYTES:
                return "archive_too_large"
            if info.file_size > RATIO_MIN_BYTES and (
                info.file_size > MAX_COMPRESSION_RATIO * max(info.compress_size, 1)
            ):
                return "suspicious_compression_ratio"

        if _CONTENT_TYPES not in seen or _WORKBOOK not in seen:
            return "not_an_xlsx"

        return _bounded_scan(archive, infos)


def _bounded_scan(archive: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> str | None:
    total = 0
    longest = max((len(marker) for marker in _DTD_MARKERS), default=0)
    for info in infos:
        if info.is_dir():
            continue
        lowered = _normalised(info.filename).lower()
        is_xml = lowered.endswith(_XML_SUFFIXES)
        scan_dtd = bool(_DTD_MARKERS) and is_xml
        is_content_types = lowered == _CONTENT_TYPES
        is_worksheet = is_scanned_worksheet(info.filename)
        formula_tail = b""
        content_head = b""
        member_total = 0
        tail = b""
        try:
            with archive.open(info) as stream:
                while True:
                    chunk = stream.read(_CHUNK)
                    if not chunk:
                        break
                    if is_xml and (
                        b"\x00" in chunk or (member_total == 0 and chunk.startswith(_WIDE_BOMS))
                    ):
                        return "unsafe_xml"
                    member_total += len(chunk)
                    total += len(chunk)
                    if total > MAX_UNCOMPRESSED_BYTES:
                        return "archive_too_large"
                    if scan_dtd:
                        window = (tail + chunk).lower()
                        if any(marker in window for marker in _DTD_MARKERS):
                            return "unsafe_xml"
                        tail = window[-(longest - 1) :] if longest > 1 else b""
                    if is_worksheet:
                        window = formula_tail + chunk
                        if _FORMULA_TAG.search(window):
                            return "formulas_not_allowed"
                        if _LONG_NAME.search(window) or (
                            not window.isascii() and _NON_ASCII_NAME.search(window)
                        ):
                            return "unsafe_xml"
                        formula_tail = window[-_FORMULA_TAIL:]
                    if is_content_types and len(content_head) < CONTENT_TYPES_SCAN_BYTES:
                        content_head += chunk[: CONTENT_TYPES_SCAN_BYTES - len(content_head)]
        except _READ_ERRORS:
            return "not_an_xlsx"
        if member_total > RATIO_MIN_BYTES and (
            member_total > MAX_COMPRESSION_RATIO * max(info.compress_size, 1)
        ):
            return "suspicious_compression_ratio"
        if is_content_types:
            lowered_head = content_head.lower()
            if b"macroenabled" in lowered_head or b"vbaproject" in lowered_head:
                return "forbidden_part"
    return None


def _row_number_over(value: bytes, max_row_number: int) -> bool:
    if not _ROW_DIGITS.fullmatch(value):
        return True
    return int(value) > max_row_number


def scan_worksheet_rows(data: bytes, member: str, max_row_number: int) -> str | None:
    """Reject the worksheet part `member` if it has a row numbered above `max_row_number`, or more
    row elements than that, with "too_many_rows". Readers that stop at a row limit would
    otherwise silently ignore the rest of the sheet.

    Call it only after inspect_archive passed, which bounds the decompressed size. `member` is the
    part name openpyxl itself resolved for the sheet, so the part scanned is the part read; the
    parser accepts it only when is_scanned_worksheet(member) is true, so the formula scan of
    inspect_archive covered it too.
    """
    try:
        with (
            zipfile.ZipFile(io.BytesIO(data)) as archive,
            archive.open(archive.getinfo(member)) as stream,
        ):
            row_tail = b""
            row_elements = 0
            read = 0
            for chunk in read_chunks(stream):
                read += len(chunk)
                if read > MAX_UNCOMPRESSED_BYTES:
                    return "archive_too_large"
                buffer = row_tail + chunk
                for match in _ROW_TAG.finditer(buffer):
                    if match.end() > len(row_tail):
                        row_elements += 1
                if _LONG_ROW_TAG.search(buffer):
                    return "unsafe_xml"
                if row_elements > max_row_number or any(
                    _row_number_over(m.group(1), max_row_number)
                    for m in _ROW_NUMBER.finditer(buffer)
                ):
                    return "too_many_rows"
                row_tail = buffer[-_ROW_TAIL:]
            return None
    except (*_READ_ERRORS, KeyError):
        return "not_an_xlsx"
