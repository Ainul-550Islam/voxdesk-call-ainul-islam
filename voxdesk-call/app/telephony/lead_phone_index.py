"""Canonical E.164 for the staged Lead.phone_e164 backfill.

This delegates to the existing DNC normalizer, including its legacy NANP
fallback. Non-E.164 endpoints and malformed numbers return None and require
manual review. This module does not change DNC enforcement: the legacy scans
must remain enabled until a separately verified migration and cutover.
"""
from __future__ import annotations

import re

_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z", re.ASCII)


def indexed_phone(raw: str | None) -> str | None:
    """Normalize using DNC's existing semantics, then require E.164 shape."""
    from app.telephony.dnc import normalize_phone
    from app.telephony.phone import InvalidPhoneNumber

    if raw is not None and not isinstance(raw, str):
        raise ValueError("phone must be text or None")
    try:
        value = normalize_phone(raw)
    except InvalidPhoneNumber:
        return None
    return value if _E164.fullmatch(value) else None
