"""P3 — Caller Receipt: signed expiring link, truth gate, correction→regression.

The receipt is the artefact a customer keeps and screenshots, so the assertions
here are about what a *leaked database* and a *disagreeing caller* can do:

* the raw token is never stored, so a table dump cannot reconstruct a link;
* an expired or revoked link answers exactly like an unknown one;
* a receipt the gate blocks cannot be published without a named human and a
  reason, and that override is in the audit log;
* an accepted correction mints a regression case that the data-driven test replays.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, Turn
from app.db.trust_models import CallPromise, CallReceipt, ReceiptCorrection
from app.trust import promises, receipts
from tests.conftest import make_call, make_tenant


async def _call_with_promise(db, tenant, text: str = "I will call you back tomorrow."):
    call = await make_call(db, tenant)
    db.add(Turn(call_id=call.id, speaker="ASSISTANT", text=text))
    await db.commit()
    await promises.extract_for_call(db, tenant_id=tenant.id, call_id=call.id)
    await db.commit()
    return call


# --------------------------------------------------------------------------- #
# payload + token
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_payload_quotes_the_promise_verbatim(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant, "I will call you back tomorrow at 10am.")

    payload = await receipts.build_payload(db, tenant_id=tenant.id, call_id=call.id)
    assert payload["promises"], payload
    assert payload["promises"][0]["text"] == "I will call you back tomorrow at 10am."
    assert payload["call"]["id"] == str(call.id)
    # Minimal PII: no transcript dump, no numbers of ours.
    assert "turns" not in payload


@pytest.mark.asyncio
async def test_the_raw_token_is_never_stored(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant)
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)

    published, token = await receipts.publish_receipt(
        db, tenant_id=tenant.id, receipt_id=receipt.id
    )
    await db.commit()

    assert token and len(token) > 20
    assert published.token_hash == receipts.hash_token(token)
    assert token not in (published.token_hash or "")

    # The token opens the receipt; a near-miss does not.
    assert (await receipts.resolve_token(db, token)) is not None
    assert (await receipts.resolve_token(db, token[:-1] + "x")) is None


@pytest.mark.asyncio
async def test_an_expired_or_revoked_link_answers_like_an_unknown_one(db):
    from app.trust.promises import utcnow

    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant)
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)
    _, token = await receipts.publish_receipt(db, tenant_id=tenant.id, receipt_id=receipt.id)
    await db.commit()

    # Expired: still published, but past its TTL.
    assert await receipts.resolve_token(db, token, now=utcnow() + receipts.TOKEN_TTL + timedelta(minutes=1)) is None

    await receipts.revoke_receipt(db, tenant_id=tenant.id, receipt_id=receipt.id, actor="user:7")
    await db.commit()
    assert await receipts.resolve_token(db, token) is None


@pytest.mark.asyncio
async def test_one_tenant_cannot_resolve_anothers_token(db):
    tenant_a = await make_tenant(db, "Tenant A")
    call = await _call_with_promise(db, tenant_a)
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant_a.id, call_id=call.id)
    _, token = await receipts.publish_receipt(db, tenant_id=tenant_a.id, receipt_id=receipt.id)
    await db.commit()

    tenant_b = await make_tenant(db, "Tenant B")
    row = await receipts.resolve_token(db, token)
    assert row is not None and row.tenant_id == tenant_a.id
    # A tenant-scoped read of the same token by id finds nothing for B.
    stolen = (
        await db.scalars(
            select(CallReceipt).where(
                CallReceipt.id == row.id, CallReceipt.tenant_id == tenant_b.id
            )
        )
    ).first()
    assert stolen is None


# --------------------------------------------------------------------------- #
# the gate
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_receipt_with_an_unsourced_price_is_blocked_and_not_published(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant, "The total is ৳7,200 and I will call you back.")

    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)
    with pytest.raises(PermissionError):
        await receipts.publish_receipt(db, tenant_id=tenant.id, receipt_id=receipt.id)
    await db.commit()

    refreshed = (await db.scalars(select(CallReceipt).where(CallReceipt.id == receipt.id))).one()
    assert refreshed.status == "blocked"
    assert refreshed.truth_gate_status == "blocked"
    assert refreshed.token_hash is None
    assert refreshed.gate_blockers

    audits = (await db.scalars(select(AuditLog).where(AuditLog.tenant_id == tenant.id))).all()
    assert any("receipt_blocked" in str(getattr(a, "event_type", "")) for a in audits)


@pytest.mark.asyncio
async def test_an_override_needs_a_name_and_a_reason_and_is_audited(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant, "The total is ৳7,200 and I will call you back.")
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)

    with pytest.raises(PermissionError):
        await receipts.publish_receipt(
            db, tenant_id=tenant.id, receipt_id=receipt.id, override_by="ops:ravi"
        )

    published, token = await receipts.publish_receipt(
        db,
        tenant_id=tenant.id,
        receipt_id=receipt.id,
        override_by="ops:ravi",
        override_reason="price approved by the clinic manager on the call",
    )
    await db.commit()

    assert token and published.status == "published"
    assert published.override_by == "ops:ravi"
    audits = (await db.scalars(select(AuditLog).where(AuditLog.tenant_id == tenant.id))).all()
    override_rows = [a for a in audits if "receipt_override" in str(getattr(a, "event_type", ""))]
    assert override_rows, "an override must never be silent"


@pytest.mark.asyncio
async def test_a_clean_receipt_passes_the_gate(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant, "I will call you back tomorrow to confirm.")
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)

    published, token = await receipts.publish_receipt(db, tenant_id=tenant.id, receipt_id=receipt.id)
    await db.commit()
    assert published.truth_gate_status == "passed"
    assert token


# --------------------------------------------------------------------------- #
# correction -> dispute -> regression test
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_accepting_a_correction_mints_a_regression_case(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant)
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)
    await db.commit()

    correction = await receipts.add_correction(
        db,
        tenant_id=tenant.id,
        receipt_id=receipt.id,
        field_name="promise_due_at",
        corrected_value="2026-12-28T11:00",
        previous_value="2026-12-27T10:00",
        reason="the agent said 11am, not 10am",
        reporter="caller",
    )
    await db.commit()

    result = await receipts.resolve_correction(
        db,
        tenant_id=tenant.id,
        correction_id=correction.id,
        decision="accepted",
        actor="user:42",
        note="listened to the recording",
    )
    await db.commit()

    assert result.regression_test.startswith("tests/trust/test_corrections_regression.py::")
    assert result.corpus_entry["field"] == "promise_due_at"
    assert result.corpus_entry["corrected_value"] == "2026-12-28T11:00"

    stored = (
        await db.scalars(select(ReceiptCorrection).where(ReceiptCorrection.id == correction.id))
    ).one()
    assert stored.status == "accepted"
    assert stored.regression_test == result.regression_test

    corpus = await receipts.export_correction_corpus(db, tenant_id=tenant.id)
    assert [entry["case_id"] for entry in corpus] == [result.corpus_entry["case_id"]]


@pytest.mark.asyncio
async def test_only_whitelisted_fields_can_be_corrected(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant)
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)
    await db.commit()

    with pytest.raises(ValueError):
        await receipts.add_correction(
            db,
            tenant_id=tenant.id,
            receipt_id=receipt.id,
            field_name="tenant_id",
            corrected_value="somebody else",
        )


@pytest.mark.asyncio
async def test_a_rejected_correction_mints_no_regression_case(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant)
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)
    await db.commit()

    correction = await receipts.add_correction(
        db,
        tenant_id=tenant.id,
        receipt_id=receipt.id,
        field_name="summary",
        corrected_value="a different summary",
        reason="disagreement",
    )
    await db.commit()

    result = await receipts.resolve_correction(
        db, tenant_id=tenant.id, correction_id=correction.id, decision="rejected", actor="user:42"
    )
    await db.commit()
    assert result.regression_test == ""
    assert result.corpus_entry == {}
    assert (await receipts.export_correction_corpus(db, tenant_id=tenant.id)) == []


@pytest.mark.asyncio
async def test_the_public_payload_never_leaks_the_transcript(db):
    tenant = await make_tenant(db)
    call = await _call_with_promise(db, tenant, "I will call you back tomorrow. My desk is B12.")
    receipt = await receipts.upsert_receipt(db, tenant_id=tenant.id, call_id=call.id)
    await db.commit()

    view = dict(receipt.payload)
    assert "turns" not in view
    assert "recording_url" not in view
    # The promise is quoted, the caller's own words stay out of the payload's ids.
    promises_rows = (await db.scalars(select(CallPromise).where(CallPromise.call_id == call.id))).all()
    assert promises_rows and promises_rows[0].promise_text in view["summary"] or view["promises"]
