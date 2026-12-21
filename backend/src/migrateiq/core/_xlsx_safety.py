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

import openpyxl
from defusedxml.common import DefusedXmlException

MAX_MEMBERS = 100
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
RATIO_MIN_BYTES = 1024 * 1024
CONTENT_TYPES_SCAN_BYTES = 1024 * 1024
_CHUNK = 64 * 1024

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
_CONTENT_TYPES = "[content_types].xml"
_WORKBOOK = "xl/workbook.xml"
_DRIVE = re.compile(r"[A-Za-z]:")
_WORKSHEET_PREFIX = "xl/worksheets/"
# Element names may carry a namespace prefix (<x:row>, written by the Open XML SDK and EPPlus).
_ELEMENT_PREFIX = rb"(?:[A-Za-z_][\w.\-]*:)?"
_ROW_TAG = re.compile(rb"<" + _ELEMENT_PREFIX + rb"row[\s/>]")
# A formula is an <f> element inside a cell, with or without a namespace prefix. Every kind
# (plain, shared, array, data table) uses it, and the character after "f" cannot continue a
# longer element name, so <font>, <fill> and <formula1> do not match.
_FORMULA_TAG = re.compile(rb"<" + _ELEMENT_PREFIX + rb"f[\s/>]")
_ROW_NUMBER = re.compile(rb"<" + _ELEMENT_PREFIX + rb'row\b[^>]{0,300}?\sr="([0-9]{1,12})"')
_ROW_TAIL = 400
_FORMULA_TAIL = 64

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


def xml_defence_active() -> bool:
    """True when openpyxl parses workbook XML through defusedxml."""
    return openpyxl.DEFUSEDXML is True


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


def inspect_archive(data: bytes) -> str | None:
    """Return an error code if the workbook archive is unsafe, otherwise None.

    Any worksheet part that contains a formula is rejected with "formulas_not_allowed", on any
    sheet and in any column, before a cell is read. That is cheaper than inspecting every cell
    and also covers columns the parser never reads.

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
        scan_dtd = bool(_DTD_MARKERS) and lowered.endswith(_XML_SUFFIXES)
        is_content_types = lowered == _CONTENT_TYPES
        is_worksheet = lowered.startswith(_WORKSHEET_PREFIX) and lowered.endswith(".xml")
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


def scan_worksheet_rows(data: bytes, member: str, max_row_number: int) -> str | None:
    """Reject the worksheet part `member` if it has a row numbered above `max_row_number`, or more
    row elements than that, with "too_many_rows". Readers that stop at a row limit would
    otherwise silently ignore the rest of the sheet.

    Call it only after inspect_archive passed, which bounds the decompressed size. `member` is the
    part name openpyxl itself resolved for the sheet, so the part scanned is the part read.
    """
    try:
        with (
            zipfile.ZipFile(io.BytesIO(data)) as archive,
            archive.open(archive.getinfo(member)) as stream,
        ):
            row_tail = b""
            row_elements = 0
            read = 0
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    return None
                read += len(chunk)
                if read > MAX_UNCOMPRESSED_BYTES:
                    return "archive_too_large"
                buffer = row_tail + chunk
                for match in _ROW_TAG.finditer(buffer):
                    if match.end() > len(row_tail):
                        row_elements += 1
                if row_elements > max_row_number or any(
                    int(m.group(1)) > max_row_number for m in _ROW_NUMBER.finditer(buffer)
                ):
                    return "too_many_rows"
                row_tail = buffer[-_ROW_TAIL:]
    except (*_READ_ERRORS, KeyError):
        return "not_an_xlsx"
