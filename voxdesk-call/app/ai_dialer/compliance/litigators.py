"""Tenant-keyed local litigator list helpers; no vendor transport or storage.

Hashes must be stored in a tenant-isolated encrypted data store with key
management and provenance verification supplied separately. A match/no-match
is only a screen, not proof of legal eligibility.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import re
from typing import TextIO
import uuid

from .provider import CheckContext, CheckResult, CheckStatus


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z")
_DOMAIN = b"voxdesk.litigator-list/v1\x00"


def number_digest(tenant_id: uuid.UUID, phone_e164: str, key: bytes) -> str:
    """Return an HMAC keyed by a secret and domain-separated by tenant."""
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("tenant UUID and at least 32 key bytes are required")
    if not isinstance(phone_e164, str) or not _E164.fullmatch(phone_e164):
        raise ValueError("phone must have E.164 shape")
    return hmac.new(key, _DOMAIN + tenant_id.bytes + phone_e164.encode("ascii"), hashlib.sha256).hexdigest()


def hash_csv(stream: TextIO, *, tenant_id: uuid.UUID, key: bytes, max_rows: int = 100000) -> frozenset[str]:
    """Validate an entire CSV with a `phone` header and return only digests.

    The function does not write a partial snapshot if a row fails. The caller
    must cap upload bytes, authenticate the import and replace the stored
    snapshot transactionally only after a successful return.
    """
    if type(max_rows) is not int or max_rows < 0:
        raise ValueError("max_rows must be a non-negative integer")
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("tenant UUID and at least 32 key bytes are required")
    reader = csv.DictReader(stream, strict=True)
    if reader.fieldnames is None or reader.fieldnames.count("phone") != 1 or len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("CSV needs exactly one phone header and no duplicate headers")
    hashes: set[str] = set()
    try:
        for row_number, row in enumerate(reader, start=1):
            if row_number > max_rows:
                raise ValueError("CSV row limit exceeded")
            if None in row or not isinstance(row.get("phone"), str):
                raise ValueError("malformed CSV row")
            hashes.add(number_digest(tenant_id, row["phone"].strip(), key))
    except csv.Error as exc:
        raise ValueError("invalid CSV") from exc
    return frozenset(hashes)


class LocalLitigatorProvider:
    """Screen against an explicitly supplied complete tenant snapshot."""

    name = "local_litigator_snapshot"

    def __init__(self, tenant_id: uuid.UUID, key: bytes, digests: frozenset[str], *, complete: bool) -> None:
        if not isinstance(tenant_id, uuid.UUID) or not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("tenant UUID and at least 32 key bytes are required")
        if not isinstance(digests, frozenset) or any(not isinstance(x, str) or len(x) != 64 or any(c not in "0123456789abcdef" for c in x) for x in digests):
            raise ValueError("digests must be a frozen set of SHA-256 hex values")
        if type(complete) is not bool:
            raise ValueError("complete must be boolean")
        self._tenant_id, self._key, self._digests, self._complete = tenant_id, key, digests, complete

    async def check(self, phone_e164: str, ctx: CheckContext) -> CheckResult:
        if not isinstance(ctx, CheckContext) or ctx.tenant_id != str(self._tenant_id):
            return CheckResult(CheckStatus.ERROR, reason="Tenant scope mismatch")
        if not self._complete:
            return CheckResult(CheckStatus.ERROR, reason="List snapshot is incomplete")
        digest = number_digest(self._tenant_id, phone_e164, self._key)
        if digest in self._digests:
            return CheckResult(CheckStatus.FAIL, reason="History of TCPA lawsuits")
        return CheckResult(CheckStatus.PASS)
