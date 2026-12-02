"""Conservative single-sheet XLSX-to-enrollment preflight.

The upload must already be bounded while streaming; this in-memory function
accepts at most 50 MB compressed and 120 MB expanded, with 50,000 rows and
100 columns. It rejects formulas, macros, external links, unsafe ZIP paths,
ambiguous headers and malformed input rather than executing spreadsheet code.
It requires openpyxl with defusedxml enabled. This is not transactional import,
tenant authorization, malware scanning, a general Office parser, or a call
gate. Run untrusted uploads in a resource-limited worker in production.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, time
import io
import math
from pathlib import PurePosixPath
import re
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import iterparse
from openpyxl import load_workbook
from openpyxl.xml import DEFUSEDXML
from openpyxl.utils.cell import column_index_from_string

from .enrollment import ImportRejected, ImportRow, MAX_UPLOAD_BYTES, MAX_UPLOAD_ROWS, parse_csv_import


_MAX_EXPANDED = 120_000_000
_MAX_ENTRIES = 512
_MAX_COLUMNS = 100
_MAX_CELL_CHARS = 4000
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]*)\Z", re.ASCII)


def _inspect_zip(data: bytes) -> None:
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > _MAX_ENTRIES or len({item.filename for item in entries}) != len(entries):
                raise ImportRejected("invalid or excessive XLSX entries")
            expanded = 0
            worksheets = []
            for item in entries:
                path = PurePosixPath(item.filename)
                if (item.filename.startswith("/") or "\\" in item.filename or ".." in path.parts
                        or item.flag_bits & 1 or item.file_size < 0):
                    raise ImportRejected("unsafe XLSX entry")
                lower = item.filename.lower()
                if "vbaproject" in lower or lower.startswith("xl/externallinks/"):
                    raise ImportRejected("macros and external workbook links are not supported")
                expanded += item.file_size
                if expanded > _MAX_EXPANDED:
                    raise ImportRejected("expanded XLSX limit exceeded")
                if lower.startswith("xl/worksheets/") and lower.endswith(".xml") and "/_rels/" not in lower:
                    worksheets.append(item)
            if len(worksheets) != 1:
                raise ImportRejected("exactly one worksheet is required")
            # Inspect all cell coordinates and formulas independently of a
            # potentially forged worksheet dimension before openpyxl reads it.
            with archive.open(worksheets[0]) as stream:
                for _, elem in iterparse(stream, events=("end",)):
                    name = elem.tag.rsplit("}", 1)[-1] if isinstance(elem.tag, str) else ""
                    if name == "f":
                        raise ImportRejected("spreadsheet formulas are not supported")
                    if name == "row":
                        row_number = elem.attrib.get("r", "")
                        if not row_number.isascii() or not row_number.isdigit() or not 1 <= int(row_number) <= MAX_UPLOAD_ROWS + 1:
                            raise ImportRejected("worksheet row exceeds limits")
                    if name == "c":
                        ref = elem.attrib.get("r", "")
                        match = _CELL.fullmatch(ref)
                        if not match or column_index_from_string(match.group(1)) > _MAX_COLUMNS or int(match.group(2)) > MAX_UPLOAD_ROWS + 1:
                            raise ImportRejected("worksheet cell exceeds limits")
                    if name in {"row", "c", "v", "is"}:
                        elem.clear()
    except ImportRejected:
        raise
    except Exception as exc:
        raise ImportRejected("invalid or unsafe XLSX archive") from exc


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        result = value
    elif type(value) in (int, float):
        if isinstance(value, float) and not math.isfinite(value):
            raise ImportRejected("nonfinite spreadsheet value")
        result = str(value)
    elif type(value) is bool:
        result = "true" if value else "false"
    elif isinstance(value, (datetime, date, time)):
        result = value.isoformat()
    else:
        raise ImportRejected("unsupported spreadsheet value")
    if len(result) > _MAX_CELL_CHARS:
        raise ImportRejected("spreadsheet cell is too long")
    return result


def parse_xlsx_import(data: bytes, *, existing_phones: frozenset[str] = frozenset(),
                      existing_count: int = 0) -> tuple[ImportRow, ...]:
    """Validate full XLSX and return the same row decisions as CSV preflight.

    This conservative profile can reject valid but complex workbooks. Numeric
    phone cells are rejected per row because Excel may have lost a leading + or
    rounded digits. Compressed upload and generated CSV both have a 50 MB cap.
    All work must finish before any database writes are attempted.
    """
    if not isinstance(data, bytes):
        raise ValueError("data must be bytes")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ImportRejected("upload byte limit exceeded")
    if not DEFUSEDXML:
        raise ImportRejected("safe XML parser is not enabled")
    _inspect_zip(data)
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            if len(workbook.worksheets) != 1 or workbook.worksheets[0].sheet_state != "visible":
                raise ImportRejected("exactly one visible worksheet is required")
            sheet = workbook.worksheets[0]
            sheet.reset_dimensions()
            rows = sheet.iter_rows(max_row=MAX_UPLOAD_ROWS + 1, max_col=_MAX_COLUMNS, values_only=True)
            header_row = next(rows, None)
            if header_row is None:
                raise ImportRejected("missing header")
            header_values = list(header_row)
            while header_values and header_values[-1] is None:
                header_values.pop()
            if not header_values or any(not isinstance(value, str) for value in header_values):
                raise ImportRejected("spreadsheet headers must be text")
            headers = [_cell_text(value) for value in header_values]
            if headers.count("phone") != 1 or len(set(headers)) != len(headers) or any(not h or h != h.strip() for h in headers):
                raise ImportRejected("spreadsheet requires unique headers including phone")
            phone_index = headers.index("phone")
            output = bytearray()
            def write_row(values: list[str]) -> None:
                buffer = io.StringIO(newline="")
                csv.writer(buffer, lineterminator="\n").writerow(values)
                encoded = buffer.getvalue().encode("utf-8")
                if len(output) + len(encoded) > MAX_UPLOAD_BYTES:
                    raise ImportRejected("expanded CSV limit exceeded")
                output.extend(encoded)
            write_row(headers)
            for row in rows:
                if any(value is not None for value in row[len(headers):]):
                    raise ImportRejected("data exists beyond the header columns")
                values = list(row[:len(headers)])
                if not any(value is not None for value in values):
                    continue
                if values[phone_index] is not None and not isinstance(values[phone_index], str):
                    values[phone_index] = ""
                write_row([_cell_text(value) for value in values])
        finally:
            workbook.close()
        return parse_csv_import(bytes(output), existing_phones=existing_phones, existing_count=existing_count)
    except ImportRejected:
        raise
    except Exception as exc:
        raise ImportRejected("invalid or unsupported XLSX workbook") from exc
