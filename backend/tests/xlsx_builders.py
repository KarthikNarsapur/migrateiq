"""Builders for test workbooks, including hostile ones. Everything is generated in memory."""

from __future__ import annotations

import io
import struct
import warnings
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from openpyxl import Workbook

RVTOOLS_HEADERS = [
    "VM",
    "Powerstate",
    "Template",
    "CPUs",
    "Memory",
    "Total disk capacity MiB",
    "OS according to the configuration file",
    "OS according to the VMware Tools",
]


def rvtools_row(
    name: str = "web-01",
    *,
    power: str = "poweredOn",
    template: Any = False,
    cpus: Any = 4,
    memory_mib: Any = 16384,
    disk_mib: Any = 102400,
    os_config: Any = "Red Hat Enterprise Linux 9 (64-bit)",
    os_tools: Any = "",
) -> list[Any]:
    return [name, power, template, cpus, memory_mib, disk_mib, os_config, os_tools]


def build_workbook(
    rows: Iterable[Sequence[Any]] | None = None,
    *,
    headers: Sequence[Any] | None = None,
    sheet: str = "vInfo",
    extra_sheets: Sequence[str] = (),
) -> bytes:
    """A workbook with one data sheet. Strings that start with '=' become formulas."""
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(list(RVTOOLS_HEADERS if headers is None else headers))
    for row in rows if rows is not None else [rvtools_row()]:
        ws.append(list(row))
    for title in extra_sheets:
        wb.create_sheet(title)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def build_workbook_with_string_cell(value: str, *, column: int = 1, row: int = 2) -> bytes:
    """Store `value` as a plain string even when it starts with '=' (so it is not a formula)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "vInfo"
    ws.append(RVTOOLS_HEADERS)
    ws.append(rvtools_row())
    cell = ws.cell(row=row, column=column)
    cell.value = value
    cell.data_type = "s"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {info.filename: zf.read(info.filename) for info in zf.infolist()}


def zip_of(parts: Mapping[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as zf:
        for name, payload in parts.items():
            zf.writestr(name, payload)
    return buffer.getvalue()


def rewrite_zip(
    data: bytes,
    *,
    replace: Mapping[str, bytes] | None = None,
    add: Mapping[str, bytes] | None = None,
    remove: Iterable[str] = (),
) -> bytes:
    parts = members(data)
    for name in remove:
        parts.pop(name, None)
    parts.update(replace or {})
    parts.update(add or {})
    return zip_of(parts)


def with_prefix(data: bytes, member: str, prefix: str) -> bytes:
    """Put `prefix` (for example an XML declaration and DOCTYPE) in front of a member."""
    parts = members(data)
    parts[member] = prefix.encode() + parts[member]
    return zip_of(parts)


def duplicate_member_zip(data: bytes, name: str) -> bytes:
    parts = members(data)
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for member, payload in parts.items():
                zf.writestr(member, payload)
            zf.writestr(name, b"<duplicate/>")
    return buffer.getvalue()


def zeros_member_zip(base: bytes, name: str, size_bytes: int) -> bytes:
    """Add a highly compressible member without holding it in memory."""
    parts = members(base)
    buffer = io.BytesIO()
    chunk = b"\x00" * (1024 * 1024)
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for member, payload in parts.items():
            zf.writestr(member, payload)
        with zf.open(name, "w", force_zip64=True) as out:
            remaining = size_bytes
            while remaining > 0:
                out.write(chunk[: min(len(chunk), remaining)])
                remaining -= len(chunk)
    return buffer.getvalue()


def lie_about_size(data: bytes, name: str, claimed: int) -> bytes:
    """Patch the central directory so a member claims a smaller uncompressed size."""
    raw = bytearray(data)
    needle = name.encode()
    offset = 0
    while True:
        offset = raw.find(b"PK\x01\x02", offset)
        if offset < 0:
            raise AssertionError(f"central directory entry for {name} not found")
        name_len = struct.unpack_from("<H", raw, offset + 28)[0]
        if bytes(raw[offset + 46 : offset + 46 + name_len]) == needle:
            struct.pack_into("<I", raw, offset + 24, claimed)
            return bytes(raw)
        offset += 4


ENTITY_BOMB = (
    '<?xml version="1.0"?><!DOCTYPE lolz ['
    '<!ENTITY lol "lol">'
    '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
    '<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">'
    '<!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">'
    '<!ENTITY lol5 "&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;">'
    '<!ENTITY lol6 "&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;">'
    '<!ENTITY lol7 "&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;">'
    '<!ENTITY lol8 "&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;">'
    "]>"
)


def xxe_prefix(path: str) -> str:
    return f'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY xxe SYSTEM "file://{path}">]>'


def mark_encrypted(data: bytes) -> bytes:
    """Set the encryption flag (bit 0) in every central directory entry."""
    raw = bytearray(data)
    offset = 0
    while True:
        offset = raw.find(b"PK\x01\x02", offset)
        if offset < 0:
            return bytes(raw)
        flags = struct.unpack_from("<H", raw, offset + 8)[0]
        struct.pack_into("<H", raw, offset + 8, flags | 0x1)
        offset += 4
