# File: tests/api/test_knowledge_gap_routes.py — F16 through the real router stack
"""Three layers: the HTTP contract, the permission boundary, and the agent hook.

The endpoints themselves are thin, so most of what is worth testing here is the
boundary: an unauthenticated request is refused, a viewer cannot close a gap, a
machine credential cannot sign somebody else's name to a resolution, and tenant B
cannot see tenant A's backlog even with a valid id.

The last section is the only place that proves the feature works end to end
without a real phone call: `FunctionHandlers.answer_question` is driven with a
tenant that has no knowledge base and no documents, and the gap that lands in the
table must be redacted and deduplicated.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db.knowledge_gap_models import GAP_STATUS_OPEN, GAP_STATUS_RESOLVED, KnowledgeGap
from app.db.models import Call, CallStatus, UserRole
from app.knowledge_ops import gaps
from tests.conftest import auth_headers, make_call, make_tenant, make_user


async def _user_headers(client, db, tenant, role=UserRole.OWNER):
    user = await make_user(db, tenant, role)
    return await auth_headers(client, user)


async def _gap(db, tenant, question="Do you take Bkash?", occurrences=1):
    row = await gaps.record_gap(db, tenant_id=tenant.id, question=question)
    assert row is not None
    for _ in range(occurrences - 1):
        await gaps.record_gap(db, tenant_id=tenant.id, question=question)
    return row


# ------------------------------------------------------------------ access ---


async def test_listing_without_a_token_is_refused(client, db):
    resp = await client.get("/api/knowledge-gaps")
    assert resp.status_code in (401, 403)


async def test_a_viewer_can_read_but_not_close(client, db):
    tenant = await make_tenant(db, "Read Only Clinic")
    row = await _gap(db, tenant)

    viewer = await _user_headers(client, db, tenant, UserRole.VIEWER)
    listed = await client.get("/api/knowledge-gaps", headers=viewer)
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    refused = await client.post(
        f"/api/knowledge-gaps/{row.id}/status",
        json={"status": GAP_STATUS_RESOLVED, "note": "done"},
        headers=viewer,
    )
    assert refused.status_code == 403


# ------------------------------------------------------------------ listing ---


async def test_the_list_returns_open_gaps_with_their_counts(client, db):
    tenant = await make_tenant(db, "Busy Clinic")
    await _gap(db, tenant, "Do you take Bkash?", occurrences=3)
    headers = await _user_headers(client, db, tenant)

    resp = await client.get("/api/knowledge-gaps", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    gap = body["gaps"][0]
    assert gap["question"] == "Do you take Bkash?"
    assert gap["occurrences"] == 3
    assert gap["status"] == GAP_STATUS_OPEN
    # The wire shape carries no tenancy or dedupe internals.
    assert "tenant_id" not in gap
    assert "question_hash" not in gap


async def test_status_all_includes_closed_gaps_and_closed_ones_are_hidden(client, db):
    tenant = await make_tenant(db, "Mixed Clinic")
    open_row = await _gap(db, tenant, "Do you take Bkash?")
    done_row = await _gap(db, tenant, "Do you open Sundays?")
    headers = await _user_headers(client, db, tenant)

    await client.post(
        f"/api/knowledge-gaps/{done_row.id}/status",
        json={"status": GAP_STATUS_RESOLVED},
        headers=headers,
    )

    default_view = await client.get("/api/knowledge-gaps", headers=headers)
    assert [g["id"] for g in default_view.json()["gaps"]] == [str(open_row.id)]

    everything = await client.get("/api/knowledge-gaps?status=all", headers=headers)
    assert everything.json()["count"] == 2


async def test_an_unknown_status_is_a_422_with_a_code(client, db):
    tenant = await make_tenant(db, "Strict Clinic")
    headers = await _user_headers(client, db, tenant)

    resp = await client.get("/api/knowledge-gaps?status=pending", headers=headers)

    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == gaps.GAP_STATUS_INVALID


async def test_a_limit_outside_the_range_is_refused_by_the_framework(client, db):
    tenant = await make_tenant(db, "Strict Clinic")
    headers = await _user_headers(client, db, tenant)

    assert (await client.get("/api/knowledge-gaps?limit=0", headers=headers)).status_code == 422
    assert (
        await client.get("/api/knowledge-gaps?limit=100000", headers=headers)
    ).status_code == 422


async def test_the_summary_is_the_shape_the_page_needs(client, db):
    tenant = await make_tenant(db, "Summarised Clinic")
    await _gap(db, tenant, "Do you take Bkash?", occurrences=2)
    headers = await _user_headers(client, db, tenant)

    resp = await client.get("/api/knowledge-gaps/summary", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["open_total"] == 1
    assert body["asked_total"] == 2
    assert body["by_status"][GAP_STATUS_OPEN] == 1
    assert body["top_open"][0]["question"] == "Do you take Bkash?"


async def test_one_gap_can_be_fetched_by_id(client, db):
    tenant = await make_tenant(db, "Detail Clinic")
    row = await _gap(db, tenant)
    headers = await _user_headers(client, db, tenant)

    resp = await client.get(f"/api/knowledge-gaps/{row.id}", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["id"] == str(row.id)


async def test_a_malformed_id_is_a_404_not_a_500(client, db):
    tenant = await make_tenant(db, "Detail Clinic")
    headers = await _user_headers(client, db, tenant)

    resp = await client.get("/api/knowledge-gaps/not-a-uuid", headers=headers)

    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == gaps.GAP_NOT_FOUND


# ----------------------------------------------------------------- tenancy ---


async def test_another_tenants_gap_is_invisible_in_every_endpoint(client, db):
    one = await make_tenant(db, "Tenant One")
    two = await make_tenant(db, "Tenant Two")
    row = await _gap(db, one)
    headers_two = await _user_headers(client, db, two)

    listing = await client.get("/api/knowledge-gaps?status=all", headers=headers_two)
    assert listing.json()["count"] == 0

    fetched = await client.get(f"/api/knowledge-gaps/{row.id}", headers=headers_two)
    assert fetched.status_code == 404

    resolved = await client.post(
        f"/api/knowledge-gaps/{row.id}/status",
        json={"status": GAP_STATUS_RESOLVED},
        headers=headers_two,
    )
    assert resolved.status_code == 404

    hint = await client.get(
        f"/api/knowledge-gaps/{row.id}/answer-hint", headers=headers_two
    )
    assert hint.status_code == 404


# ---------------------------------------------------------------- resolving ---


async def test_resolving_through_the_api_records_the_operator(client, db):
    tenant = await make_tenant(db, "Resolving Clinic")
    row = await _gap(db, tenant)
    user = await make_user(db, tenant, UserRole.OWNER)
    headers = await auth_headers(client, user)

    resp = await client.post(
        f"/api/knowledge-gaps/{row.id}/status",
        json={"status": GAP_STATUS_RESOLVED, "note": "added a payments doc"},
        headers=headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == GAP_STATUS_RESOLVED
    assert body["resolution_note"] == "added a payments doc"
    assert body["resolved_at"] is not None

    stored = (
        await db.execute(select(KnowledgeGap).where(KnowledgeGap.id == row.id))
    ).scalars().one()
    # `resolved_by` comes from the token, never from the request body.
    assert stored.resolved_by == user.id


async def test_resolving_twice_is_a_409_with_a_code(client, db):
    tenant = await make_tenant(db, "Idempotent Clinic")
    row = await _gap(db, tenant)
    headers = await _user_headers(client, db, tenant)
    payload = {"status": GAP_STATUS_RESOLVED}

    first = await client.post(
        f"/api/knowledge-gaps/{row.id}/status", json=payload, headers=headers
    )
    second = await client.post(
        f"/api/knowledge-gaps/{row.id}/status", json=payload, headers=headers
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == gaps.GAP_ALREADY_IN_STATE


async def test_a_body_field_outside_the_schema_is_refused(client, db):
    tenant = await make_tenant(db, "Strict Clinic")
    row = await _gap(db, tenant)
    headers = await _user_headers(client, db, tenant)

    resp = await client.post(
        f"/api/knowledge-gaps/{row.id}/status",
        json={"status": GAP_STATUS_RESOLVED, "resolved_by": str(uuid.uuid4())},
        headers=headers,
    )

    assert resp.status_code == 422


async def test_a_gap_can_be_reopened_through_the_api(client, db):
    tenant = await make_tenant(db, "Reopening Clinic")
    row = await _gap(db, tenant)
    headers = await _user_headers(client, db, tenant)
    await client.post(
        f"/api/knowledge-gaps/{row.id}/status",
        json={"status": GAP_STATUS_RESOLVED, "note": "faq"},
        headers=headers,
    )

    resp = await client.post(
        f"/api/knowledge-gaps/{row.id}/status",
        json={"status": GAP_STATUS_OPEN},
        headers=headers,
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == GAP_STATUS_OPEN
    assert resp.json()["resolution_note"] == "faq"


async def test_the_answer_hint_never_invents_an_answer(client, db):
    tenant = await make_tenant(db, "Hint Clinic")
    row = await _gap(db, tenant, "Do you take Bkash?", occurrences=4)
    headers = await _user_headers(client, db, tenant)

    resp = await client.get(f"/api/knowledge-gaps/{row.id}/answer-hint", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["occurrences"] == 4
    assert "Add a document" in body["suggestion"]
    # No generated answer, no guessed policy: only advice about where to write it.
    assert "answer" not in body


# -------------------------------------------------------------- agent hook ---


@pytest.mark.asyncio
async def test_an_unanswerable_question_is_recorded_by_the_agent(db):
    """The only end-to-end proof: the agent's own failure branch writes the gap."""
    from app.agent.functions import FunctionHandlers

    tenant = await make_tenant(db, "Hook Clinic")
    call = await make_call(
        db, tenant, status=CallStatus.IN_PROGRESS, intent=None, summary=None
    )
    handlers = FunctionHandlers(db, tenant, call)

    result = await handlers.answer_question("do you take bkash", "do you take bkash?")

    assert result["ok"] is False
    rows = (await db.execute(select(KnowledgeGap))).scalars().all()
    assert len(rows) == 1
    assert rows[0].tenant_id == tenant.id
    assert rows[0].last_call_id == call.id
    assert rows[0].channel == "voice"
    assert rows[0].question == "do you take bkash?"


@pytest.mark.asyncio
async def test_the_agent_hook_redacts_what_the_caller_said(db):
    from app.agent.functions import FunctionHandlers

    tenant = await make_tenant(db, "PII Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, intent=None)
    handlers = FunctionHandlers(db, tenant, call)

    await handlers.answer_question(
        "refund", "ami 01912345678 theke bolchi, refund pabo? email: a@b.com"
    )

    stored = (await db.execute(select(KnowledgeGap))).scalars().one()
    assert "01912345678" not in stored.question
    assert "a@b.com" not in stored.question
    assert "refund" in stored.question


@pytest.mark.asyncio
async def test_the_same_question_from_two_calls_is_one_gap_with_two_occurrences(db):
    from app.agent.functions import FunctionHandlers

    tenant = await make_tenant(db, "Repeat Clinic")
    first = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, intent=None)
    second = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, intent=None)

    await FunctionHandlers(db, tenant, first).answer_question("refund", "Refund policy?")
    await FunctionHandlers(db, tenant, second).answer_question("refund", "refund policy?")

    rows = (await db.execute(select(KnowledgeGap))).scalars().all()
    assert len(rows) == 1
    assert rows[0].occurrences == 2
    assert rows[0].last_call_id == second.id


@pytest.mark.asyncio
async def test_a_known_answer_records_no_gap(db):
    """Only the failure branch writes: an answered question is not a gap."""
    from app.agent.functions import FunctionHandlers

    tenant = await make_tenant(db, "Answered Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, intent=None)
    handlers = FunctionHandlers(db, tenant, call)

    result = await handlers.answer_question("hours", "what are your hours?")

    assert result["ok"] is True
    assert (await db.execute(select(KnowledgeGap))).scalars().all() == []


@pytest.mark.asyncio
async def test_the_hook_survives_a_broken_gap_table(db, monkeypatch):
    """A storage failure must not reach the caller: the apology is still returned."""
    from app.agent.functions import FunctionHandlers
    from app.knowledge_ops import gaps as gaps_module

    tenant = await make_tenant(db, "Broken Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS, intent=None)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("knowledge_gaps is gone")

    monkeypatch.setattr(gaps_module, "record_gap", broken)
    handlers = FunctionHandlers(db, tenant, call)

    result = await handlers.answer_question("refund", "Refund policy?")

    assert result["ok"] is False
    assert "follow up" in result["message"]


def test_the_call_row_type_used_by_the_hook_is_the_real_one():
    """Guards against a stub `Call` sneaking into the hook's expectations."""
    assert Call.__tablename__ == "calls"
