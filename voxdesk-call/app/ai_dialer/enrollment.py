"""CSV enrollment preflight; does not insert contacts or send calls.

This bounded in-memory parser supports UTF-8 CSV only, not XLSX. The caller
must bound streamed upload bytes before reading them, authenticate the tenant,
validate ownership, write all rows transactionally, enforce the 100k campaign
cap under a database lock, and run compliance before scheduling any call.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from enum import Enum
import io
import re
from typing import Mapping

import phonenumbers


MAX_UPLOAD_BYTES = 50_000_000
MAX_UPLOAD_ROWS = 50_000
MAX_CAMPAIGN_CONTACTS = 100_000
_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z", re.ASCII)


class ImportRejected(ValueError):
    """The whole import must be rejected; no rows may be persisted."""


class ImportStatus(str, Enum):
    VALIDATING = "validating"
    ENROLL_FAILED = "enroll_failed"


@dataclass(frozen=True)
class ImportRow:
    row_number: int
    phone_e164: str | None = field(repr=False)
    status: ImportStatus
    reason: str | None
    fields: Mapping[str, str] = field(repr=False)


def normalize_e164(value: str) -> str:
    """Validate explicit E.164; no inferred country or ambiguous numbers."""
    if not isinstance(value, str):
        raise ValueError("phone must be text")
    text = value.strip()
    if not _E164.fullmatch(text):
        raise ValueError("phone must be E.164")
    try:
        number = phonenumbers.parse(text, None)
    except phonenumbers.NumberParseException as exc:
        raise ValueError("invalid phone") from exc
    if not phonenumbers.is_valid_number(number):
        raise ValueError("invalid phone")
    canonical = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
    if canonical != text:
        raise ValueError("phone is not canonical E.164")
    return canonical


def parse_csv_import(data: bytes, *, existing_phones: frozenset[str] = frozenset(),
                     existing_count: int = 0, max_bytes: int = MAX_UPLOAD_BYTES,
                     max_rows: int = MAX_UPLOAD_ROWS) -> tuple[ImportRow, ...]:
    """Fully parse before returning any result. Invalid/duplicate phones are rows.

    A duplicate becomes enroll_failed and still counts against campaign capacity.
    Existing phones and count are snapshots only; concurrent enforcement must
    happen transactionally. All fields may contain PII and must not be logged.
    """
    if not isinstance(data, bytes):
        raise ValueError("data must be bytes")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_UPLOAD_BYTES:
        raise ValueError("invalid byte limit")
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_UPLOAD_ROWS:
        raise ValueError("invalid row limit")
    if type(existing_count) is not int or not 0 <= existing_count <= MAX_CAMPAIGN_CONTACTS:
        raise ValueError("invalid campaign count")
    if not isinstance(existing_phones, frozenset):
        raise ValueError("existing phones must be a frozenset")
    try:
        if any(normalize_e164(x) != x for x in existing_phones):
            raise ValueError("noncanonical existing phone")
    except ValueError as exc:
        raise ValueError("existing phones must be canonical valid E.164") from exc
    if len(data) > max_bytes:
        raise ImportRejected("upload byte limit exceeded")
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise ImportRejected("upload must be UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    try:
        headers = reader.fieldnames
        if (not headers or any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in headers)
                or len(headers) != len(set(headers)) or headers.count("phone") != 1):
            raise ImportRejected("CSV needs unique nonempty headers including phone")
        seen = set(existing_phones)
        result: list[ImportRow] = []
        for index, row in enumerate(reader, 1):
            if index > max_rows:
                raise ImportRejected("upload row limit exceeded")
            if existing_count + index > MAX_CAMPAIGN_CONTACTS:
                raise ImportRejected("campaign contact limit exceeded")
            if None in row or any(v is None for v in row.values()):
                raise ImportRejected("malformed CSV row")
            fields = dict(row)
            try:
                phone = normalize_e164(fields["phone"])
            except ValueError:
                result.append(ImportRow(index + 1, None, ImportStatus.ENROLL_FAILED, "Invalid phone number", fields))
                continue
            if phone in seen:
                result.append(ImportRow(index + 1, phone, ImportStatus.ENROLL_FAILED, "duplicate", fields))
            else:
                seen.add(phone)
                result.append(ImportRow(index + 1, phone, ImportStatus.VALIDATING, None, fields))
    except csv.Error as exc:
        raise ImportRejected("invalid CSV") from exc
    return tuple(result)
