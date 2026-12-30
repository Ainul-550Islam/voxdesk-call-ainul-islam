# File: tests/knowledge/test_knowledge_gaps.py — F16 service layer
"""The gap table, its redaction, and the three paths that touch it.

Three things are being protected here and they pull in different directions:

* **Storage must be useful** -- one row per distinct question, counted, with the
  last call attached, so an operator can act on it.
* **Storage must not become a PII archive** -- a caller's unanswered question is
  the most PII-dense sentence in the product, so redaction is asserted on the
  stored column, not on the response.
* **Storage must never cost a call** -- every write path is best-effort, and the
  failure tests below make the database fail on purpose to prove the caller's
  path continues.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.models  # noqa: F401
from app.db.knowledge_gap_models import (
    GAP_STATUS_DISMISSED,
    GAP_STATUS_OPEN,
    GAP_STATUS_RESOLVED,
    KnowledgeGap,
)
from app.knowledge_ops.gaps import (
    GAP_ALREADY_IN_STATE,
    GAP_LIMIT_INVALID,
    GAP_NOT_FOUND,
    GAP_NOTE_TOO_LONG,
    GAP_STATUS_INVALID,
    MAX_NOTE_CHARS,
    MAX_QUESTION_CHARS,
    KnowledgeGapError,
    gap_summary,
    list_gaps,
    normalise_for_hash,
    question_hash,
    record_gap,
    redact_question,
    serialise,
    set_status,
    top_questions,
)
from tests.conftest import make_call, make_tenant

# --------------------------------------------------------------- redaction ---


def test_an_email_a_card_and_a_phone_never_reach_the_column():
    text = (
        "ami 01712345678 theke bolchi, amar email karim.rahman@example.com, "
        "card number 4111 1111 1111 1111"
    )
    redacted = redact_question(text)

    assert "01712345678" not in redacted.text
    assert "karim.rahman@example.com" not in redacted.text
    assert "4111 1111 1111 1111" not in redacted.text
    assert "[PHONE]" in redacted.text
    assert "[EMAIL]" in redacted.text
    assert "[CARD]" in redacted.text
    assert "phone" in redacted.kinds and "email" in redacted.kinds


def test_a_bangladesh_mobile_with_a_country_code_is_redacted():
    for text in (
        "call me on +8801712345678",
        "call me on 8801712345678",
        "আমার নম্বর +880 1712 345678",
    ):
        redacted = redact_question(text)
        assert "1712345678" not in redacted.text.replace(" ", ""), text
        assert "[PHONE]" in redacted.text


def test_a_local_bangladesh_mobile_is_redacted_even_without_a_country_code():
    """The canonical redactor wants E.164 or 3-3-4 grouping; Dhaka says 01XXXXXXXXX."""
    redacted = redact_question("amar number 01912345678, oi number e call diyen")
    assert "01912345678" not in redacted.text
    assert "[PHONE]" in redacted.text


def test_an_order_number_is_not_mistaken_for_a_phone():
    """018 is a real prefix, so the guard is the digit count, not the prefix alone."""
    redacted = redact_question("order 01812345678901234 er status ki")
    assert "[PHONE]" not in redacted.text


def test_an_ssn_is_redacted():
    assert "[SSN]" in redact_question("my ssn is 123-45-6789").text


def test_control_characters_are_removed_and_whitespace_is_flattened():
    redacted = redact_question("hello\x00\x07   there\n\nfriend")
    assert "\x00" not in redacted.text and "\x07" not in redacted.text
    assert redacted.text == "hello there friend"


def test_a_long_monologue_is_truncated_and_says_so():
    redacted = redact_question("x" * (MAX_QUESTION_CHARS + 50))
    assert len(redacted.text) <= MAX_QUESTION_CHARS
    assert redacted.truncated is True


def test_empty_input_redacts_to_empty():
    for value in (None, "", "   ", "\x00"):
        assert redact_question(value).text == ""


def test_the_hash_ignores_case_and_punctuation_but_not_words():
    assert question_hash("Do you take Bkash?") == question_hash("do you take bkash")
    assert question_hash("do you take bkash") != question_hash("do you take nagad")
    assert normalise_for_hash("  Do you  take Bkash? ") == "do you take bkash"


# --------------------------------------------------------------- recording ---


@pytest.mark.asyncio
async def test_a_first_question_becomes_one_open_gap(db: AsyncSession):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)

    row = await record_gap(
        db,
        tenant_id=tenant.id,
        question="Do you take Bkash?",
        call_id=call.id,
        locale="bn-BD",
    )

    assert row is not None
    assert row.status == GAP_STATUS_OPEN
    assert row.occurrences == 1
    assert row.channel == "voice"
    assert row.locale == "bn-BD"
    assert row.last_call_id == call.id
    assert row.question == "Do you take Bkash?"


@pytest.mark.asyncio
async def test_the_same_question_twice_is_one_row_counted_twice(db: AsyncSession):
    tenant = await make_tenant(db)
    await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    await record_gap(db, tenant_id=tenant.id, question="do you take  bkash")

    rows = (await db.execute(select(KnowledgeGap))).scalars().all()
    assert len(rows) == 1
    assert rows[0].occurrences == 2


@pytest.mark.asyncio
async def test_the_stored_question_is_redacted_not_the_raw_utterance(db: AsyncSession):
    tenant = await make_tenant(db)
    await record_gap(
        db,
        tenant_id=tenant.id,
        question="ami 01712345678 theke, karim@example.com theke bolchi — bkash cholbe?",
    )

    stored = (await db.execute(select(KnowledgeGap))).scalars().one()
    assert "01712345678" not in stored.question
    assert "karim@example.com" not in stored.question
    assert "bkash" in stored.question


@pytest.mark.asyncio
async def test_two_tenants_asking_the_same_question_are_two_gaps(db: AsyncSession):
    one = await make_tenant(db, "One")
    two = await make_tenant(db, "Two")
    await record_gap(db, tenant_id=one.id, question="Do you take Bkash?")
    await record_gap(db, tenant_id=two.id, question="Do you take Bkash?")

    rows = (await db.execute(select(KnowledgeGap))).scalars().all()
    assert len(rows) == 2
    assert {row.tenant_id for row in rows} == {one.id, two.id}


@pytest.mark.asyncio
async def test_a_resolved_gap_that_is_asked_again_reopens_with_its_note(db: AsyncSession):
    tenant = await make_tenant(db)
    row = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert row is not None
    await set_status(
        db,
        tenant_id=tenant.id,
        gap_id=row.id,
        status=GAP_STATUS_RESOLVED,
        note="added to the FAQ",
    )

    reopened = await record_gap(db, tenant_id=tenant.id, question="do you take bkash?")

    assert reopened is not None
    assert reopened.status == GAP_STATUS_OPEN
    assert reopened.resolved_at is None
    assert reopened.resolution_note == "added to the FAQ"
    assert reopened.occurrences == 2


@pytest.mark.asyncio
async def test_nothing_is_stored_for_an_empty_question(db: AsyncSession):
    tenant = await make_tenant(db)
    assert await record_gap(db, tenant_id=tenant.id, question="   ") is None
    assert await record_gap(db, tenant_id=tenant.id, question=None) is None
    assert (await db.execute(select(KnowledgeGap))).scalars().all() == []


@pytest.mark.asyncio
async def test_a_database_failure_is_swallowed_so_the_call_survives(
    db: AsyncSession, monkeypatch
):
    """The caller is on the phone: a bookkeeping failure is not a dropped line."""
    tenant = await make_tenant(db)

    async def broken_commit():
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    monkeypatch.setattr(db, "commit", broken_commit)

    result = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")

    assert result is None


@pytest.mark.asyncio
async def test_a_racing_insert_merges_into_the_winner(db: AsyncSession, monkeypatch):
    """Two simultaneous first-time questions: the unique constraint decides."""
    tenant = await make_tenant(db)
    winner = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert winner is not None

    # Simulate the loser: the pre-check misses, the insert then trips the
    # constraint. Patching the pre-check is the only way to reach that branch
    # deterministically with one session.
    from sqlalchemy.exc import IntegrityError

    from app.knowledge_ops import gaps as gaps_module

    original_scalar = db.scalar
    original_commit = db.commit
    calls = {"n": 0}

    async def flaky_scalar(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return await original_scalar(*args, **kwargs)

    commits = {"n": 0}

    async def boom_commit():
        """Fail the first commit only: the merge commit must be allowed through."""
        commits["n"] += 1
        if commits["n"] == 1:
            raise IntegrityError("INSERT", {}, Exception("duplicate key"))
        return await original_commit()

    monkeypatch.setattr(db, "scalar", flaky_scalar)
    monkeypatch.setattr(db, "commit", boom_commit)
    merged = await gaps_module.record_gap(
        db, tenant_id=tenant.id, question="do you take bkash"
    )
    assert merged is not None
    assert merged.occurrences == 2


# ----------------------------------------------------------------- reading ---


@pytest.mark.asyncio
async def test_listing_defaults_to_open_and_newest_first(db: AsyncSession):
    tenant = await make_tenant(db)
    first = await record_gap(db, tenant_id=tenant.id, question="first question")
    second = await record_gap(db, tenant_id=tenant.id, question="second question")
    assert first and second
    await set_status(
        db, tenant_id=tenant.id, gap_id=first.id, status=GAP_STATUS_DISMISSED
    )

    rows = await list_gaps(db, tenant_id=tenant.id)
    assert [row.question for row in rows] == ["second question"]

    all_rows = await list_gaps(db, tenant_id=tenant.id, status="all")
    assert len(all_rows) == 2


@pytest.mark.asyncio
async def test_an_invalid_status_and_limit_are_refused(db: AsyncSession):
    tenant = await make_tenant(db)
    with pytest.raises(KnowledgeGapError) as bad_status:
        await list_gaps(db, tenant_id=tenant.id, status="pending")
    assert bad_status.value.code == GAP_STATUS_INVALID

    with pytest.raises(KnowledgeGapError) as bad_limit:
        await list_gaps(db, tenant_id=tenant.id, limit=0)
    assert bad_limit.value.code == GAP_LIMIT_INVALID


@pytest.mark.asyncio
async def test_the_summary_counts_both_gaps_and_asks(db: AsyncSession):
    tenant = await make_tenant(db)
    loud = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert loud
    await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    quiet = await record_gap(db, tenant_id=tenant.id, question="Do you open Sundays?")
    assert quiet
    await set_status(
        db, tenant_id=tenant.id, gap_id=quiet.id, status=GAP_STATUS_RESOLVED
    )

    summary = await gap_summary(db, tenant_id=tenant.id)

    assert summary["by_status"][GAP_STATUS_OPEN] == 1
    assert summary["by_status"][GAP_STATUS_RESOLVED] == 1
    assert summary["occurrences"][GAP_STATUS_OPEN] == 2
    assert summary["asked_total"] == 3
    assert summary["top_open"][0]["question"] == "Do you take Bkash?"
    assert summary["top_open"][0]["occurrences"] == 2


@pytest.mark.asyncio
async def test_another_tenants_gap_is_not_found(db: AsyncSession):
    one = await make_tenant(db, "One")
    two = await make_tenant(db, "Two")
    row = await record_gap(db, tenant_id=one.id, question="Do you take Bkash?")
    assert row

    with pytest.raises(KnowledgeGapError) as exc:
        await set_status(
            db, tenant_id=two.id, gap_id=row.id, status=GAP_STATUS_RESOLVED
        )
    assert exc.value.code == GAP_NOT_FOUND
    assert exc.value.status_code == 404


# ---------------------------------------------------------------- resolving ---


@pytest.mark.asyncio
async def test_resolving_records_who_and_why(db: AsyncSession):
    tenant = await make_tenant(db)
    row = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert row
    who = uuid.uuid4()

    resolved = await set_status(
        db,
        tenant_id=tenant.id,
        gap_id=row.id,
        status=GAP_STATUS_RESOLVED,
        resolved_by=who,
        note="added a payment-methods document",
    )

    assert resolved.status == GAP_STATUS_RESOLVED
    assert resolved.resolved_by == who
    assert resolved.resolved_at is not None
    assert resolved.resolution_note == "added a payment-methods document"


@pytest.mark.asyncio
async def test_setting_the_state_it_is_already_in_is_a_conflict(db: AsyncSession):
    tenant = await make_tenant(db)
    row = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert row

    with pytest.raises(KnowledgeGapError) as exc:
        await set_status(db, tenant_id=tenant.id, gap_id=row.id, status=GAP_STATUS_OPEN)
    assert exc.value.code == GAP_ALREADY_IN_STATE
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_a_too_long_note_is_refused_not_truncated(db: AsyncSession):
    tenant = await make_tenant(db)
    row = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert row

    with pytest.raises(KnowledgeGapError) as exc:
        await set_status(
            db,
            tenant_id=tenant.id,
            gap_id=row.id,
            status=GAP_STATUS_RESOLVED,
            note="x" * (MAX_NOTE_CHARS + 1),
        )
    assert exc.value.code == GAP_NOTE_TOO_LONG


@pytest.mark.asyncio
async def test_reopening_clears_the_resolution_but_keeps_the_note(db: AsyncSession):
    tenant = await make_tenant(db)
    row = await record_gap(db, tenant_id=tenant.id, question="Do you take Bkash?")
    assert row
    await set_status(
        db, tenant_id=tenant.id, gap_id=row.id, status=GAP_STATUS_RESOLVED, note="faq"
    )

    reopened = await set_status(
        db, tenant_id=tenant.id, gap_id=row.id, status=GAP_STATUS_OPEN
    )

    assert reopened.status == GAP_STATUS_OPEN
    assert reopened.resolved_at is None
    assert reopened.resolution_note == "faq"


def test_the_wire_shape_carries_no_tenant_id_and_no_hash():
    row = KnowledgeGap(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        question="Do you take Bkash?",
        question_hash="a" * 64,
        occurrences=2,
        status=GAP_STATUS_OPEN,
        channel="voice",
        resolution_note="",
    )
    from datetime import datetime, timezone

    row.first_seen_at = datetime.now(timezone.utc)
    row.last_seen_at = row.first_seen_at
    payload = serialise(row)

    assert "tenant_id" not in payload
    assert "question_hash" not in payload
    assert payload["question"] == "Do you take Bkash?"
    assert payload["occurrences"] == 2


def test_top_questions_is_ordered_by_how_often_they_were_asked():
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    rows = [
        KnowledgeGap(question="a", occurrences=1, last_seen_at=now),
        KnowledgeGap(question="b", occurrences=7, last_seen_at=now),
        KnowledgeGap(question="c", occurrences=3, last_seen_at=now),
    ]
    assert top_questions(rows, limit=2) == [
        {"question": "b", "occurrences": 7},
        {"question": "c", "occurrences": 3},
    ]
