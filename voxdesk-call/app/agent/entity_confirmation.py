"""Read-back and confirmation of the caller's phone, email and date (P13).

A booking or CRM write must not be made from a number, address or time that
was only heard once. The agent reads each value back, one digit or letter at a
time, and only a value the caller has confirmed can be used in a write.

How the gate works:

* ``read_back_detail`` normalises a value and stores it as *pending*, with a
  spoken read-back in English and Bangla. A new value for the same kind replaces
  the old pending one and clears its confirmation, so a corrected number is never
  confirmed by accident.
* ``confirm_detail`` marks the pending value confirmed. It fails unless the value
  matches the pending read-back exactly, so a stale or different value cannot be
  confirmed.
* ``check_write_gate`` is called by the booking and CRM tools before any write.

Limitation, stated plainly: the server cannot hear the caller. ``confirm_detail``
records that the agent *called* it after a read-back; the tool description tells
the model to call it only after the caller said yes. The gate guarantees that the
written value is the exact value that was read back and confirmed in this call.

Ledgers are kept in memory per call. If the process restarts mid-call the ledger
is empty and the write is refused, which fails safe: the agent reads the details
back again.
"""

from __future__ import annotations

import re
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9\-]+(\.[a-z0-9\-]+)+$")
_EN_DIGITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_BN_DIGITS = "০১২৩৪৫৬৭৮৯"
_SYMBOL_WORDS = {"@": "at", ".": "dot", "_": "underscore", "-": "dash", "+": "plus"}
_MAX_CALLS_IN_MEMORY = 5000


class EntityKind(str, Enum):
    PHONE = "phone"
    EMAIL = "email"
    DATE = "date"


class EntityError(ValueError):
    """Raised when a value cannot be read as the requested kind."""


@dataclass
class PendingEntity:
    kind: EntityKind
    value: str  # normalised form; this is what gets written
    readback_en: str
    readback_bn: str
    confirmed: bool = False


# ------------------------------------------------------------ normalising ---

def normalize_phone(raw: str) -> str:
    """Return the phone as ``+`` (optional) followed by digits, 7 to 15 of them."""
    text = (raw or "").strip().translate(_BANGLA_DIGITS)
    plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if not 7 <= len(digits) <= 15:
        raise EntityError("phone must have 7 to 15 digits")
    return ("+" if plus else "") + digits


def normalize_email(raw: str) -> str:
    text = (raw or "").strip().lower()
    if not _EMAIL_RE.match(text):
        raise EntityError("email is not valid")
    return text


def normalize_date(raw: str) -> str:
    """Return ``YYYY-MM-DDTHH:MM`` (or ``YYYY-MM-DD`` when there is no time)."""
    text = (raw or "").strip().translate(_BANGLA_DIGITS)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise EntityError("date is not an ISO 8601 date or datetime") from None
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    if "T" in text or " " in text:
        return parsed.strftime("%Y-%m-%dT%H:%M")
    return parsed.strftime("%Y-%m-%d")


def _normalize(kind: EntityKind, raw: str) -> str:
    if kind is EntityKind.PHONE:
        return normalize_phone(raw)
    if kind is EntityKind.EMAIL:
        return normalize_email(raw)
    if kind is EntityKind.DATE:
        return normalize_date(raw)
    raise EntityError(f"unknown kind {kind!r}")


def _coerce_kind(kind: str | EntityKind) -> EntityKind:
    if isinstance(kind, EntityKind):
        return kind
    try:
        return EntityKind(str(kind).strip().lower())
    except ValueError:
        raise EntityError("kind must be phone, email or date") from None


# -------------------------------------------------------------- read-back ---

def _spell_digits_en(digits: str) -> str:
    out = []
    for ch in digits:
        if ch == "+":
            out.append("plus")
        else:
            out.append(_EN_DIGITS[int(ch)])
    return ", ".join(out)


def _to_bn_digits(text: str) -> str:
    return text.translate(str.maketrans("0123456789", _BN_DIGITS))


def _spell_digits_bn(digits: str) -> str:
    return " ".join("+" if ch == "+" else _BN_DIGITS[int(ch)] for ch in digits)


def _spell_email_en(email: str) -> str:
    parts = []
    for ch in email:
        if ch in _SYMBOL_WORDS:
            parts.append(_SYMBOL_WORDS[ch])
        else:
            parts.append(ch)
    return ", ".join(parts)


def _readback(kind: EntityKind, value: str) -> tuple[str, str]:
    if kind is EntityKind.PHONE:
        en = f"Your number is {_spell_digits_en(value)}. Is that right?"
        bn = f"আপনার নম্বরটি হলো {_spell_digits_bn(value)}। ঠিক আছে?"
    elif kind is EntityKind.EMAIL:
        en = f"Your email is {_spell_email_en(value)}. Is that right?"
        bn = f"আপনার ইমেইল হলো {value}। ঠিক আছে?"
    else:
        when = datetime.fromisoformat(value)
        if "T" in value:
            en = f"That's {when:%A %B %-d, %Y at %-I:%M %p}. Is that right?"
        else:
            en = f"That's {when:%A %B %-d, %Y}. Is that right?"
        bn = f"সময়টি হলো {_to_bn_digits(value.replace('T', ' '))}। ঠিক আছে?"
    return en, bn


# ----------------------------------------------------------------- ledger ---

class EntityConfirmationLedger:
    """Pending and confirmed details for one call."""

    def __init__(self) -> None:
        self._pending: dict[EntityKind, PendingEntity] = {}

    def read_back(self, kind: str | EntityKind, raw: str) -> PendingEntity:
        k = _coerce_kind(kind)
        value = _normalize(k, raw)  # raises EntityError on bad input
        en, bn = _readback(k, value)
        entry = PendingEntity(kind=k, value=value, readback_en=en, readback_bn=bn, confirmed=False)
        self._pending[k] = entry
        return entry

    def confirm(self, kind: str | EntityKind, raw: str) -> PendingEntity:
        k = _coerce_kind(kind)
        value = _normalize(k, raw)
        entry = self._pending.get(k)
        if entry is None or entry.value != value:
            raise EntityError("read the value back first; it does not match the last read-back")
        entry.confirmed = True
        return entry

    def is_confirmed(self, kind: str | EntityKind, raw: str | None) -> bool:
        if raw is None or not str(raw).strip():
            return False
        k = _coerce_kind(kind)
        try:
            value = _normalize(k, str(raw))
        except EntityError:
            return False
        entry = self._pending.get(k)
        return bool(entry and entry.confirmed and entry.value == value)

    def pending(self, kind: str | EntityKind) -> PendingEntity | None:
        return self._pending.get(_coerce_kind(kind))


_LEDGERS: "OrderedDict[str, EntityConfirmationLedger]" = OrderedDict()


def ledger_for_call(call_id: uuid.UUID | str | None) -> EntityConfirmationLedger:
    """One ledger per call. The same call always gets the same ledger, even when
    a new FunctionHandlers object is built for a later turn."""
    if call_id is None:
        return EntityConfirmationLedger()
    # Keyed by string so that any call or thread identifier works, not only UUIDs.
    key = str(call_id)
    ledger = _LEDGERS.get(key)
    if ledger is None:
        ledger = EntityConfirmationLedger()
        _LEDGERS[key] = ledger
        while len(_LEDGERS) > _MAX_CALLS_IN_MEMORY:
            _LEDGERS.popitem(last=False)
    else:
        _LEDGERS.move_to_end(key)
    return ledger


def check_write_gate(
    ledger: EntityConfirmationLedger,
    *,
    phone: str | None = None,
    email: str | None = None,
    when: str | None = None,
    require_all: bool,
) -> dict | None:
    """Return a refusal dict when a write must not proceed, or ``None`` when it may.

    ``require_all=True`` (booking): phone, email and date must all be present and
    confirmed. ``require_all=False`` (CRM write): only the values that were given
    must be confirmed; an absent value is not an error.
    """
    checks = [
        (EntityKind.PHONE, phone, "phone number"),
        (EntityKind.EMAIL, email, "email address"),
        (EntityKind.DATE, when, "appointment date and time"),
    ]
    missing: list[str] = []
    for kind, raw, label in checks:
        provided = raw is not None and str(raw).strip() != ""
        if not provided:
            if require_all:
                missing.append(label)
            continue
        if not ledger.is_confirmed(kind, raw):
            missing.append(label)

    if not missing:
        return None
    return {
        "ok": False,
        "outcome": "NEEDS_CONFIRMATION",
        "missing": missing,
        "message": (
            "Not written yet. Read back each of these to the caller one at a time "
            "using read_back_detail, ask them to confirm, then call confirm_detail: "
            + ", ".join(missing)
            + "."
        ),
    }

