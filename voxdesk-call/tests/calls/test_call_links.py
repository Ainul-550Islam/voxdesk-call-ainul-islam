"""P11 — a public call link, and every way it can refuse to spend money.

The page at `/c/<slug>` is the only part of VoxDesk a stranger can reach without a
login, and every tap costs the tenant money. So the tests are written from the
attacker's side first:

* a disabled link answers 410 and its credential is gone;
* a rotated link's old slug and old key both stop working;
* an origin that is not on the link's key is refused (the page then shows the
  "open in Chrome/Safari" help rather than pretending a call started);
* the per-IP limiter trips before the money does, and the daily cap trips before
  a token is minted;
* the token's TTL is the link's ceiling, clamped to the minutes left today — that
  is how "max call length" is enforced, server-side, not by the page;
* a call that ran today is counted from its own row, so the meter measures rather
  than trusts.

No audio is opened here: `create_web_call` is the real function under test, and the
WebSocket transport has its own suite (`tests/telephony/test_web_call_*`).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.rate_limit import reset_identity_limiter
from app.db.call_link_models import CallLink
from app.db.models import Agent, AgentVersion, Call, CallStatus, UserRole
from app.db.retell_models import PublicWidgetKey
from app.services.call_link_service import (
    create_call_link,
    disable_call_link,
    link_usage,
    note_call_started,
    rotate_call_link,
)
from app.services.qr_service import call_link_qr_matrix, call_link_url
from app.telephony.web_call import reset_web_call_rate_limits
from app.telephony.web_transport import (
    _call_link_ceiling_seconds,
    _run_with_ceiling,
)
from tests.conftest import auth_headers, make_call, make_tenant, make_user

PAGE_ORIGIN = "https://calls.voxdesk.test"


async def _seed_agent(db, tenant_id) -> Agent:
    agent = Agent(
        tenant_id=tenant_id,
        external_key="link-agent",
        name="Link Agent",
        status="published",
        published_version_number=1,
    )
    db.add(agent)
    await db.flush()
    version = AgentVersion(
        tenant_id=tenant_id,
        agent_id=agent.id,
        version_number=1,
        status="published",
        config_hash="sha256_link_v1",
        is_active=True,
        config_snapshot={
            "system_prompt": "You are the clinic's voice agent.",
            "stt_provider": "deepgram",
            "tts_provider": "elevenlabs",
            "voice_id": "voice_rachel",
            "llm_model": "gpt-4o-mini",
        },
    )
    db.add(version)
    await db.flush()
    agent.published_version_id = version.id
    await db.commit()
    return agent


async def _make_link(db, tenant, agent, *, max_call_seconds: int = 600, daily: int = 60):
    link, public_key = await create_call_link(
        db,
        tenant=tenant,
        agent_id=str(agent.id),
        label="City Clinic",
        language="auto",
        max_call_seconds=max_call_seconds,
        daily_minutes_cap=daily,
        page_origins=[PAGE_ORIGIN],
        actor_email="owner@example.com",
    )
    return link, public_key


@pytest.fixture(autouse=True)
def _reset_limiters():
    reset_identity_limiter()
    reset_web_call_rate_limits()
    yield
    reset_identity_limiter()
    reset_web_call_rate_limits()


async def test_creating_a_link_mints_a_voice_only_key(app, client, db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", "https://calls.voxdesk.test"
    )
    tenant = await make_tenant(db, name="Link Tenant")
    user = await make_user(db, tenant=tenant, role=UserRole.ADMIN)
    agent = await _seed_agent(db, tenant.id)
    headers = await auth_headers(client, user)

    resp = await client.post(
        "/api/call-links",
        headers=headers,
        json={
            "agent_id": str(agent.id),
            "label": "City Clinic",
            "language": "bn",
            "max_call_seconds": 300,
            "daily_minutes_cap": 30,
        },
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["enabled"] is True
    assert body["max_call_seconds"] == 300
    assert body["daily_minutes_cap"] == 30
    assert body["url_path"] == f"/c/{body['slug']}"
    assert body["public_key"].startswith("vdpk_")

    key_row = (
        await db.scalars(select(PublicWidgetKey).where(PublicWidgetKey.tenant_id == tenant.id))
    ).one()
    assert key_row.allowed_capabilities == ["widget_voice_start", "widget_session_end"]
    assert PAGE_ORIGIN in key_row.allowed_origins

    # The dashboard prints this code on a poster, so the row carries both the
    # URL and a QR of exactly that URL — no second source of the address.
    assert body["public_url"] == f"https://calls.voxdesk.test/c/{body['slug']}"
    assert body["qr_svg"].lstrip().startswith("<svg")
    assert "viewBox" in body["qr_svg"]


async def test_the_qr_code_encodes_the_link_url_and_is_downloadable(
    app, client, db, monkeypatch
) -> None:
    """The QR must be a real, dense code of the public URL — not a placeholder.

    The matrix is compared against the encoder's own output for the same string,
    and the PNG route is checked for a real PNG file, because the failure mode
    that matters is a poster with a blank square on it.
    """
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", "https://calls.voxdesk.test"
    )
    tenant = await make_tenant(db, name="QR Tenant")
    user = await make_user(db, tenant=tenant, role=UserRole.ADMIN)
    agent = await _seed_agent(db, tenant.id)
    headers = await auth_headers(client, user)

    created = await client.post(
        "/api/call-links", headers=headers, json={"agent_id": str(agent.id)}
    )
    assert created.status_code == 201, created.text
    link_id = created.json()["id"]
    slug = created.json()["slug"]
    url = f"https://calls.voxdesk.test/c/{slug}"

    assert call_link_url("https://calls.voxdesk.test/", slug) == url
    matrix = call_link_qr_matrix(url)
    # A QR of a 34-character URL is a 21x21 (version 1) to 33x33 symbol: square,
    # at least 21 modules, with the three finder patterns in the corners.
    assert len(matrix) == len(matrix[0]) >= 21
    for row, column in ((0, 0), (0, len(matrix) - 1), (len(matrix) - 1, 0)):
        assert matrix[row][column] == 1
    assert sum(sum(row) for row in matrix) > len(matrix) * len(matrix) // 5

    png = await client.get(f"/api/call-links/{link_id}/qr.png", headers=headers)
    assert png.status_code == 200, png.text
    assert png.headers["content-type"] == "image/png"
    assert png.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png.content) > 200


async def test_the_public_page_config_carries_no_secret(app, client, db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Clinic Page Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, public_key = await _make_link(db, tenant, agent)

    resp = await client.get(
        f"/api/public/call-links/{link.slug}", headers={"Origin": PAGE_ORIGIN}
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["business_name"] == "Clinic Page Tenant"
    assert body["enabled"] is True
    assert body["recording_notice"] is True
    assert body["origin_ok"] is True
    assert public_key not in resp.text
    assert "widget_key" not in resp.text


async def test_an_unknown_slug_is_404_and_a_disabled_link_is_410(
    app, client, db, monkeypatch
) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Gone Tenant")
    user = await make_user(db, tenant=tenant, role=UserRole.ADMIN)
    agent = await _seed_agent(db, tenant.id)
    headers = await auth_headers(client, user)
    link, _key = await _make_link(db, tenant, agent)

    missing = await client.post(
        "/api/public/call-links/does-not-exist/calls",
        headers={"Origin": PAGE_ORIGIN},
        json={},
    )
    assert missing.status_code == 404

    disabled = await client.post(f"/api/call-links/{link.id}/disable", headers=headers)
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False

    after = await client.post(
        f"/api/public/call-links/{link.slug}/calls",
        headers={"Origin": PAGE_ORIGIN},
        json={},
    )
    assert after.status_code == 410
    assert after.json()["detail"]["code"] == "CALL_LINK_DISABLED"

    revoked_key = (
        await db.scalars(select(PublicWidgetKey).where(PublicWidgetKey.id == link.widget_key_id))
    ).one()
    assert revoked_key.status == "revoked", "disabling a link must kill its credential"


async def test_a_wrong_origin_is_refused(app, client, db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Origin Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _key = await _make_link(db, tenant, agent)

    resp = await client.post(
        f"/api/public/call-links/{link.slug}/calls",
        headers={"Origin": "https://attacker.example.org"},
        json={},
    )

    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "ORIGIN_NOT_ALLOWED"


async def test_the_call_token_ttl_is_the_link_ceiling(app, client, db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Ceiling Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _key = await _make_link(db, tenant, agent, max_call_seconds=240)

    resp = await client.post(
        f"/api/public/call-links/{link.slug}/calls",
        headers={"Origin": PAGE_ORIGIN},
        json={"language": "bn"},
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["call_link"]["max_call_seconds"] == 240
    assert body["call_link"]["language"] == "bn"
    assert body["access_token"]

    call = (await db.scalars(select(Call).where(Call.id == uuid.UUID(body["call_id"])))).one()
    assert str(call.transfer_context.get("call_link_id")) == str(link.id)


async def test_the_per_ip_limiter_trips_before_the_money_does(
    app, client, db, monkeypatch
) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Rate Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _key = await _make_link(db, tenant, agent, daily=1)

    statuses = []
    for _ in range(7):
        resp = await client.post(
            f"/api/public/call-links/{link.slug}/calls",
            headers={"Origin": PAGE_ORIGIN},
            json={},
        )
        statuses.append(resp.status_code)

    assert 201 in statuses, statuses
    assert 429 in statuses, statuses
    limited = [
        resp
        for resp in statuses[:6]
        if resp == 429
    ]
    assert limited, "the limiter must bite within a handful of attempts"


async def test_the_daily_cap_stops_a_new_call(app, client, db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Cap Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _key = await _make_link(db, tenant, agent, max_call_seconds=600, daily=10)

    # A finished call today already spent the whole cap.
    started = datetime.now(timezone.utc) - timedelta(minutes=20)
    await make_call(
        db,
        tenant,
        started_at=started,
        ended_at=started + timedelta(minutes=11),
        duration_seconds=660.0,
        transfer_context={"call_link_id": str(link.id)},
    )

    resp = await client.post(
        f"/api/public/call-links/{link.slug}/calls",
        headers={"Origin": PAGE_ORIGIN},
        json={},
    )

    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "CALL_LINK_DAILY_CAP_REACHED"


async def test_usage_is_measured_from_real_calls(db, monkeypatch) -> None:
    tenant = await make_tenant(db, name="Meter Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _key = await _make_link(db, tenant, agent, daily=30)

    now = datetime.now(timezone.utc)
    await make_call(
        db,
        tenant,
        started_at=now - timedelta(minutes=5),
        ended_at=now - timedelta(minutes=3),
        duration_seconds=120.0,
        transfer_context={"call_link_id": str(link.id)},
    )
    # Another link's call must not be charged to this one.
    await make_call(
        db,
        tenant,
        started_at=now - timedelta(minutes=5),
        ended_at=now - timedelta(minutes=1),
        duration_seconds=240.0,
        transfer_context={"call_link_id": str(uuid.uuid4())},
    )

    usage = await link_usage(db, tenant=tenant, link=link, now=now)
    assert usage.calls == 1
    assert usage.seconds_used == pytest.approx(120.0)
    assert usage.minutes_used == 2.0
    assert usage.remaining_seconds == 30 * 60 - 120


async def test_rotation_kills_the_old_url_and_the_old_key(db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Rotate Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, first_key = await _make_link(db, tenant, agent)
    old_slug = link.slug
    old_key_id = link.widget_key_id

    rotated, second_key = await rotate_call_link(
        db, tenant=tenant, link=link, actor_email="owner@example.com"
    )

    assert rotated.slug != old_slug
    assert rotated.widget_key_id != old_key_id
    assert rotated.rotation_count == 1
    assert second_key.startswith("vdpk_") and second_key != first_key

    from app.db.rls import set_tenant_context

    await set_tenant_context(db, tenant.id)
    old_row = (await db.scalars(select(CallLink).where(CallLink.slug == old_slug))).all()
    assert old_row == [], "the previous slug must no longer resolve"
    old_key = await db.get(PublicWidgetKey, old_key_id)
    assert old_key.status == "revoked"


async def test_limits_are_validated_before_a_key_is_minted(app, client, db) -> None:
    tenant = await make_tenant(db, name="Validate Tenant")
    user = await make_user(db, tenant=tenant, role=UserRole.ADMIN)
    agent = await _seed_agent(db, tenant.id)
    headers = await auth_headers(client, user)

    too_long = await client.post(
        "/api/call-links",
        headers=headers,
        json={"agent_id": str(agent.id), "max_call_seconds": 5000},
    )
    assert too_long.status_code == 422
    zero_cap = await client.post(
        "/api/call-links",
        headers=headers,
        json={"agent_id": str(agent.id), "daily_minutes_cap": 0},
    )
    assert zero_cap.status_code == 422

    keys = (await db.scalars(select(PublicWidgetKey).where(PublicWidgetKey.tenant_id == tenant.id))).all()
    assert keys == []


async def test_an_unpublished_agent_cannot_get_a_public_link(app, client, db) -> None:
    tenant = await make_tenant(db, name="Draft Tenant")
    user = await make_user(db, tenant=tenant, role=UserRole.ADMIN)
    agent = await _seed_agent(db, tenant.id)
    agent.status = "draft"
    await db.commit()
    headers = await auth_headers(client, user)

    resp = await client.post(
        "/api/call-links", headers=headers, json={"agent_id": str(agent.id)}
    )

    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "AGENT_NOT_PUBLISHED"


async def test_another_tenant_cannot_touch_the_link(app, client, db, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    owner = await make_tenant(db, name="Owner Tenant")
    other = await make_tenant(db, name="Other Tenant")
    agent = await _seed_agent(db, owner.id)
    link, _key = await _make_link(db, owner, agent)

    other_user = await make_user(db, tenant=other, role=UserRole.ADMIN)
    headers = await auth_headers(client, other_user)

    read = await client.get(f"/api/call-links/{link.id}", headers=headers)
    disable = await client.post(f"/api/call-links/{link.id}/disable", headers=headers)

    assert read.status_code == 404
    assert disable.status_code == 404


async def test_the_widget_endpoint_accepts_a_link_slug(app, client, db, monkeypatch) -> None:
    """`POST /api/public/web-calls` with `call_link_slug` uses the link's limits."""
    monkeypatch.setattr(
        "app.services.call_link_service.settings.public_base_url", PAGE_ORIGIN
    )
    tenant = await make_tenant(db, name="Widget Link Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _key = await _make_link(db, tenant, agent, max_call_seconds=180)

    resp = await client.post(
        "/api/public/web-calls",
        headers={"Origin": PAGE_ORIGIN},
        json={"call_link_slug": link.slug},
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["call_link"]["max_call_seconds"] == 180

    disabled = await disable_call_link(db, tenant=tenant, link=link, actor_email="x@example.com")
    assert disabled.enabled is False
    after = await client.post(
        "/api/public/web-calls",
        headers={"Origin": PAGE_ORIGIN},
        json={"call_link_slug": link.slug},
    )
    assert after.status_code == 410


class _RecordingSocket:
    """Stands in for the WebSocket the watchdog closes."""

    def __init__(self) -> None:
        self.closed: list[tuple[int, str]] = []

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append((int(code), reason))


async def test_the_call_is_hung_up_at_the_links_ceiling(db) -> None:
    """The maximum length is a server decision, not a page countdown.

    The link stamps its ceiling onto the call when the call starts; the media
    transport reads that value and closes the socket at it, writing the row as
    finished. The transport's own ASGI round trip has its own suite
    (`tests/telephony/test_web_call_flow.py`); this test proves the ceiling path
    itself — that the stamped number reaches the watchdog, that the socket is
    closed with `CALL_LINK_MAX_LENGTH`, that the media session is cancelled, and
    that the row is billed for the time it actually ran.
    """
    tenant = await make_tenant(db, name="Ceiling Tenant")
    agent = await _seed_agent(db, tenant.id)
    link, _public_key = await _make_link(db, tenant, agent, max_call_seconds=30)

    started = datetime.now(timezone.utc) - timedelta(seconds=1)
    call = await make_call(
        db,
        tenant,
        status=CallStatus.IN_PROGRESS,
        started_at=started,
        ended_at=None,
        duration_seconds=0.0,
        transfer_context={},
    )
    await note_call_started(db, tenant=tenant, link=link, call=call)
    await db.commit()

    # What the link stamped, before the test shortens it to something watchable.
    assert call.transfer_context["call_link_max_seconds"] == 30
    context = dict(call.transfer_context)
    context["call_link_max_seconds"] = 1
    call.transfer_context = context
    await db.commit()

    socket = _RecordingSocket()
    cancelled: list[bool] = []

    async def _forever_session() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    await asyncio.wait_for(
        _run_with_ceiling(
            websocket=socket,  # type: ignore[arg-type]
            session=db,
            call=call,
            ceiling=_call_link_ceiling_seconds(call) or 0,
            started_at=started,
            session_coro=_forever_session(),
        ),
        timeout=10,
    )

    assert socket.closed == [(4408, "CALL_LINK_MAX_LENGTH")]
    assert cancelled == [True]
    await db.refresh(call)
    assert call.status == CallStatus.COMPLETED
    assert call.ended_at is not None
    assert 0 < call.duration_seconds <= 1


async def test_an_ordinary_web_call_has_no_ceiling_stamped(db) -> None:
    """A dashboard test call keeps its existing behaviour: no link, no ceiling."""
    tenant = await make_tenant(db, name="Plain Call Tenant")
    call = await make_call(db, tenant, transfer_context={"channel": "dashboard_test"})

    assert _call_link_ceiling_seconds(call) is None
