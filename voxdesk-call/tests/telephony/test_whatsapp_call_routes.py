"""F5: WhatsApp Cloud calling — signature, idempotency, and an honest refusal.

The feature has one hard security boundary and one uncomfortable truth, and the
tests are organised around both.

**The boundary.** ``POST /api/whatsapp/calls/webhook`` is anonymous and reachable
by anyone on the internet. The only thing that makes it Meta's is
``X-Hub-Signature-256``: an HMAC-SHA256 of the **raw request body** keyed with the
app secret. So the first group of tests is about bytes — a signature computed over
re-serialised JSON, a body swapped after signing, a missing header, an absent
secret — and each one asserts that *nothing happened*: no event row, no call
action, no 200.

**The truth.** This build has no WebRTC media stack, so it cannot answer a
caller's SDP offer. An inbound call is therefore **rejected**, and the test asserts
the reject was issued rather than a pre-accept. A fake success here would be a
call that connects to silence: the caller hears nothing while both sides believe
the call is up.

Everything else is about the parts Meta documents as unreliable: duplicates,
ordering, and a URL that also receives ``messages`` webhooks.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.db.whatsapp_call_models import WhatsAppCallBinding, WhatsAppCallEvent
from app.services import whatsapp_call_service as svc
from app.telephony.provider_errors import ProviderUnavailableError
from app.telephony.providers import whatsapp_meta

APP_SECRET = "test-app-secret-2f8c1d"
VERIFY_TOKEN = "test-verify-token-9a4e"
BUSINESS_NUMBER_ID = "102290129340398"
CALL_ID = "wacid.HBgLMTIxODU1NTI4MjgVAgARGCAyODRQIAFRoA"

SDP_OFFER = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\n"


@pytest.fixture(autouse=True)
def _whatsapp_config(monkeypatch):
    """Every test starts from the same four configured values."""
    monkeypatch.setattr(settings, "whatsapp_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "whatsapp_verify_token", VERIFY_TOKEN)
    monkeypatch.setattr(settings, "whatsapp_access_token", "test-access-token")
    monkeypatch.setattr(settings, "whatsapp_phone_number_id", BUSINESS_NUMBER_ID)
    monkeypatch.setattr(settings, "whatsapp_media_bridge_enabled", False)


class FakeCalling:
    """Records the control actions instead of calling Graph."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def reject(self, *, call_id: str) -> dict[str, Any]:
        self.calls.append(("reject", {"call_id": call_id}))
        return {"calls": [{"id": call_id}]}

    async def pre_accept(self, *, call_id: str, sdp_answer: str) -> dict[str, Any]:
        self.calls.append(("pre_accept", {"call_id": call_id, "sdp": sdp_answer}))
        return {}

    async def accept(self, *, call_id: str, sdp_answer: str) -> dict[str, Any]:
        self.calls.append(("accept", {"call_id": call_id, "sdp": sdp_answer}))
        return {}

    async def terminate(self, *, call_id: str) -> dict[str, Any]:
        self.calls.append(("terminate", {"call_id": call_id}))
        return {}


@pytest.fixture
def fake_calling(monkeypatch) -> FakeCalling:
    fake = FakeCalling()
    monkeypatch.setattr("app.api.whatsapp_call_routes.build_calling_client", lambda: fake)
    return fake


def inbound_connect(call_id: str = CALL_ID, timestamp: str = "1749197480") -> dict[str, Any]:
    """The documented user-initiated call-connect envelope."""
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "102290129340398",
                "changes": [
                    {
                        "field": "calls",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550783881",
                                "phone_number_id": BUSINESS_NUMBER_ID,
                            },
                            "calls": [
                                {
                                    "id": call_id,
                                    "to": "16315553601",
                                    "from": "13175551399",
                                    "event": "connect",
                                    "direction": "USER_INITIATED",
                                    "timestamp": timestamp,
                                    "session": {"sdp_type": "offer", "sdp": SDP_OFFER},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def terminate_event(call_id: str = CALL_ID, timestamp: str = "1749197580") -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "102290129340398",
                "changes": [
                    {
                        "field": "calls",
                        "value": {
                            "metadata": {"phone_number_id": BUSINESS_NUMBER_ID},
                            "calls": [
                                {
                                    "id": call_id,
                                    "to": "16315553601",
                                    "from": "13175551399",
                                    "event": "terminate",
                                    "direction": "USER_INITIATED",
                                    "timestamp": timestamp,
                                    "status": ["Completed"],
                                    "start_time": "1749197480",
                                    "end_time": timestamp,
                                    "duration": "100",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def sign(body: bytes, secret: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def post_webhook(client, payload: dict[str, Any], *, signature: str | None = None):
    body = json.dumps(payload).encode()
    headers = {"content-type": "application/json"}
    headers["x-hub-signature-256"] = sign(body) if signature is None else signature
    return await client.post("/api/whatsapp/calls/webhook", content=body, headers=headers)


async def bind_number(db, tenant, *, phone_number_id: str = BUSINESS_NUMBER_ID, enabled: bool = True):
    row = WhatsAppCallBinding(
        tenant_id=tenant.id,
        phone_number_id=phone_number_id,
        display_number="+13175551399",
        label="Support line",
        enabled=enabled,
    )
    db.add(row)
    await db.commit()
    return row


async def count(db, model) -> int:
    return int(await db.scalar(select(func.count()).select_from(model)) or 0)


# --------------------------------------------------------------------------- #
# the signature: bytes, not JSON
# --------------------------------------------------------------------------- #

def test_the_signature_is_over_raw_bytes_not_reserialised_json() -> None:
    """The mistake this pins: hashing `json.dumps(payload)` instead of the body.

    A verifier written that way passes every hand-built test and rejects every
    real webhook, because Meta's bytes carry spacing and escaping that a
    re-serialise does not reproduce.
    """
    raw = b'{"object":"whatsapp_business_account",  "entry": []}'
    whatsapp_meta.verify_signature(raw, sign(raw), APP_SECRET)   # the real bytes pass

    reserialised = json.dumps(json.loads(raw)).encode()
    assert reserialised != raw
    with pytest.raises(whatsapp_meta.WhatsAppSignatureError) as exc:
        whatsapp_meta.verify_signature(raw, sign(reserialised), APP_SECRET)
    assert exc.value.code == "WHATSAPP_SIGNATURE_INVALID"


@pytest.mark.parametrize(
    "header, secret, code",
    [
        ("", APP_SECRET, "WHATSAPP_SIGNATURE_MISSING"),
        ("sha1=abc", APP_SECRET, "WHATSAPP_SIGNATURE_MALFORMED"),
        ("sha256=nothex", APP_SECRET, "WHATSAPP_SIGNATURE_MALFORMED"),
        ("sha256=" + "a" * 64, APP_SECRET, "WHATSAPP_SIGNATURE_INVALID"),
        (sign(b"{}"), "", "WHATSAPP_APP_SECRET_NOT_CONFIGURED"),
    ],
)
def test_a_signature_that_cannot_be_proven_is_refused(header: str, secret: str, code: str) -> None:
    with pytest.raises(whatsapp_meta.WhatsAppSignatureError) as exc:
        whatsapp_meta.verify_signature(b"{}", header, secret)
    assert exc.value.code == code
    assert exc.value.status_code in (403, 503)


# --------------------------------------------------------------------------- #
# the GET handshake
# --------------------------------------------------------------------------- #

async def test_the_challenge_is_echoed_as_plain_text(client) -> None:
    resp = await client.get(
        "/api/whatsapp/calls/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "1158201444",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.text == "1158201444"                                  # byte for byte
    assert resp.headers["content-type"].startswith("text/plain")       # not JSON-quoted


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1"}, 403),
        ({"hub.mode": "unsubscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "1"}, 403),
        ({"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN}, 403),
    ],
)
async def test_a_handshake_that_does_not_match_is_refused(client, params, expected) -> None:
    resp = await client.get("/api/whatsapp/calls/webhook", params=params)
    assert resp.status_code == expected
    assert resp.json()["detail"]["code"].startswith("WHATSAPP_VERIFY")


async def test_an_unconfigured_verify_token_refuses_instead_of_echoing(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "whatsapp_verify_token", "")
    resp = await client.get(
        "/api/whatsapp/calls/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"},
    )
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "WHATSAPP_VERIFY_TOKEN_NOT_CONFIGURED"


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #

def test_the_parser_reads_calls_and_carries_the_business_number_id() -> None:
    events = whatsapp_meta.parse_webhook(inbound_connect())
    assert len(events) == 1
    event = events[0]
    assert event.call_id == CALL_ID
    assert event.event == "connect"
    assert event.is_inbound is True
    assert event.phone_number_id == BUSINESS_NUMBER_ID
    assert event.has_sdp is True
    assert event.sdp_type == "offer"
    assert event.timestamp == 1749197480


def test_the_parser_reads_a_terminate_with_its_duration() -> None:
    events = whatsapp_meta.parse_webhook(terminate_event())
    assert events[0].event == "terminate"
    assert events[0].duration_seconds == 100
    assert events[0].status == "COMPLETED"


@pytest.mark.parametrize(
    "payload",
    [
        {"object": "whatsapp_business_account", "entry": []},
        {"entry": [{"changes": [{"value": {"messages": [{"id": "wamid.1"}]}}]}]},
        {"entry": [{"changes": [{"value": {"calls": "not-a-list"}}]}]},
        {"entry": [{"changes": [{"value": {"calls": [{"event": "connect"}]}}]}]},
        {"entry": "garbage"},
        {},
    ],
)
def test_a_payload_that_is_not_about_calls_yields_nothing(payload) -> None:
    assert whatsapp_meta.parse_webhook(payload) == []


def test_the_payload_summary_never_carries_the_sdp() -> None:
    summary = whatsapp_meta.parse_webhook(inbound_connect())[0].summary()
    assert summary["has_sdp"] is True
    assert "sdp" not in summary or summary.get("sdp") == ""


# --------------------------------------------------------------------------- #
# the webhook, end to end
# --------------------------------------------------------------------------- #

async def test_an_inbound_call_is_rejected_because_there_is_no_media_bridge(
    client, db, tenant_a, fake_calling
) -> None:
    """The honest failure: reject, do not pre-accept into silence."""
    await bind_number(db, tenant_a)

    resp = await post_webhook(client, inbound_connect())

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["handled"] == 1
    assert body["events"][0]["action"] == "reject"
    assert body["events"][0]["action_status"] == "media_bridge_not_implemented"
    assert [name for name, _ in fake_calling.calls] == ["reject"]
    assert fake_calling.calls[0][1]["call_id"] == CALL_ID

    row = await db.scalar(select(WhatsAppCallEvent).where(WhatsAppCallEvent.call_id == CALL_ID))
    assert row is not None
    assert row.tenant_id == tenant_a.id
    assert row.action == "reject"
    assert row.direction == "USER_INITIATED"
    assert row.event_timestamp == 1749197480


async def test_a_duplicate_webhook_does_not_act_twice(client, db, tenant_a, fake_calling) -> None:
    """Meta retries; the ledger decides. The second delivery answers 200 and does nothing."""
    await bind_number(db, tenant_a)
    payload = inbound_connect()

    first = await post_webhook(client, payload)
    second = await post_webhook(client, payload)

    assert first.status_code == second.status_code == 200
    assert first.json()["events"][0]["duplicate"] is False
    assert second.json()["events"][0]["duplicate"] is True
    assert [name for name, _ in fake_calling.calls] == ["reject"]      # exactly once
    assert await count(db, WhatsAppCallEvent) == 1


async def test_an_unsigned_webhook_writes_nothing(client, db, tenant_a, fake_calling) -> None:
    await bind_number(db, tenant_a)
    body = json.dumps(inbound_connect()).encode()
    resp = await client.post(
        "/api/whatsapp/calls/webhook", content=body, headers={"content-type": "application/json"}
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "WHATSAPP_SIGNATURE_MISSING"
    assert await count(db, WhatsAppCallEvent) == 0
    assert fake_calling.calls == []


async def test_a_body_swapped_after_signing_is_refused(client, db, tenant_a, fake_calling) -> None:
    await bind_number(db, tenant_a)
    signed = json.dumps(inbound_connect()).encode()
    tampered = json.dumps(inbound_connect(call_id="wacid.attacker")).encode()
    resp = await client.post(
        "/api/whatsapp/calls/webhook",
        content=tampered,
        headers={"content-type": "application/json", "x-hub-signature-256": sign(signed)},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "WHATSAPP_SIGNATURE_INVALID"
    assert await count(db, WhatsAppCallEvent) == 0
    assert fake_calling.calls == []


async def test_a_call_for_an_unbound_number_is_acknowledged_and_ignored(
    client, db, tenant_a, fake_calling
) -> None:
    """200, because a non-2xx makes Meta retry a webhook we will never accept."""
    resp = await post_webhook(client, inbound_connect())
    assert resp.status_code == 200
    assert resp.json()["events"][0]["action_status"] == "unknown_business_number"
    assert await count(db, WhatsAppCallEvent) == 0
    assert fake_calling.calls == []


async def test_a_terminate_is_recorded_with_its_duration_and_no_action(
    client, db, tenant_a, fake_calling
) -> None:
    await bind_number(db, tenant_a)
    resp = await post_webhook(client, terminate_event())
    assert resp.status_code == 200
    assert resp.json()["events"][0]["action"] == "none"
    assert resp.json()["events"][0]["action_status"] == "call_terminated"
    row = await db.scalar(select(WhatsAppCallEvent).where(WhatsAppCallEvent.event == "terminate"))
    assert row is not None
    assert row.duration_seconds == 100
    assert row.status == "COMPLETED"
    assert fake_calling.calls == []           # Meta needs no terminate back


async def test_a_disabled_binding_does_not_answer_calls(client, db, tenant_a, fake_calling) -> None:
    await bind_number(db, tenant_a, enabled=False)
    resp = await post_webhook(client, inbound_connect())
    assert resp.status_code == 200
    assert resp.json()["events"][0]["action_status"] == "unknown_business_number"
    assert await count(db, WhatsAppCallEvent) == 0


async def test_a_messages_webhook_on_the_same_url_is_acknowledged(client, db, tenant_a) -> None:
    """The URL is shared with the messaging product; 400 there disables the app."""
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1",
                "changes": [
                    {"field": "messages", "value": {"messages": [{"id": "wamid.X", "from": "1"}]}}
                ],
            }
        ],
    }
    resp = await post_webhook(client, payload)
    assert resp.status_code == 200
    assert resp.json() == {"handled": 0, "ignored": "no_call_events"}


async def test_call_control_without_credentials_records_none_not_a_fake_success(
    client, db, tenant_a, monkeypatch
) -> None:
    """Unconfigured Graph credentials: no action, and the row says why."""
    await bind_number(db, tenant_a)
    monkeypatch.setattr(settings, "whatsapp_access_token", "")
    called: list[str] = []

    async def _boom(**_: Any) -> dict[str, Any]:   # pragma: no cover - must not run
        called.append("boom")
        return {}

    class NeverCalled(FakeCalling):
        async def reject(self, *, call_id: str) -> dict[str, Any]:
            called.append(call_id)
            return await _boom()

    monkeypatch.setattr("app.api.whatsapp_call_routes.build_calling_client", lambda: NeverCalled())

    resp = await post_webhook(client, inbound_connect())
    assert resp.status_code == 200
    assert resp.json()["events"][0]["action"] == "none"
    assert resp.json()["events"][0]["action_status"] == "provider_not_configured"
    assert called == []


async def test_an_ordering_surprise_is_stored_not_reordered(client, db, tenant_a, fake_calling) -> None:
    """Meta documents no ordering guarantee; terminate can arrive before connect.

    The ledger stores what arrived. Nothing here invents an order, and nothing
    refuses the second event because the first one "should" have come earlier.
    """
    await bind_number(db, tenant_a)
    assert (await post_webhook(client, terminate_event(timestamp="1749197000"))).status_code == 200
    assert (await post_webhook(client, inbound_connect(timestamp="1749197480"))).status_code == 200
    assert await count(db, WhatsAppCallEvent) == 2
    assert [name for name, _ in fake_calling.calls] == ["reject"]


# --------------------------------------------------------------------------- #
# bindings: one number, one tenant
# --------------------------------------------------------------------------- #

async def test_a_second_claim_by_another_tenant_is_a_conflict_that_names_nobody(
    client, db, tenant_a, tenant_b, owner_b
) -> None:
    await bind_number(db, tenant_a)
    headers = await _auth(client, owner_b)
    resp = await client.post(
        "/api/whatsapp/calls/bindings",
        json={"phone_number_id": BUSINESS_NUMBER_ID},
        headers=headers,
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["detail"]["code"] == "WHATSAPP_BINDING_UNAVAILABLE"
    assert str(tenant_a.id) not in json.dumps(body)     # whose number it is stays private


async def test_another_tenants_binding_is_not_deletable(client, db, tenant_a, tenant_b, owner_b) -> None:
    row = await bind_number(db, tenant_a)
    headers = await _auth(client, owner_b)
    resp = await client.delete(f"/api/whatsapp/calls/bindings/{row.id}", headers=headers)
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "WHATSAPP_BINDING_NOT_FOUND"
    assert await count(db, WhatsAppCallBinding) == 1


async def test_a_binding_round_trips_and_deletes(client, db, tenant_a, owner_a) -> None:
    headers = await _auth(client, owner_a)
    created = await client.post(
        "/api/whatsapp/calls/bindings",
        json={"phone_number_id": "99887766", "display_number": "+8801700000000", "label": "Dhaka"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    binding_id = created.json()["id"]

    listed = await client.get("/api/whatsapp/calls/bindings", headers=headers)
    assert listed.json()["count"] == 1
    assert listed.json()["items"][0]["display_number"] == "+8801700000000"

    removed = await client.delete(f"/api/whatsapp/calls/bindings/{binding_id}", headers=headers)
    assert removed.status_code == 200
    assert (await client.get("/api/whatsapp/calls/bindings", headers=headers)).json()["count"] == 0


async def test_the_status_endpoint_says_what_this_build_cannot_do(client, tenant_a, owner_a) -> None:
    headers = await _auth(client, owner_a)
    resp = await client.get("/api/whatsapp/calls/status", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["configured"]["webhooks_ready"] is True
    assert body["media_bridge"] is False
    assert body["capabilities"]["media_bridge"] is False
    assert "webrtc" in body["capabilities"]["media_transport"]
    assert "reject" in body["capabilities"]["notes"].lower()


# --------------------------------------------------------------------------- #
# the Graph client's wire shape
# --------------------------------------------------------------------------- #

async def test_the_control_request_is_the_documented_shape() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"calls": [{"id": CALL_ID}]})

    client = whatsapp_meta.WhatsAppCloudCalling(
        access_token="tok",
        phone_number_id=BUSINESS_NUMBER_ID,
        graph_version="v23.0",
        base_url="https://graph.example",
        transport=httpx.MockTransport(handler),
    )
    await client.reject(call_id=CALL_ID)

    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == f"https://graph.example/v23.0/{BUSINESS_NUMBER_ID}/calls"
    assert request.headers["authorization"] == "Bearer tok"
    body = json.loads(request.content)
    assert body == {"messaging_product": "whatsapp", "call_id": CALL_ID, "action": "reject"}


async def test_connect_sends_an_offer_and_pre_accept_sends_an_answer() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={})

    client = whatsapp_meta.WhatsAppCloudCalling(
        access_token="tok",
        phone_number_id=BUSINESS_NUMBER_ID,
        graph_version="v23.0",
        base_url="https://graph.example",
        transport=httpx.MockTransport(handler),
    )
    await client.connect(to="12015550123", sdp_offer=SDP_OFFER, callback_data="crm-42")
    await client.pre_accept(call_id=CALL_ID, sdp_answer="v=0\r\n")

    assert bodies[0]["action"] == "connect"
    assert bodies[0]["session"] == {"sdp_type": "offer", "sdp": SDP_OFFER}
    assert bodies[0]["biz_opaque_callback_data"] == "crm-42"
    assert bodies[1]["session"] == {"sdp_type": "answer", "sdp": "v=0\r\n"}


async def test_a_graph_error_is_a_typed_failure_not_an_empty_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 138006, "message": "no permission"}})

    client = whatsapp_meta.WhatsAppCloudCalling(
        access_token="tok",
        phone_number_id=BUSINESS_NUMBER_ID,
        graph_version="v23.0",
        base_url="https://graph.example",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ProviderUnavailableError) as exc:
        await client.terminate(call_id=CALL_ID)
    assert "138006" in str(exc.value)


def test_the_client_refuses_to_be_constructed_without_credentials() -> None:
    with pytest.raises(Exception) as exc:
        whatsapp_meta.WhatsAppCloudCalling(
            access_token="", phone_number_id="", graph_version="v23.0", base_url=""
        )
    assert "not configured" in str(exc.value).lower()


# --------------------------------------------------------------------------- #
# the policy, on its own
# --------------------------------------------------------------------------- #

def test_the_policy_rejects_an_inbound_call_even_with_a_bridge_flag() -> None:
    """The flag is not a promise: with no implemented bridge there is no answer to send."""
    event = whatsapp_meta.parse_webhook(inbound_connect())[0]
    assert svc.decide_action(event, media_bridge_enabled=False, provider_configured=True) == (
        "reject",
        "media_bridge_not_implemented",
    )
    assert svc.decide_action(event, media_bridge_enabled=True, provider_configured=True) == (
        "reject",
        "media_bridge_not_implemented",
    )


async def _auth(client, user) -> dict[str, str]:
    from tests.conftest import auth_headers as _headers

    return await _headers(client, user)
