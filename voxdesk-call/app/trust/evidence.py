"""The evidence a turn is allowed to speak from, with its provenance attached.

A guard that cannot say *where* a fact came from is not a guard, it is a second
guess. So every value the guard will accept carries a ``source``: the tool result
that returned it (``tool:check_availability``), the approved document and chunk
it was quoted from (``kb:<document_id>#chunk-3``), or the business rule that
states it (``rule:pricing#2``).

Two entry points, one shape:

* :class:`EvidenceLedger` — per call, written by the tool dispatcher as tools
  return. The live path uses this: the pipeline builds one ledger, hands it to
  ``FunctionHandlers``, and the guard reads whatever has accumulated so far.
* :class:`CallEvidence` — an immutable snapshot the guard checks against, so a
  decision can be replayed from the audit row and give the same answer.

What counts as evidence is deliberately narrow. A tool result with ``ok: False``
is not evidence of anything: a booking that failed is not a booking, and treating
it as one is exactly the lie this layer exists to prevent. A key that is not
recognised contributes nothing — silence is safer than a guess.
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.trust.claims import (
    Claim,
    ClaimKind,
    extract_claims,
    normalise_amount,
    normalise_date,
    to_ascii_digits,
)

#: Provenance prefixes. One string per source class so an audit row can be read
#: by eye and filtered by machine.
SOURCE_TOOL = "tool"
SOURCE_KB = "kb"
SOURCE_RULE = "rule"

#: Keys whose values are a price the caller may be told. Matched case-insensitively
#: and by suffix, so ``amount_bdt`` and ``total_amount`` both land on MONEY.
_MONEY_KEYS = ("amount", "price", "cost", "fee", "charge", "rate", "total", "discount", "balance")
_DATE_KEYS = ("date", "when", "starts_at", "start_at", "slot", "at", "time", "due_at", "ends_at")
_QUANTITY_KEYS = ("quantity", "count", "qty", "seats", "tickets", "items", "slots_left")
_AVAILABILITY_KEYS = ("available", "availability", "in_stock", "is_available", "free", "busy")
_COMPLETION_KEYS = ("status", "outcome", "state", "booking_status", "paid", "refunded", "confirmed")

#: Free text a tool returns *as* the answer: an approved knowledge snippet, or the
#: SMS body that was sent. Its claims are evidence, sourced to the tool.
_PROSE_KEYS = ("text", "answer", "content", "quote", "kbtext", "message", "body")

#: A status value only supports a completion claim when it names a state the
#: caller can act on. ``"pending"`` supports nothing.
_COMPLETION_VALUES = {
    "booked": "booked",
    "confirmed": "confirmed",
    "reserved": "booked",
    "completed": "done",
    "done": "done",
    "sent": "done",
    "paid": "paid",
    "refunded": "refunded",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "failed": "",          # a failure proves nothing was done
    "pending": "",
    "error": "",
}

_TRUE = {"true", "yes", "1", "available", "in stock", "in_stock"}
_FALSE = {"false", "no", "0", "unavailable", "out of stock", "out_of_stock"}


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One fact, the claim kind it can support, and where it came from."""

    kind: ClaimKind
    value: str
    source: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind.value,
            "value": self.value,
            "source": self.source,
            "detail": self.detail,
        }


def _match(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _money_value(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    return normalise_amount(str(value))


def _items_from_value(key: str, value: Any, source: str) -> list[EvidenceItem]:
    """Map one ``(key, value)`` pair to evidence, or to nothing."""
    name = _match(key)
    items: list[EvidenceItem] = []

    # A boolean first: `available: true` is the canonical availability answer and
    # `isinstance(True, int)` is True in Python, so the numeric branch used to
    # swallow it and record nothing at all — the agent could not say "yes, that
    # slot is free" about the answer the calendar had just given.
    if isinstance(value, bool):
        if any(token in name for token in _AVAILABILITY_KEYS):
            items.append(
                EvidenceItem(
                    ClaimKind.AVAILABILITY,
                    "yes" if value else "no",
                    source,
                    f"{key}={value}",
                )
            )
        return items

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if any(token in name for token in _MONEY_KEYS):
            amount = _money_value(value)
            if amount:
                items.append(EvidenceItem(ClaimKind.MONEY, amount, source, f"{key}={value}"))
        elif any(token in name for token in _QUANTITY_KEYS):
            items.append(
                EvidenceItem(ClaimKind.QUANTITY, _money_value(value).rstrip("0").rstrip("."),
                             source, f"{key}={value}")
            )
        elif any(token in name for token in _DATE_KEYS):
            # Epoch-ish integers are times; a bare 30 is not a date.
            items.append(EvidenceItem(ClaimKind.DATE_TIME, normalise_date(str(value)), source, f"{key}={value}"))
        return items

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        lowered = text.lower()
        if any(token in name for token in _AVAILABILITY_KEYS) or lowered in _TRUE | _FALSE:
            if lowered in _TRUE:
                items.append(EvidenceItem(ClaimKind.AVAILABILITY, "yes", source, f"{key}={text}"))
                return items
            if lowered in _FALSE:
                items.append(EvidenceItem(ClaimKind.AVAILABILITY, "no", source, f"{key}={text}"))
                return items
        if any(token in name for token in _COMPLETION_KEYS) or lowered in _COMPLETION_VALUES:
            canonical = _COMPLETION_VALUES.get(lowered, "")
            if canonical:
                items.append(EvidenceItem(ClaimKind.COMPLETION, canonical, source, f"{key}={text}"))
                return items
        if any(token in name for token in _MONEY_KEYS):
            amount = _money_value(text)
            if amount:
                items.append(EvidenceItem(ClaimKind.MONEY, amount, source, f"{key}={text}"))
                return items
        if any(token in name for token in _DATE_KEYS):
            # An ISO timestamp supports both "on the 27th" and "at 10:30", so
            # both keys are recorded from one value.
            date_key = normalise_date(text)
            if date_key:
                items.append(EvidenceItem(ClaimKind.DATE_TIME, date_key, source, f"{key}={text}"))
            clock = re.search(r"(\d{1,2}):(\d{2})", to_ascii_digits(text))
            if clock:
                items.append(
                    EvidenceItem(
                        ClaimKind.DATE_TIME,
                        f"{int(clock.group(1)):02d}:{clock.group(2)}",
                        source,
                        f"{key}={text}",
                    )
                )
            return items
        if name in _PROSE_KEYS:
            # A knowledge answer or a composed SMS body states its own facts; the
            # provenance is still the tool that produced it.
            items.extend(evidence_from_text(text, source=source))
            return items
        if any(token in name for token in _QUANTITY_KEYS):
            items.append(
                EvidenceItem(ClaimKind.QUANTITY, _money_value(text).rstrip("0").rstrip("."),
                             source, f"{key}={text}")
            )
            return items
    return items


def _walk(
    payload: Any, source: str, *, key: str | None = None, depth: int = 0
) -> Iterable[EvidenceItem]:
    """Every fact in a tool result, tagged with where it came from.

    ``key`` is the dict key (or the key the list sits under) that the value
    belongs to. It matters for lists of scalars: ``{"slots": ["Tuesday 15:00"]}``
    is the shape every availability tool returns, and walking a string element as
    if it were a payload of its own used to record *nothing*, so the agent could
    not say the slot the calendar had just confirmed. A list element is now read
    as a value of the enclosing key, which is what it is.
    """
    if depth > 4:
        return []
    items: list[EvidenceItem] = []
    if isinstance(payload, dict):
        for child_key, value in payload.items():
            child_source = f"{source}.{child_key}"
            if isinstance(value, (dict, list)):
                items.extend(
                    _walk(value, child_source, key=str(child_key), depth=depth + 1)
                )
            else:
                items.extend(_items_from_value(str(child_key), value, child_source))
    elif isinstance(payload, (list, tuple)):
        for index, value in enumerate(payload[:20]):
            child_source = f"{source}[{index}]"
            if isinstance(value, (dict, list)):
                items.extend(_walk(value, child_source, key=key, depth=depth + 1))
            elif key:
                items.extend(_items_from_value(key, value, child_source))
    return items


def evidence_from_text(text: str, *, source: str) -> list[EvidenceItem]:
    """Claims *stated by* an approved source are evidence for those same claims.

    An approved price list that says "৳1,500" makes "the fee is ৳1,500" sayable —
    that is what approving the document means. The provenance stays the document.
    """
    return [
        EvidenceItem(claim.kind, claim.value, source, claim.text)
        for claim in extract_claims(text)
    ]


#: "Confirmed" is stronger than "booked", so a confirmed booking may be described
#: either way; the reverse is not true and the other completions stand alone.
_COMPLETION_EQUIVALENTS = {
    "booked": frozenset({"booked", "confirmed"}),
    "confirmed": frozenset({"confirmed"}),
}


def _equivalents(value: str) -> frozenset[str]:
    return _COMPLETION_EQUIVALENTS.get(value, frozenset({value}))


@dataclass(frozen=True, slots=True)
class CallEvidence:
    """An immutable view of what this turn is allowed to say, and why."""

    items: tuple[EvidenceItem, ...] = ()
    call_id: uuid.UUID | None = None
    built_at: float = field(default_factory=time.time)

    def supports(self, claim: Claim) -> bool:
        """Does anything we trust state this exact claim?"""
        return any(
            item.kind is claim.kind and item.value in _equivalents(claim.value)
            for item in self.items
        )

    def source_for(self, claim: Claim) -> str:
        for item in self.items:
            if item.kind is claim.kind and item.value in _equivalents(claim.value):
                return item.source
        return ""

    def unsupported(self, claims: Iterable[Claim]) -> list[Claim]:
        return [claim for claim in claims if not self.supports(claim)]

    @property
    def sources(self) -> tuple[str, ...]:
        seen: list[str] = []
        for item in self.items:
            if item.source not in seen:
                seen.append(item.source)
        return tuple(seen)

    def allowed_values(self, kind: ClaimKind) -> frozenset[str]:
        return frozenset(item.value for item in self.items if item.kind is kind)

    def facts(self):
        """The narrow :class:`app.trust.truth_gate.ClaimFacts` view of the same data.

        Built here rather than derived twice so the gate's decision and the
        guard's decision cannot disagree about a price.
        """
        from app.trust.truth_gate import ClaimFacts

        return ClaimFacts(
            allowed_prices=self.allowed_values(ClaimKind.MONEY),
            allowed_dates=self.allowed_values(ClaimKind.DATE_TIME),
            booking_confirmed=(
                "booked" in self.allowed_values(ClaimKind.COMPLETION)
                or "confirmed" in self.allowed_values(ClaimKind.COMPLETION)
            ),
            sources=self.sources,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "call_id": str(self.call_id) if self.call_id else None,
            "sources": list(self.sources),
            "items": [item.as_dict() for item in self.items],
        }


class EvidenceLedger:
    """What the tools have established so far on this call.

    Deliberately not a database object: it is the in-process working set for one
    call. The durable record is the tool result row and the ``claim_checks`` row
    the guard writes, so a restart loses the working set, not the audit trail.
    """

    def __init__(self, *, call_id: uuid.UUID | None = None, limit: int = 400) -> None:
        self.call_id = call_id
        self._items: list[EvidenceItem] = []
        self._limit = limit

    def __len__(self) -> int:
        return len(self._items)

    # ------------------------------------------------------------- writing ---

    def add(self, item: EvidenceItem) -> None:
        key = (item.kind, item.value, item.source)
        if any((existing.kind, existing.value, existing.source) == key for existing in self._items):
            return
        if len(self._items) >= self._limit:
            # Keep the newest: a long call's latest tool results are the ones
            # the agent is about to talk about.
            del self._items[0]
        self._items.append(item)

    def extend(self, items: Iterable[EvidenceItem]) -> None:
        for item in items:
            self.add(item)

    def record_tool_result(self, tool_name: str, result: Any) -> int:
        """Record what a tool just proved. Returns how many facts were added.

        ``ok: False`` results are recorded as nothing at all — a failed booking
        must not let the agent say "booked".
        """
        if isinstance(result, dict) and result.get("ok") is False:
            return 0
        source = f"{SOURCE_TOOL}:{tool_name}"
        before = len(self._items)
        self.extend(_walk(result, source))
        return len(self._items) - before

    def add_kb_chunk(
        self, *, document_id: Any, chunk_id: Any = "", text: str = "", score: float | None = None
    ) -> int:
        source = f"{SOURCE_KB}:{document_id}#chunk-{chunk_id or '0'}"
        if score is not None:
            source = f"{source}@{score:.2f}"
        before = len(self._items)
        self.extend(evidence_from_text(text, source=source))
        return len(self._items) - before

    def add_business_rule(self, *, rule_id: Any, text: str) -> int:
        before = len(self._items)
        self.extend(evidence_from_text(text, source=f"{SOURCE_RULE}:{rule_id}"))
        return len(self._items) - before

    # ------------------------------------------------------------- reading ---

    def snapshot(self) -> CallEvidence:
        return CallEvidence(items=tuple(self._items), call_id=self.call_id)

    def items(self) -> tuple[EvidenceItem, ...]:
        return tuple(self._items)


def record_kb_hits(ledger: EvidenceLedger, hits: Iterable[Any]) -> int:
    """Best-effort bridge from whatever shape a retrieval result uses.

    KB search results exist in several shapes in this codebase (rows, dicts,
    tuples). Rather than force every caller to adapt, the four fields we need are
    looked up by name and anything missing is skipped — an unreadable hit adds no
    evidence, which is the safe direction.
    """
    added = 0
    for hit in hits or ():
        if isinstance(hit, dict):
            payload = hit
        else:
            payload = {
                "document_id": getattr(hit, "document_id", None) or getattr(hit, "id", None),
                "chunk_id": getattr(hit, "chunk_id", None) or getattr(hit, "chunk_index", None),
                "text": getattr(hit, "text", None) or getattr(hit, "content", ""),
                "score": getattr(hit, "score", None),
            }
        document_id = payload.get("document_id")
        text = payload.get("text") or ""
        if not document_id or not str(text).strip():
            continue
        added += ledger.add_kb_chunk(
            document_id=document_id,
            chunk_id=payload.get("chunk_id", ""),
            text=str(text),
            score=payload.get("score"),
        )
    return added


__all__ = [
    "CallEvidence",
    "EvidenceItem",
    "EvidenceLedger",
    "SOURCE_KB",
    "SOURCE_RULE",
    "SOURCE_TOOL",
    "evidence_from_text",
    "record_kb_hits",
]
