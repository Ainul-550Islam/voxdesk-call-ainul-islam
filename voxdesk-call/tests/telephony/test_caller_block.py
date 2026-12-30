"""F9 — tenant-scoped inbound caller blocking.

Three layers, deliberately in this order:

1. **The service** (`app/telephony/caller_block.py`): normalisation, the
   reactivate-instead-of-duplicate rule, the 409/422/404 vocabulary, read-time
   expiry, and the fact that unparseable caller ids are admitted.
2. **The API** (`app/api/caller_block_routes.py`): the same rules through the real
   router stack with a real bearer token, including that tenant B can neither read
   nor release tenant A's blocks.
3. **The call path** (`app/telephony/twilio_handler.py`): a blocked caller is
   refused by `<Say>`+`<Hangup>` and — the part that matters — **no `Call` row
   exists afterwards**, on the first delivery or on a Twilio retry. An unblocked
   caller, or one whose block has lapsed, still reaches the media stream.

Nothing here contacts Twilio, and no real number was ever blocked. The webhook
signature is bypassed by the same shared dev harness `tests/test_e2e_guard.py`
uses, so the route can be driven with plain form posts.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.caller_block_models import CallerBlock
from app.db.models import Call
from app.telephony import caller_block as blocks
from app.telephony.caller_block import CallerBlockError
from tests.conftest import auth_headers, make_tenant

BLOCKED_NUMBER = "+15550101234"
OTHER_NUMBER = "+15550109999"
E164_RE = r"^\+[1-9]\d{7,15}$"


# --------------------------------------------------------------------------- #
# service layer
# --------------------------------------------------------------------------- #

async def test_a_number_is_normalised_before_it_is_stored(db):
    tenant = await make_tenant(db, "Normalising Clinic")
    row, created = await blocks.create_block(db, tenant.id, phone="+1 (555) 010-1234")
    await db.commit()

    assert created is True
    assert row.phone_e164 == BLOCKED_NUMBER


async def test_a_number_without_a_country_code_is_refused(db):
    tenant = await make_tenant(db, "Strict Clinic")
    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.create_block(db, tenant.id, phone="5550101234")

    assert excinfo.value.code == blocks.CALLER_BLOCK_PHONE_INVALID
    assert excinfo.value.status_code == 422


@pytest.mark.parametrize("bad", ["", "   ", "client:alice", "sip:alice@example.com", "+1555"])
async def test_things_that_are_not_caller_numbers_are_refused(db, bad):
    tenant = await make_tenant(db, "Endpoint Clinic")
    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.create_block(db, tenant.id, phone=bad)

    assert excinfo.value.code == blocks.CALLER_BLOCK_PHONE_INVALID


async def test_blocking_the_same_number_twice_is_a_conflict(db):
    tenant = await make_tenant(db, "Twice Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="nuisance")
    await db.commit()

    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="again")

    assert excinfo.value.code == blocks.CALLER_BLOCK_EXISTS
    assert excinfo.value.status_code == 409


async def test_the_same_number_in_another_format_is_the_same_block(db):
    tenant = await make_tenant(db, "Format Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    await db.commit()

    # Same caller, different spelling. If the row were keyed on the raw string this
    # would create a second block and the listing would claim to block two callers.
    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.create_block(db, tenant.id, phone="+1 555 010 1234")

    assert excinfo.value.code == blocks.CALLER_BLOCK_EXISTS


async def test_the_same_number_in_another_tenant_is_a_different_block(db):
    tenant_a = await make_tenant(db, "Tenant A Clinic")
    tenant_b = await make_tenant(db, "Tenant B Clinic")

    await blocks.create_block(db, tenant_a.id, phone=BLOCKED_NUMBER)
    row, created = await blocks.create_block(db, tenant_b.id, phone=BLOCKED_NUMBER)
    await db.commit()

    assert created is True
    assert row.tenant_id == tenant_b.id


async def test_a_released_number_can_be_blocked_again_and_the_row_is_reused(db):
    tenant = await make_tenant(db, "Reuse Clinic")
    first, _ = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="first")
    await db.commit()

    await blocks.release_block(db, tenant.id, first.id)
    await db.commit()

    again, created = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="second")
    await db.commit()

    assert created is False
    assert again.id == first.id
    assert again.is_active is True
    assert again.released_at is None
    assert again.reason == "second"

    rows = (await db.execute(select(CallerBlock))).scalars().all()
    assert len(rows) == 1


async def test_an_expired_block_can_be_replaced_without_a_conflict(db):
    tenant = await make_tenant(db, "Lapsed Clinic")
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    row, _ = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, expires_at=past, now=past - timedelta(days=1))
    await db.commit()

    replacement, created = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="new one")
    await db.commit()

    assert created is False
    assert replacement.id == row.id
    assert replacement.reason == "new one"


async def test_an_expiry_in_the_past_is_refused_at_creation(db):
    tenant = await make_tenant(db, "Past Clinic")
    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.create_block(
            db, tenant.id, phone=BLOCKED_NUMBER, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)
        )

    assert excinfo.value.code == blocks.CALLER_BLOCK_EXPIRY_IN_PAST


async def test_a_reason_longer_than_the_column_is_refused(db):
    tenant = await make_tenant(db, "Verbose Clinic")
    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="x" * 300)

    assert excinfo.value.code == blocks.CALLER_BLOCK_REASON_TOO_LONG


async def test_a_block_lapses_by_itself_at_read_time(db):
    tenant = await make_tenant(db, "Lapsing Clinic")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await blocks.create_block(
        db, tenant.id, phone=BLOCKED_NUMBER, expires_at=base + timedelta(hours=1), now=base
    )
    await db.commit()

    during = await blocks.is_blocked(db, tenant.id, BLOCKED_NUMBER, now=base + timedelta(minutes=30))
    after = await blocks.is_blocked(db, tenant.id, BLOCKED_NUMBER, now=base + timedelta(hours=2))

    assert during.blocked is True
    assert after.blocked is False
    assert after.expired is True


async def test_a_naive_expiry_from_the_database_is_treated_as_utc(db):
    """SQLite drops the offset; a naive/aware comparison would 500 on the call path."""
    tenant = await make_tenant(db, "Naive Clinic")
    row = CallerBlock(
        tenant_id=tenant.id,
        phone_e164=BLOCKED_NUMBER,
        expires_at=datetime(2026, 1, 1, 0, 0),  # naive on purpose
        is_active=True,
    )
    db.add(row)
    await db.commit()

    verdict = await blocks.is_blocked(
        db, tenant.id, BLOCKED_NUMBER, now=datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)
    )
    assert verdict.blocked is False
    assert verdict.expired is True


async def test_releasing_an_unknown_block_is_a_404(db):
    tenant = await make_tenant(db, "Unknown Clinic")
    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.release_block(db, tenant.id, uuid.uuid4())

    assert excinfo.value.code == blocks.CALLER_BLOCK_NOT_FOUND
    assert excinfo.value.status_code == 404


async def test_releasing_twice_is_a_conflict_not_a_second_success(db):
    tenant = await make_tenant(db, "Double Release Clinic")
    row, _ = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    await db.commit()
    await blocks.release_block(db, tenant.id, row.id)
    await db.commit()

    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.release_block(db, tenant.id, row.id)

    assert excinfo.value.code == blocks.CALLER_BLOCK_ALREADY_RELEASED
    assert excinfo.value.status_code == 409


async def test_releasing_someone_elses_block_is_a_404(db):
    tenant_a = await make_tenant(db, "Owner Clinic")
    tenant_b = await make_tenant(db, "Other Clinic")
    row, _ = await blocks.create_block(db, tenant_a.id, phone=BLOCKED_NUMBER)
    await db.commit()

    with pytest.raises(CallerBlockError) as excinfo:
        await blocks.release_block(db, tenant_b.id, row.id)

    assert excinfo.value.code == blocks.CALLER_BLOCK_NOT_FOUND


async def test_released_rows_are_hidden_from_the_default_list(db):
    tenant = await make_tenant(db, "List Clinic")
    kept, _ = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    gone, _ = await blocks.create_block(db, tenant.id, phone=OTHER_NUMBER)
    await db.commit()
    await blocks.release_block(db, tenant.id, gone.id)
    await db.commit()

    visible, total = await blocks.list_blocks(db, tenant.id)
    everything, all_total = await blocks.list_blocks(db, tenant.id, include_released=True)

    assert [row.id for row in visible] == [kept.id]
    assert total == 1
    assert {row.id for row in everything} == {kept.id, gone.id}
    assert all_total == 2


async def test_expired_rows_stay_in_the_list_but_are_not_effective(db):
    tenant = await make_tenant(db, "Expired List Clinic")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await blocks.create_block(
        db, tenant.id, phone=BLOCKED_NUMBER, expires_at=base + timedelta(hours=1), now=base
    )
    await db.commit()

    rows, total = await blocks.list_blocks(db, tenant.id)
    payload = blocks.view(rows[0], now=base + timedelta(days=1))

    assert total == 1
    assert payload["state"] == blocks.STATE_EXPIRED
    assert payload["effective"] is False


async def test_the_list_is_this_tenant_only(db):
    tenant_a = await make_tenant(db, "A Clinic")
    tenant_b = await make_tenant(db, "B Clinic")
    await blocks.create_block(db, tenant_a.id, phone=BLOCKED_NUMBER)
    await blocks.create_block(db, tenant_b.id, phone=OTHER_NUMBER)
    await db.commit()

    rows_a, total_a = await blocks.list_blocks(db, tenant_a.id)
    rows_b, total_b = await blocks.list_blocks(db, tenant_b.id)

    assert [row.phone_e164 for row in rows_a] == [BLOCKED_NUMBER]
    assert [row.phone_e164 for row in rows_b] == [OTHER_NUMBER]
    assert (total_a, total_b) == (1, 1)


@pytest.mark.parametrize("caller_id", ["anonymous", "unavailable", "", "client:alice"])
async def test_unparseable_caller_ids_are_admitted_not_blocked(db, caller_id):
    tenant = await make_tenant(db, "Withheld Clinic")
    verdict = await blocks.admit_inbound(db, tenant.id, caller_id)

    assert verdict.blocked is False
    assert verdict.phone == ""


async def test_a_blocked_caller_is_refused_by_admit_inbound(db):
    tenant = await make_tenant(db, "Admit Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="harassment")
    await db.commit()

    verdict = await blocks.admit_inbound(db, tenant.id, "+1 (555) 010-1234")

    assert verdict.blocked is True
    assert verdict.phone == BLOCKED_NUMBER
    assert verdict.reason == "harassment"


async def test_admit_inbound_ignores_another_tenants_block(db):
    tenant_a = await make_tenant(db, "Blocked Clinic")
    tenant_b = await make_tenant(db, "Neighbour Clinic")
    await blocks.create_block(db, tenant_a.id, phone=BLOCKED_NUMBER)
    await db.commit()

    assert (await blocks.admit_inbound(db, tenant_b.id, BLOCKED_NUMBER)).blocked is False


# --------------------------------------------------------------------------- #
# API layer
# --------------------------------------------------------------------------- #

async def _owner(client, db, tenant):
    from tests.conftest import make_user
    from app.db.models import UserRole

    user = await make_user(db, tenant, UserRole.OWNER)
    return await auth_headers(client, user)


async def test_creating_a_block_through_the_api(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _owner(client, db, tenant)

    resp = await client.post(
        "/api/caller-blocks",
        json={"phone": "+1 (555) 010-1234", "reason": "repeated nuisance calls"},
        headers=headers,
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["phone_e164"] == BLOCKED_NUMBER
    assert body["reason"] == "repeated nuisance calls"
    assert body["source"] == "manual"
    assert body["created"] is True
    assert body["effective"] is True


async def test_the_api_refuses_a_duplicate_with_409(client, db):
    tenant = await make_tenant(db, "Duplicate Clinic")
    headers = await _owner(client, db, tenant)

    first = await client.post("/api/caller-blocks", json={"phone": BLOCKED_NUMBER}, headers=headers)
    second = await client.post("/api/caller-blocks", json={"phone": BLOCKED_NUMBER}, headers=headers)

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["error"]["code"] == blocks.CALLER_BLOCK_EXISTS


async def test_the_api_refuses_an_invalid_number_with_422(client, db):
    tenant = await make_tenant(db, "Invalid Clinic")
    headers = await _owner(client, db, tenant)

    resp = await client.post("/api/caller-blocks", json={"phone": "5550101234"}, headers=headers)

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == blocks.CALLER_BLOCK_PHONE_INVALID


async def test_the_api_rejects_an_unknown_field(client, db):
    tenant = await make_tenant(db, "Strict Body Clinic")
    headers = await _owner(client, db, tenant)

    resp = await client.post(
        "/api/caller-blocks", json={"phone": BLOCKED_NUMBER, "source": "spam_feed"}, headers=headers
    )

    # `source` is derived from the credential, never from the body: an API key must
    # not be able to label its own blocks as an operator's decision.
    assert resp.status_code == 422


async def test_listing_requires_a_token(client):
    resp = await client.get("/api/caller-blocks")
    assert resp.status_code in (401, 403)


async def test_listing_returns_only_this_tenants_blocks(client, db):
    tenant_a = await make_tenant(db, "List A")
    tenant_b = await make_tenant(db, "List B")
    await blocks.create_block(db, tenant_a.id, phone=BLOCKED_NUMBER)
    await blocks.create_block(db, tenant_b.id, phone=OTHER_NUMBER)
    await db.commit()
    headers = await _owner(client, db, tenant_a)

    resp = await client.get("/api/caller-blocks", headers=headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [item["phone_e164"] for item in body["items"]] == [BLOCKED_NUMBER]
    assert body["total"] == 1


async def test_check_answers_the_same_question_the_call_path_asks(client, db):
    tenant = await make_tenant(db, "Check Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="harassment")
    await db.commit()
    headers = await _owner(client, db, tenant)

    resp = await client.get("/api/caller-blocks/check", params={"phone": "+15550101234"}, headers=headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["blocked"] is True
    assert body["expired"] is False
    assert body["reason"] == "harassment"


async def test_check_reports_a_lapsed_block_as_expired_and_not_blocked(client, db):
    tenant = await make_tenant(db, "Check Expired Clinic")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await blocks.create_block(
        db, tenant.id, phone=BLOCKED_NUMBER, expires_at=base + timedelta(hours=1), now=base
    )
    await db.commit()
    headers = await _owner(client, db, tenant)

    resp = await client.get("/api/caller-blocks/check", params={"phone": BLOCKED_NUMBER}, headers=headers)

    body = resp.json()
    # The block lapsed in 2026-01-01; "expired" is what makes it different from "never blocked".
    assert body["blocked"] is False
    assert body["expired"] is True


async def test_check_refuses_a_number_it_cannot_parse(client, db):
    tenant = await make_tenant(db, "Check Invalid Clinic")
    headers = await _owner(client, db, tenant)

    resp = await client.get("/api/caller-blocks/check", params={"phone": "nope"}, headers=headers)

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == blocks.CALLER_BLOCK_PHONE_INVALID


async def test_release_through_the_api_lets_the_caller_back_in(client, db):
    tenant = await make_tenant(db, "Release Clinic")
    headers = await _owner(client, db, tenant)
    created = await client.post("/api/caller-blocks", json={"phone": BLOCKED_NUMBER}, headers=headers)
    block_id = created.json()["id"]

    released = await client.delete(f"/api/caller-blocks/{block_id}", headers=headers)
    check = await client.get("/api/caller-blocks/check", params={"phone": BLOCKED_NUMBER}, headers=headers)

    assert released.status_code == 200, released.text
    assert released.json()["state"] == blocks.STATE_RELEASED
    assert check.json()["blocked"] is False


async def test_tenant_b_cannot_release_tenant_a_block(client, db):
    tenant_a = await make_tenant(db, "Release Owner")
    tenant_b = await make_tenant(db, "Release Intruder")
    row, _ = await blocks.create_block(db, tenant_a.id, phone=BLOCKED_NUMBER)
    await db.commit()
    block_id = row.id                       # read before the request: a rollback expires the row
    headers_b = await _owner(client, db, tenant_b)

    resp = await client.delete(f"/api/caller-blocks/{block_id}", headers=headers_b)

    # 404, not 403: confirming the id exists would leak that tenant A blocks numbers.
    assert resp.status_code == 404
    await db.rollback()
    still = (
        await db.execute(select(CallerBlock).where(CallerBlock.id == block_id))
    ).scalar_one()
    assert still.is_active is True


# --------------------------------------------------------------------------- #
# the call path
# --------------------------------------------------------------------------- #

async def post_voice(client, sid, frm, to):
    return await client.post(
        "/telephony/voice", data={"CallSid": sid, "From": frm, "To": to}
    )


async def calls_for(db, tenant):
    return (await db.execute(select(Call).where(Call.tenant_id == tenant.id))).scalars().all()


async def test_a_blocked_caller_is_refused_and_creates_no_call(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    tenant = await make_tenant(db, "Door Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER, reason="harassment")
    await db.commit()

    resp = await post_voice(client, "CA90000000000000000000000000000001", BLOCKED_NUMBER, tenant.twilio_number)

    assert resp.status_code == 200
    assert "Hangup" in resp.text
    assert "Stream" not in resp.text
    assert await calls_for(db, tenant) == []


async def test_a_twilio_retry_is_refused_too_and_still_creates_nothing(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    tenant = await make_tenant(db, "Retry Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    await db.commit()

    for _ in range(2):
        resp = await post_voice(
            client, "CA90000000000000000000000000000002", BLOCKED_NUMBER, tenant.twilio_number
        )
        assert "Hangup" in resp.text

    assert await calls_for(db, tenant) == []


async def test_the_caller_hears_the_configured_message(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    monkeypatch.setattr(settings, "caller_block_reject_message", "No. Goodbye.")
    tenant = await make_tenant(db, "Message Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    await db.commit()

    resp = await post_voice(client, "CA90000000000000000000000000000003", BLOCKED_NUMBER, tenant.twilio_number)

    assert "No. Goodbye." in resp.text


async def test_an_unblocked_caller_still_reaches_the_stream(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    tenant = await make_tenant(db, "Open Clinic")

    resp = await post_voice(client, "CA90000000000000000000000000000004", OTHER_NUMBER, tenant.twilio_number)

    assert resp.status_code == 200
    assert "Stream" in resp.text
    assert len(await calls_for(db, tenant)) == 1


async def test_releasing_the_block_lets_the_call_through(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    tenant = await make_tenant(db, "Release Call Clinic")
    row, _ = await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    await db.commit()
    refused = await post_voice(
        client, "CA90000000000000000000000000000005", BLOCKED_NUMBER, tenant.twilio_number
    )
    assert "Hangup" in refused.text

    await blocks.release_block(db, tenant.id, row.id)
    await db.commit()

    allowed = await post_voice(
        client, "CA90000000000000000000000000000006", BLOCKED_NUMBER, tenant.twilio_number
    )
    assert "Stream" in allowed.text
    assert len(await calls_for(db, tenant)) == 1


async def test_an_expired_block_does_not_refuse_the_call(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    tenant = await make_tenant(db, "Lapse Call Clinic")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await blocks.create_block(
        db, tenant.id, phone=BLOCKED_NUMBER, expires_at=base + timedelta(hours=1), now=base
    )
    await db.commit()

    resp = await post_voice(client, "CA90000000000000000000000000000007", BLOCKED_NUMBER, tenant.twilio_number)

    assert "Stream" in resp.text


async def test_switching_enforcement_off_answers_the_blocked_caller(client, db, monkeypatch):
    tenant = await make_tenant(db, "Switch Clinic")
    await blocks.create_block(db, tenant.id, phone=BLOCKED_NUMBER)
    await db.commit()
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", False)

    resp = await post_voice(client, "CA90000000000000000000000000000008", BLOCKED_NUMBER, tenant.twilio_number)

    assert "Stream" in resp.text
    assert len(await calls_for(db, tenant)) == 1


async def test_a_withheld_caller_is_still_answered(client, db, monkeypatch):
    monkeypatch.setattr(settings, "caller_block_enforcement_enabled", True)
    tenant = await make_tenant(db, "Withheld Call Clinic")

    resp = await post_voice(client, "CA90000000000000000000000000000009", "anonymous", tenant.twilio_number)

    assert "Stream" in resp.text
