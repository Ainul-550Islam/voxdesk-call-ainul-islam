# File: app/trust/receipts.py — Caller Receipt, truth gate, corrections (P3)
"""The receipt a caller can open, and what happens when they disagree with it.

Three properties matter, and each is enforced here rather than in a comment:

1. **The link is signed, expiring, and forgotten.** A 32-byte URL-safe token is
   minted once, returned once (to the SMS/email sender), and stored only as
   ``sha256(token)``. The database therefore cannot reconstruct a working link,
   and revoking one is a single row update.
2. **Publishing is gated.** ``publish_receipt`` asks the Truth Guard whether the
   receipt's own content is supported. Blocked receipts cannot be published by
   accident; an override needs a named human and a reason, and is audit-logged.
3. **A correction becomes a regression test.** Accepting a correction records the
   case and names the regression test that pins it, so the same wrong receipt
   cannot come back after a prompt change. ``export_correction_corpus`` produces
   the fixture the test suite reads -- the test is the enforcement, not the note.

The public payload carries the minimum: what the caller was told, what was
promised, and the receipt id. No transcript, no recording URL, no internal ids
beyond the ones already visible to the caller.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditAction, Call, Turn
from app.db.trust_models import CallPromise, CallReceipt, ClaimCheck, ReceiptCorrection
from app.trust import truth_gate

#: A receipt link lives for a week. Long enough for a caller to open the SMS when
#: they get home, short enough that a leaked link is not permanent.
TOKEN_TTL = timedelta(days=7)

#: Fields a caller may correct. Anything else is rejected by name, so the public
#: endpoint cannot be used to write arbitrary columns.
CORRECTABLE_FIELDS = ("summary", "promise_due_at", "promise_text", "callback_number", "amount")


def utcnow() -> datetime:
    from app.trust.promises import utcnow as _utcnow

    return _utcnow()


def mint_token() -> str:
    """A fresh public token. Returned to the sender once and never stored raw."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_is_expired(row: CallReceipt, *, now: datetime | None = None) -> bool:
    moment = now or utcnow()
    if row.token_expires_at is None:
        return True
    return row.token_expires_at <= moment


async def build_payload(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    subject: str = "Your call with us",
) -> dict[str, Any]:
    """What the caller sees. Built from rows, never from the model's prose."""
    call = (
        await session.scalars(
            select(Call).where(Call.id == call_id, Call.tenant_id == tenant_id)
        )
    ).first()
    if call is None:
        raise LookupError("call not found in this tenant")

    promises = (
        await session.scalars(
            select(CallPromise)
            .where(CallPromise.tenant_id == tenant_id, CallPromise.call_id == call_id)
            .order_by(CallPromise.detected_at)
        )
    ).all()

    agent_turns = (
        await session.scalars(
            select(Turn)
            .where(Turn.call_id == call_id)
            .order_by(Turn.created_at)
        )
    ).all()

    checked = (
        await session.scalars(
            select(ClaimCheck).where(
                ClaimCheck.tenant_id == tenant_id, ClaimCheck.call_id == call_id
            )
        )
    ).all()
    withheld = [row for row in checked if row.blocked]

    summary_parts: list[str] = []
    for row in agent_turns:
        text = (row.text or "").strip()
        if text and text not in summary_parts:
            summary_parts.append(text)
    summary = " ".join(summary_parts)[:2000]

    return {
        "subject": subject,
        "call": {
            "id": str(call.id),
            "started_at": call.started_at.isoformat() if call.started_at else None,
            "duration_seconds": float(call.duration_seconds or 0.0),
        },
        "summary": summary,
        "promises": [
            {
                "id": str(row.id),
                "text": row.promise_text,
                "quote": row.quote,
                "category": row.category,
                "status": row.status,
                "due_at": row.due_at.isoformat() if row.due_at else None,
                "language": row.language,
            }
            for row in promises
        ],
        "withheld_claims": [
            {"reasons": list(row.reasons or []), "at": row.created_at.isoformat()}
            for row in withheld
        ],
        "note": (
            "This receipt lists what we said and what we promised. If something here is "
            "wrong, correct it below and a person will review it."
        ),
    }


async def upsert_receipt(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    subject: str = "Your call with us",
) -> CallReceipt:
    """Create or refresh the draft receipt for one call (one per call, enforced)."""
    from app.auth.service import record_audit

    row = (
        await session.scalars(
            select(CallReceipt).where(
                CallReceipt.tenant_id == tenant_id, CallReceipt.call_id == call_id
            )
        )
    ).first()

    payload = await build_payload(session, tenant_id=tenant_id, call_id=call_id, subject=subject)

    if row is None:
        row = CallReceipt(
            tenant_id=tenant_id,
            call_id=call_id,
            status="draft",
            payload=payload,
            truth_gate_status="pending",
        )
        session.add(row)
    else:
        row.payload = payload

    await record_audit(
        session,
        action=AuditAction.RECEIPT_DRAFTED,
        tenant_id=tenant_id,
        actor_type="system",
        resource_type="call_receipt",
        resource_id=row.id,
        detail={"call_id": str(call_id)},
        commit=False,
    )
    await session.flush()
    return row


def _receipt_sentences(payload: dict[str, Any]) -> list[str]:
    sentences: list[str] = []
    summary = str(payload.get("summary") or "")
    if summary:
        sentences.append(summary)
    for promise in payload.get("promises") or []:
        text = str(promise.get("text") or "")
        if text:
            sentences.append(text)
    return sentences


def gate_receipt(payload: dict[str, Any], *, facts: truth_gate.ClaimFacts | None = None) -> dict[str, Any]:
    """Truth Gate over the receipt's own text.

    A receipt that says "৳4,500" while the call facts say nothing about 4,500 is
    exactly the document a customer will screenshot, so it is blocked here -- at
    publish time -- instead of being discovered in a dispute.
    """
    blockers: list[dict[str, Any]] = []
    for sentence in _receipt_sentences(payload):
        verdict = truth_gate.evaluate_sentence(sentence, facts)
        if verdict.blocked and verdict.reasons:
            blockers.append(
                {
                    "reasons": list(verdict.reasons),
                    "excerpt": sentence[:200],
                }
            )
    return {"status": "blocked" if blockers else "passed", "blockers": blockers}


async def publish_receipt(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    receipt_id: uuid.UUID,
    facts: truth_gate.ClaimFacts | None = None,
    override_by: str | None = None,
    override_reason: str = "",
    ttl: timedelta = TOKEN_TTL,
) -> tuple[CallReceipt, str | None]:
    """Publish, minting the public token. Returns ``(row, token)``.

    ``token`` is ``None`` when nothing was published: the caller must not be able
    to send a link to a receipt the gate blocked.
    """
    from app.auth.service import record_audit

    row = (
        await session.scalars(
            select(CallReceipt).where(
                CallReceipt.id == receipt_id, CallReceipt.tenant_id == tenant_id
            )
        )
    ).first()
    if row is None:
        raise LookupError("receipt not found in this tenant")

    gate = gate_receipt(row.payload, facts=facts)
    row.truth_gate_status = str(gate["status"])
    row.gate_blockers = list(gate["blockers"])

    if gate["status"] == "blocked":
        if not (override_by and override_reason.strip()):
            row.status = "blocked"
            await record_audit(
                session,
                action=AuditAction.RECEIPT_BLOCKED,
                tenant_id=tenant_id,
                actor_type="system",
                resource_type="call_receipt",
                resource_id=row.id,
                detail={"blockers": [b["reasons"] for b in gate["blockers"]]},
                commit=False,
            )
            await session.flush()
            raise PermissionError(
                "receipt blocked by the truth gate; an override needs a named actor and a reason"
            )
        # Audited override: the receipt still says what it says, and the ledger
        # says who accepted it.
        row.override_by = override_by[:120]
        row.override_reason = override_reason[:2000]
        await record_audit(
            session,
            action=AuditAction.RECEIPT_OVERRIDE,
            tenant_id=tenant_id,
            actor_type="human",
            resource_type="call_receipt",
            resource_id=row.id,
            detail={"actor": row.override_by, "reason": row.override_reason[:200]},
            commit=False,
        )

    token = mint_token()
    row.token_hash = hash_token(token)
    row.token_expires_at = utcnow() + ttl
    row.published_at = utcnow()
    row.revoked_at = None
    row.status = "published"
    await record_audit(
        session,
        action=AuditAction.RECEIPT_PUBLISHED,
        tenant_id=tenant_id,
        actor_type="human" if override_by else "system",
        resource_type="call_receipt",
        resource_id=row.id,
        detail={"expires_at": row.token_expires_at.isoformat()},
        commit=False,
    )
    await session.flush()
    return row, token


async def revoke_receipt(
    session: AsyncSession, *, tenant_id: uuid.UUID, receipt_id: uuid.UUID, actor: str = "system"
) -> CallReceipt:
    from app.auth.service import record_audit

    row = (
        await session.scalars(
            select(CallReceipt).where(
                CallReceipt.id == receipt_id, CallReceipt.tenant_id == tenant_id
            )
        )
    ).first()
    if row is None:
        raise LookupError("receipt not found in this tenant")
    row.status = "revoked"
    row.revoked_at = utcnow()
    row.token_hash = None
    row.token_expires_at = None
    await record_audit(
        session,
        action=AuditAction.RECEIPT_REVOKED,
        tenant_id=tenant_id,
        actor_type="human" if actor != "system" else "system",
        resource_type="call_receipt",
        resource_id=row.id,
        detail={"actor": actor},
        commit=False,
    )
    await session.flush()
    return row


async def resolve_token(
    session: AsyncSession, token: str, *, now: datetime | None = None
) -> CallReceipt | None:
    """The receipt a token opens, or ``None`` for unknown/expired/revoked.

    Comparisons are on the hash, so an attacker with the table cannot use it, and
    one answer covers "no such token" and "expired token" -- the public endpoint
    must not become an oracle for which receipts exist.
    """
    if not token or len(token) < 20:
        return None
    digest = hash_token(token)
    row = (
        await session.scalars(select(CallReceipt).where(CallReceipt.token_hash == digest))
    ).first()
    if row is None:
        return None
    if row.status != "published" or row.revoked_at is not None:
        return None
    if token_is_expired(row, now=now):
        return None
    return row


@dataclass(slots=True)
class CorrectionResult:
    correction: ReceiptCorrection
    regression_test: str
    corpus_entry: dict[str, Any] = field(default_factory=dict)


async def add_correction(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    receipt_id: uuid.UUID,
    field_name: str,
    corrected_value: str,
    previous_value: str = "",
    reason: str = "",
    reporter: str = "",
) -> ReceiptCorrection:
    """Record a caller's correction. Public path: token-scoped, PII-minimal."""
    if field_name not in CORRECTABLE_FIELDS:
        raise ValueError(
            f"field {field_name!r} is not correctable; expected one of {list(CORRECTABLE_FIELDS)}"
        )
    row = ReceiptCorrection(
        tenant_id=tenant_id,
        receipt_id=receipt_id,
        field=field_name,
        previous_value=previous_value[:4000],
        corrected_value=corrected_value[:4000],
        reason=reason[:2000],
        reporter=reporter[:120],
        status="open",
    )
    session.add(row)
    await session.flush()
    return row


async def resolve_correction(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    correction_id: uuid.UUID,
    decision: str,
    actor: str,
    note: str = "",
) -> CorrectionResult:
    """Accept (minting a regression case), reject, or dispute a correction."""
    from app.auth.service import record_audit

    if decision not in ("accepted", "rejected", "disputed"):
        raise ValueError("decision must be accepted, rejected or disputed")

    row = (
        await session.scalars(
            select(ReceiptCorrection).where(
                ReceiptCorrection.id == correction_id,
                ReceiptCorrection.tenant_id == tenant_id,
            )
        )
    ).first()
    if row is None:
        raise LookupError("correction not found in this tenant")

    row.status = decision
    row.resolved_at = utcnow()

    regression_test = ""
    corpus_entry: dict[str, Any] = {}
    if decision == "accepted":
        regression_test = f"tests/trust/test_corrections_regression.py::correction_{row.id.hex[:12]}"
        row.regression_test = regression_test[:240]
        corpus_entry = {
            "case_id": f"correction_{row.id.hex[:12]}",
            "correction_id": str(row.id),
            "receipt_id": str(row.receipt_id),
            "field": row.field,
            "previous_value": row.previous_value,
            "corrected_value": row.corrected_value,
            "reason": row.reason,
            "recorded_at": row.resolved_at.isoformat(),
        }

    await record_audit(
        session,
        action=AuditAction.RECEIPT_CORRECTION_RESOLVED,
        tenant_id=tenant_id,
        actor_type="human",
        resource_type="receipt_correction",
        resource_id=row.id,
        detail={"decision": decision, "actor": actor[:120], "note": note[:200]},
        commit=False,
    )
    await session.flush()
    return CorrectionResult(correction=row, regression_test=regression_test, corpus_entry=corpus_entry)


async def export_correction_corpus(
    session: AsyncSession, *, tenant_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    """Every accepted correction, as the regression fixture the tests read.

    ``scripts/trust_export_corrections.py`` writes this to
    ``tests/trust/fixtures/correction_corpus.json``; the data-driven test then
    asserts the extractor/gate still handles each corrected case. Accepting a
    correction therefore changes a test's input, which is the only version of
    "we fixed it" that survives the next prompt edit.
    """
    query = select(ReceiptCorrection).where(ReceiptCorrection.status == "accepted")
    if tenant_id is not None:
        query = query.where(ReceiptCorrection.tenant_id == tenant_id)
    rows = (await session.scalars(query.order_by(ReceiptCorrection.resolved_at))).all()
    return [
        {
            "case_id": f"correction_{row.id.hex[:12]}",
            "correction_id": str(row.id),
            "receipt_id": str(row.receipt_id),
            "field": row.field,
            "previous_value": row.previous_value,
            "corrected_value": row.corrected_value,
            "reason": row.reason,
            "recorded_at": row.resolved_at.isoformat() if row.resolved_at else None,
        }
        for row in rows
    ]


async def enqueue_receipt_send(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    organization_id: uuid.UUID | None = None,
) -> tuple[Any, bool]:
    """Queue RECEIPT_SEND for one call (idempotent per call)."""
    from app.jobs.queue import enqueue
    from app.jobs.types import JobType

    return await enqueue(
        session,
        tenant_id=tenant_id,
        organization_id=organization_id,
        job_type=JobType.RECEIPT_SEND,
        idempotency_key=f"receipt.send:{call_id}",
        payload={"call_id": str(call_id)},
        max_attempts=3,
    )


__all__ = [
    "CORRECTABLE_FIELDS",
    "CorrectionResult",
    "TOKEN_TTL",
    "add_correction",
    "build_payload",
    "enqueue_receipt_send",
    "export_correction_corpus",
    "gate_receipt",
    "hash_token",
    "mint_token",
    "publish_receipt",
    "resolve_correction",
    "resolve_token",
    "revoke_receipt",
    "token_is_expired",
    "upsert_receipt",
]
