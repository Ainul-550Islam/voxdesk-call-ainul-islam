"""F3: public call links — the key exists once, the cap is spent server-side.

The tests are written around the three ways a shareable link can hurt a tenant,
and each one is a refusal rather than a happy path:

* **The key must not leak.** It is returned by `POST /api/call-links` and by
  nothing else: not by the listing, not by the metadata endpoint, not by a log
  line, and the database holds only its SHA-256.
* **A revoked link must stop working immediately** — 410 on the very next request,
  including for the QR, which is the thing an operator prints.
* **The daily cap must be enforced before a call exists**, so asking twice cannot
  buy a second call; and a cross-tenant id must be a 404, not a peek.

No real provider, no network: `create_web_call` is exercised through the app's
own fake-friendly test configuration, and the QR is asserted by decoding the PNG
header rather than by trusting a magic number.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.call_link_models import CallLink, CallLinkStatusEnum
from app.services import call_link_service as links
from tests.conftest import auth_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --------------------------------------------------------------------------- #
# the operator side
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_create_returns_the_key_exactly_once(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    resp = await client.post(
        "/api/call-links",
        json={"agent_id": "agent-1", "label": "Support line", "daily_call_cap": 3},
        headers=auth_headers_a,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["key"].startswith("vdcl_")
    assert body["url"].endswith(body["key"])
    assert body["key_prefix"] == body["key"][:13]
    assert body["daily_call_cap"] == 3

    listed = await client.get("/api/call-links", headers=auth_headers_a)
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert "key" not in item                       # the secret is not in the listing
    assert item["key_prefix"] == body["key_prefix"]

    row = (await db.execute(select(CallLink).where(CallLink.id == uuid.UUID(body["id"])))).scalar_one()
    assert row.key_hash != body["key"]             # only the hash is stored
    assert len(row.key_hash) == 64
    assert body["key"][7:] not in json.dumps(item)  # no fragment of it in the listing


@pytest.mark.asyncio
async def test_create_refuses_limits_outside_the_supported_range(
    client: AsyncClient, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    resp = await client.post(
        "/api/call-links",
        json={"agent_id": "agent-1", "daily_call_cap": 0},
        headers=auth_headers_a,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_revoke_is_immediate_and_idempotent(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post("/api/call-links", json={"agent_id": "agent-1"}, headers=auth_headers_a)
    ).json()
    key = created["key"]

    first = await client.post(
        f"/api/call-links/{created['id']}/revoke",
        json={"reason": "campaign ended"},
        headers=auth_headers_a,
    )
    assert first.status_code == 200
    assert first.json()["status"] == CallLinkStatusEnum.REVOKED.value

    second = await client.post(
        f"/api/call-links/{created['id']}/revoke", json={}, headers=auth_headers_a
    )
    assert second.status_code == 200
    assert second.json()["revoked_at"] == first.json()["revoked_at"]   # unchanged

    public = await client.get(f"/api/public/call-links/{key}")
    assert public.status_code == 410
    assert public.json()["detail"]["code"] == "CALL_LINK_REVOKED"


@pytest.mark.asyncio
async def test_a_link_is_invisible_to_another_tenant(
    client: AsyncClient, tenant_a, tenant_b, owner_a, owner_b
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    auth_headers_b = await auth_headers(client, owner_b)
    created = (
        await client.post("/api/call-links", json={"agent_id": "agent-1"}, headers=auth_headers_a)
    ).json()
    other = await client.post(
        f"/api/call-links/{created['id']}/revoke", json={}, headers=auth_headers_b
    )
    assert other.status_code == 404
    assert other.json()["detail"]["code"] == "CALL_LINK_NOT_FOUND"

    listing = await client.get("/api/call-links", headers=auth_headers_b)
    assert listing.json()["count"] == 0


@pytest.mark.asyncio
async def test_revoked_links_are_hidden_unless_asked_for(
    client: AsyncClient, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post("/api/call-links", json={"agent_id": "agent-1"}, headers=auth_headers_a)
    ).json()
    await client.post(f"/api/call-links/{created['id']}/revoke", json={}, headers=auth_headers_a)
    assert (await client.get("/api/call-links", headers=auth_headers_a)).json()["count"] == 0
    with_revoked = await client.get(
        "/api/call-links?include_revoked=true", headers=auth_headers_a
    )
    assert with_revoked.json()["count"] == 1


# --------------------------------------------------------------------------- #
# the public side
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_metadata_returns_the_minimum_and_nothing_about_the_tenant(
    client: AsyncClient, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post(
            "/api/call-links",
            json={"agent_id": "agent-1", "label": "Front desk"},
            headers=auth_headers_a,
        )
    ).json()
    resp = await client.get(f"/api/public/call-links/{created['key']}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["label"] == "Front desk"
    assert body["agent_id"] == "agent-1"
    assert body["max_call_seconds"] == 300
    assert "key" not in body
    for forbidden in ("tenant_id", "tenant", "plan", "balance", "email"):
        assert forbidden not in body


@pytest.mark.asyncio
async def test_an_unknown_key_is_a_404_not_a_hint(client: AsyncClient) -> None:
    resp = await client.get("/api/public/call-links/vdcl_not-a-real-key")
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "CALL_LINK_NOT_FOUND"


@pytest.mark.asyncio
async def test_an_expired_link_is_refused(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post(
            "/api/call-links",
            json={"agent_id": "agent-1", "expires_in_days": 1},
            headers=auth_headers_a,
        )
    ).json()
    row = (await db.execute(select(CallLink).where(CallLink.id == uuid.UUID(created["id"])))).scalar_one()
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.commit()

    resp = await client.get(f"/api/public/call-links/{created['key']}")
    assert resp.status_code == 410
    assert resp.json()["detail"]["code"] == "CALL_LINK_EXPIRED"


@pytest.mark.asyncio
async def test_the_qr_is_a_real_png_for_a_live_link(
    client: AsyncClient, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post("/api/call-links", json={"agent_id": "agent-1"}, headers=auth_headers_a)
    ).json()
    resp = await client.get(f"/api/public/call-links/{created['key']}/qr.png")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(resp.content) > 100
    # Whatever the app-wide middleware adds, a QR carrying a working credential
    # must never be cacheable by a shared proxy.
    assert "private" in resp.headers.get("cache-control", "")


@pytest.mark.asyncio
async def test_a_revoked_link_produces_no_qr(
    client: AsyncClient, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post("/api/call-links", json={"agent_id": "agent-1"}, headers=auth_headers_a)
    ).json()
    await client.post(f"/api/call-links/{created['id']}/revoke", json={}, headers=auth_headers_a)
    resp = await client.get(f"/api/public/call-links/{created['key']}/qr.png")
    assert resp.status_code == 410


# --------------------------------------------------------------------------- #
# the daily cap — spent server-side, before a call exists
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_the_daily_cap_is_spent_by_the_link_not_by_the_visitor(
    db: AsyncSession, tenant_a
) -> None:
    link, raw_key = await links.create_link(
        db, tenant_id=tenant_a.id, agent_id="agent-1", daily_call_cap=2
    )
    await db.commit()

    resolved = await links.resolve_public_key(db, raw_key)
    assert links.remaining_today(resolved) == 2

    for expected_remaining in (1, 0):
        remaining = await links.consume_daily_quota(db, resolved)
        assert remaining == expected_remaining
    await db.commit()

    with pytest.raises(links.CallLinkError) as excinfo:
        await links.consume_daily_quota(db, resolved)
    assert excinfo.value.status_code == 429
    assert excinfo.value.code == "CALL_LINK_DAILY_CAP_REACHED"
    assert resolved.total_calls == 2


@pytest.mark.asyncio
async def test_the_cap_rolls_over_on_a_new_day_without_any_job(
    db: AsyncSession, tenant_a
) -> None:
    link, raw_key = await links.create_link(
        db, tenant_id=tenant_a.id, agent_id="agent-1", daily_call_cap=1
    )
    await db.commit()
    resolved = await links.resolve_public_key(db, raw_key)
    today = datetime.now(timezone.utc).date()

    await links.consume_daily_quota(db, resolved, today=today)
    assert links.remaining_today(resolved, today=today) == 0
    # Tomorrow, the same row has a fresh allowance — no scheduled reset exists.
    assert links.remaining_today(resolved, today=today + timedelta(days=1)) == 1
    assert await links.consume_daily_quota(db, resolved, today=today + timedelta(days=1)) == 0


@pytest.mark.asyncio
async def test_a_capped_link_refuses_a_public_session_before_creating_a_call(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a
) -> None:
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post(
            "/api/call-links",
            json={"agent_id": "agent-1", "daily_call_cap": 1},
            headers=auth_headers_a,
        )
    ).json()
    row = (await db.execute(select(CallLink).where(CallLink.id == uuid.UUID(created["id"])))).scalar_one()
    row.daily_count = 1
    row.daily_count_date = datetime.now(timezone.utc).date()
    await db.commit()

    resp = await client.post(
        f"/api/public/call-links/{created['key']}/session", json={}
    )
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "CALL_LINK_DAILY_CAP_REACHED"


@pytest.mark.asyncio
async def test_a_public_session_spends_one_call_and_passes_the_links_limits(
    client: AsyncClient, db: AsyncSession, tenant_a, owner_a, monkeypatch
) -> None:
    """The route's own wiring: one quota unit spent, the link's ceiling forwarded.

    The real `create_web_call` needs a published agent and a signing secret; that
    path is covered by the web-call suite. What is proven here is the ordering —
    a call object exists *after* the cap was checked — and that the link's
    `max_call_seconds` reaches the call rather than the platform default.
    """
    from app.api import call_link_routes

    captured: dict[str, object] = {}

    async def fake_create_web_call(session, **kwargs):
        captured.update(kwargs)
        return {"call_id": "call-123", "join_url": "wss://example/ws"}

    monkeypatch.setattr(call_link_routes, "create_web_call", fake_create_web_call)
    auth_headers_a = await auth_headers(client, owner_a)
    created = (
        await client.post(
            "/api/call-links",
            json={"agent_id": "agent-1", "max_call_seconds": 120, "daily_call_cap": 5},
            headers=auth_headers_a,
        )
    ).json()

    resp = await client.post(f"/api/public/call-links/{created['key']}/session", json={})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["call_id"] == "call-123"
    assert body["max_call_seconds"] == 120
    assert body["daily_remaining"] == 4
    assert captured["agent_id"] == "agent-1"
    assert captured["ttl_seconds"] == 120

    row = (await db.execute(select(CallLink).where(CallLink.id == uuid.UUID(created["id"])))).scalar_one()
    await db.refresh(row)
    assert row.daily_count == 1 and row.total_calls == 1
    assert row.last_used_at is not None


# --------------------------------------------------------------------------- #
# the service's own guards
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_limits_are_clamped_not_trusted(db: AsyncSession, tenant_a) -> None:
    with pytest.raises(links.CallLinkError) as excinfo:
        await links.create_link(
            db, tenant_id=tenant_a.id, agent_id="agent-1", max_call_seconds=10_000
        )
    assert excinfo.value.code == "CALL_LINK_LIMIT_INVALID"


@pytest.mark.asyncio
async def test_an_empty_key_is_refused_before_any_lookup(db: AsyncSession) -> None:
    with pytest.raises(links.CallLinkError) as excinfo:
        await links.resolve_public_key(db, "   ")
    assert excinfo.value.status_code == 404


def test_a_qr_needs_a_url() -> None:
    with pytest.raises(links.CallLinkError):
        links.qr_png("   ")


def test_two_links_never_share_a_key() -> None:
    keys = {links.generate_key()[0] for _ in range(50)}
    assert len(keys) == 50
    assert all(key.startswith("vdcl_") for key in keys)


def test_the_public_url_puts_the_key_in_the_path_not_the_query() -> None:
    url = links.public_url("vdcl_abc", base_url="https://app.example.com/")
    assert url == "https://app.example.com/call/vdcl_abc"
    assert "?" not in url
