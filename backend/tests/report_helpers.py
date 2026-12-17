"""Helpers for the report tests: result documents, and a strict reader for the PDFs we write.

The PDF reader is deliberately independent of core/report.py: it parses the cross-reference
table, the stream lengths and the content-stream tokens itself, so a writer bug cannot hide.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import UTC, datetime
from typing import Any

GENERATED_AT = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)
PRICE_LIST = "aws-price-list"


def server_doc(name: str = "web-01", **overrides: Any) -> dict[str, Any]:
    """One server entry, shaped like services/processing.py writes it."""
    entry: dict[str, Any] = {
        "name": name,
        "os": "Ubuntu 22.04",
        "vcpu": 4,
        "memory_gb": 16.0,
        "storage_gb": 100.0,
        "status": "sized",
        "instance_type": "m.xlarge",
        "category": "general",
        "architecture": "x86_64",
        "required_vcpu": "1.75",
        "required_memory_gb": "10",
        "sized_on_allocated_capacity": False,
        "confidence": "normal",
        "notes": [],
        "on_demand_monthly": "150.16",
        "one_year_sp_monthly": "107.55",
        "storage_monthly": "10.00",
    }
    entry.update(overrides)
    return entry


def tco_doc(**overrides: Any) -> dict[str, Any]:
    tco: dict[str, Any] = {
        "current_monthly": "1000.00",
        "aws_on_demand_monthly": "450.48",
        "aws_one_year_sp_monthly": "322.65",
        "saving_on_demand_monthly": "549.52",
        "saving_one_year_sp_monthly": "677.35",
        "saving_on_demand_pct": "54.95",
        "saving_one_year_sp_pct": "67.74",
        "saving_on_demand_annual": "6594.24",
        "saving_one_year_sp_annual": "8128.20",
        "cheaper_on_aws_on_demand": True,
        "cheaper_on_aws_one_year_sp": True,
        "servers_total": 3,
        "servers_priced": 3,
        "servers_unsized": 0,
        "servers_without_sp_rate": 0,
        "servers_sized_on_allocated": 0,
        "low_confidence": False,
        "low_confidence_share_pct": None,
        "is_complete": True,
        "pricing_source": PRICE_LIST,
        "customer_presentable": True,
        "currency": "USD",
    }
    tco.update(overrides)
    return tco


def document(
    servers: list[dict[str, Any]] | None = None,
    *,
    assessment_id: str | None = None,
    **tco_overrides: Any,
) -> dict[str, Any]:
    return {
        "assessment_id": assessment_id or str(uuid.uuid4()),
        "tco": tco_doc(**tco_overrides),
        "servers": servers if servers is not None else [server_doc(f"srv-{n}") for n in range(3)],
    }


def csv_cells(data: bytes) -> list[list[str]]:
    assert data.startswith(b"\xef\xbb\xbf")
    text = data[3:].decode("utf-8")
    return list(csv.reader(io.StringIO(text, newline="")))


# ---------------------------------------------------------------------------
# PDF reader


class PdfError(AssertionError):
    pass


def pdf_objects(data: bytes) -> dict[int, bytes]:
    """Objects by number, located through the cross-reference table, which must be exact."""
    if not data.startswith(b"%PDF-1.4\n"):
        raise PdfError("header")
    if not data.endswith(b"%%EOF\n"):
        raise PdfError("trailer end")
    startxref = int(re.search(rb"startxref\n(\d+)\n%%EOF\n$", data).group(1))  # type: ignore[union-attr]
    if not data[startxref:].startswith(b"xref\n"):
        raise PdfError("startxref does not point at the table")
    header = re.match(rb"xref\n0 (\d+)\n", data[startxref:])
    assert header
    count = int(header.group(1))
    table_start = startxref + header.end()
    entries = [data[table_start + 20 * i : table_start + 20 * (i + 1)] for i in range(count)]
    if entries[0] != b"0000000000 65535 f \n":
        raise PdfError("free entry")
    objects: dict[int, bytes] = {}
    for number, entry in enumerate(entries[1:], start=1):
        match = re.fullmatch(rb"(\d{10}) 00000 n \n", entry)
        if not match:
            raise PdfError(f"xref entry {number}")
        offset = int(match.group(1))
        prefix = f"{number} 0 obj\n".encode()
        if not data[offset:].startswith(prefix):
            raise PdfError(f"object {number} is not at its offset")
        end = data.index(b"\nendobj\n", offset)
        objects[number] = data[offset + len(prefix) : end]
    trailer = data[table_start + 20 * count :]
    if not trailer.startswith(f"trailer\n<< /Size {count} /Root 1 0 R".encode()):
        raise PdfError("trailer")
    return objects


def pdf_streams(data: bytes) -> list[bytes]:
    """Every page's content stream, cut by its declared /Length (not by searching)."""
    objects = pdf_objects(data)
    kids = re.search(rb"/Kids \[([0-9 R]*)\] /Count (\d+)", objects[2])
    assert kids
    page_numbers = [int(n) for n in re.findall(rb"(\d+) 0 R", kids.group(1))]
    assert len(page_numbers) == int(kids.group(2))
    streams = []
    for number in page_numbers:
        page = objects[number]
        contents = int(re.search(rb"/Contents (\d+) 0 R", page).group(1))  # type: ignore[union-attr]
        body = objects[contents]
        match = re.match(rb"<< /Length (\d+) >>\nstream\n", body)
        if not match:
            raise PdfError("stream dictionary")
        length = int(match.group(1))
        stream = body[match.end() : match.end() + length]
        if body[match.end() + length :] != b"\nendstream":
            raise PdfError("stream length does not match")
        streams.append(stream)
    return streams


_DELIMITERS = b"()<>[]{}/%"


def tokenize(stream: bytes) -> list[tuple[str, Any]]:
    """PDF content tokens per the spec: strings (with escapes and nested parentheses), names,
    numbers and operators. Anything unexpected (hex strings, arrays, comments) is an error."""
    tokens: list[tuple[str, Any]] = []
    i, n = 0, len(stream)
    while i < n:
        c = stream[i]
        if c in b" \t\r\n\f\x00":
            i += 1
        elif c == ord("("):
            depth, i, out = 1, i + 1, bytearray()
            while True:
                if i >= n:
                    raise PdfError("unterminated string")
                ch = stream[i]
                if ch == ord("\\"):
                    nxt = stream[i + 1]
                    if nxt in b"01234567":
                        digits = re.match(rb"[0-7]{1,3}", stream[i + 1 : i + 4])
                        assert digits
                        out.append(int(digits.group(0), 8) & 0xFF)
                        i += 1 + len(digits.group(0))
                        continue
                    mapping = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
                    if nxt in (10, 13):  # line continuation
                        i += 2
                        continue
                    out.append(mapping.get(nxt, nxt))
                    i += 2
                    continue
                if ch == ord("("):
                    depth += 1
                elif ch == ord(")"):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                out.append(ch)
                i += 1
            tokens.append(("string", bytes(out)))
        elif c == ord("/"):
            match = re.match(rb"/([A-Za-z0-9]+)", stream[i:])
            if not match:
                raise PdfError("bad name")
            tokens.append(("name", match.group(1).decode()))
            i += match.end()
        elif c in _DELIMITERS:
            raise PdfError(f"unexpected delimiter {chr(c)!r}")
        else:
            match = re.match(rb"[^\s()<>\[\]{}/%]+", stream[i:])
            assert match
            word = match.group(0).decode("latin-1")
            if re.fullmatch(r"-?[0-9]*\.?[0-9]+", word):
                tokens.append(("number", float(word)))
            else:
                tokens.append(("op", word))
            i += match.end()
    return tokens


# The only two shapes a line of our content streams may have.
TEXT_SHAPE = [
    ("op", "BT"),
    ("name", None),
    ("number", None),
    ("op", "Tf"),
    ("number", None),
    ("number", None),
    ("op", "Td"),
    ("string", None),
    ("op", "Tj"),
    ("op", "ET"),
]
SHADE_SHAPE = (
    [("number", None), ("op", "g")]
    + [("number", None)] * 4
    + [
        ("op", "re"),
        ("op", "f"),
        ("number", None),
        ("op", "g"),
    ]
)


def _matches(tokens: list[tuple[str, Any]], shape: list[tuple[str, Any]]) -> bool:
    if len(tokens) != len(shape):
        return False
    return all(
        kind == want_kind and (want is None or value == want)
        for (kind, value), (want_kind, want) in zip(tokens, shape, strict=True)
    )


def pdf_text_runs(data: bytes) -> list[tuple[str, float, bytes]]:
    """(font, size, text) of every text run. Fails if any line has any other shape."""
    runs = []
    for stream in pdf_streams(data):
        if any(b > 0x7E or (b < 0x20 and b != 0x0A) for b in stream):
            raise PdfError("content stream is not printable ASCII")
        for line in stream.split(b"\n"):
            if not line:
                continue
            tokens = tokenize(line)
            if _matches(tokens, TEXT_SHAPE):
                if tokens[1][1] not in ("F1", "F2"):
                    raise PdfError("unknown font")
                runs.append((tokens[1][1], tokens[2][1], tokens[7][1]))
            elif not _matches(tokens, SHADE_SHAPE):
                raise PdfError(f"unexpected content line: {line!r}")
    return runs


def pdf_text(data: bytes) -> list[str]:
    return [text.decode("cp1252", errors="replace") for _, _, text in pdf_text_runs(data)]
