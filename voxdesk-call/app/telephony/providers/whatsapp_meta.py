"""WhatsApp Cloud **Calling** API: signature, payload parsing, and call control.

Messaging and calling are two different products on one Meta app, and this module
covers only calling. It is deliberately the whole provider, not half of one:

* ``verify_signature`` — ``X-Hub-Signature-256`` is HMAC-SHA256 over the **raw
  request body** with the app secret. Not the parsed JSON: re-serialising a body
  changes bytes (key order, spacing, unicode escaping) and the signature is over
  bytes, so a verifier that hashes ``json.dumps(payload)`` will pass its own tests
  and reject every real webhook.
* ``verify_challenge`` — the ``GET`` handshake Meta performs once, when the URL is
  saved in the dashboard.
* ``parse_webhook`` — ``entry[].changes[].value.calls[]``; every other field
  (``messages``, ``statuses``, …) shares the same URL and is ignored here.
* ``WhatsAppCloudCalling`` — the four control actions Meta documents:
  ``connect`` (business-initiated), ``pre_accept``/``accept``/``reject``
  (user-initiated) and ``terminate`` (both).

**What this module does not do, stated up front:** it does not carry audio.
Cloud calling moves media over WebRTC and the business side must answer the
caller's SDP offer with its own SDP answer — that requires a media stack
(aiortc or equivalent) wired into the pipecat pipeline, and nothing in this
repository does that yet. ``MEDIA_BRIDGE_IMPLEMENTED`` is therefore ``False``,
``capabilities()`` says so, and the webhook **rejects** an inbound call instead of
pre-accepting it into silence. An adapter that accepted a call it could not carry
would be worse than one that declines: the caller hears nothing and both sides
believe the call connected.

Documented by Meta (verified 2026-12-29): ``POST /<PHONE_NUMBER_ID>/calls`` with
``messaging_product``, ``call_id``, ``action`` (``connect`` | ``pre_accept`` |
``accept`` | ``reject`` | ``terminate``), optional ``session.sdp_type``/``sdp``,
optional ``biz_opaque_callback_data``. Webhooks: ``connect`` (contains the SDP
offer for user-initiated calls, the SDP answer for business-initiated ones) and
``terminate`` (``status`` ``COMPLETED``/``FAILED``, ``start_time``, ``end_time``,
``duration``, ``errors[]``). Meta documents **no ordering guarantee and no
exactly-once delivery**, so duplicates are expected and the caller must
de-duplicate.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

import httpx

from app.core import webhook_signature
from app.telephony.provider_errors import (
    ProviderConfigurationError,
    ProviderUnavailableError,
)

#: Cloud calling media is WebRTC; see the module docstring. Kept as a constant so
#: the API can report it instead of a reader having to infer it from silence.
MEDIA_BRIDGE_IMPLEMENTED = False

#: Event names Meta sends inside ``calls[]``. ``status`` is not an ``event``
#: value: business-initiated calls report ``RINGING``/``ACCEPTED``/``REJECTED`` in
#: a ``status`` array on the same object, which is why the parser reads both.
CALL_EVENTS = ("connect", "terminate")
CALL_ACTIONS = ("connect", "pre_accept", "accept", "reject", "terminate")
CALL_DIRECTIONS = ("USER_INITIATED", "BUSINESS_INITIATED")

_SIGNATURE_PREFIX = "sha256="
_HEX = set("0123456789abcdef")


class WhatsAppSignatureError(Exception):
    """The webhook could not be attributed to Meta. Never converted to a pass."""

    def __init__(self, code: str, message: str, status_code: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class WhatsAppCallEvent:
    """One ``calls[]`` object, flattened into the fields the product uses."""

    call_id: str
    event: str
    #: Meta's business phone number id from ``value.metadata``, when present.
    #: This is what identifies the business; ``from``/``to`` are E.164 numbers
    #: and are only a fallback lookup.
    phone_number_id: str = ""
    direction: str = ""
    from_number: str = ""
    to_number: str = ""
    timestamp: int | None = None
    sdp_type: str = ""
    sdp: str = ""
    status: str = ""
    duration_seconds: int | None = None
    start_time: int | None = None
    end_time: int | None = None
    biz_opaque_callback_data: str = ""
    errors: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def is_inbound(self) -> bool:
        return self.direction.upper() == "USER_INITIATED"

    @property
    def has_sdp(self) -> bool:
        return bool(self.sdp and self.sdp_type)

    def summary(self) -> dict[str, Any]:
        """What goes in the event log. No SDP: it is large and it is bearer-ish."""
        return {
            "call_id": self.call_id,
            "event": self.event,
            "direction": self.direction,
            "from": self.from_number,
            "to": self.to_number,
            "timestamp": self.timestamp,
            "status": self.status,
            "duration_seconds": self.duration_seconds,
            "sdp_type": self.sdp_type,
            "has_sdp": self.has_sdp,
            "phone_number_id": self.phone_number_id,
            "callback_data": self.biz_opaque_callback_data,
            "errors": list(self.errors),
        }


def _secret(secret: str) -> str:
    cleaned = (secret or "").strip()
    if not cleaned:
        raise WhatsAppSignatureError(
            "WHATSAPP_APP_SECRET_NOT_CONFIGURED",
            "The WhatsApp app secret is not configured, so a webhook cannot be verified.",
            503,
        )
    return cleaned


def verify_signature(raw_body: bytes, signature_header: str, app_secret: str) -> None:
    """Raise unless ``signature_header`` is Meta's HMAC of ``raw_body``.

    Delegates to ``app.core.webhook_signature`` — the same primitive Messenger uses —
    and keeps this module's error vocabulary so callers branching on
    ``WHATSAPP_SIGNATURE_INVALID`` do not learn a second name.
    """
    try:
        webhook_signature.verify_hmac_sha256(
            raw_body,
            signature_header,
            app_secret,
            unconfigured_code="WHATSAPP_APP_SECRET_NOT_CONFIGURED",
            missing_code="WHATSAPP_SIGNATURE_MISSING",
            malformed_code="WHATSAPP_SIGNATURE_MALFORMED",
            invalid_code="WHATSAPP_SIGNATURE_INVALID",
        )
    except webhook_signature.WebhookSignatureError as exc:
        raise WhatsAppSignatureError(exc.code, exc.message, exc.status_code) from None


def sign(raw_body: bytes, app_secret: str) -> str:
    """Produce the header Meta would send. Used by the tests and by the docs."""
    digest = hmac.new(secret_encode(app_secret), raw_body or b"", hashlib.sha256).hexdigest()
    return _SIGNATURE_PREFIX + digest


def secret_encode(secret: str) -> bytes:
    return (secret or "").encode("utf-8")


def verify_challenge(
    *, mode: str, token: str, challenge: str, expected_token: str
) -> str:
    """The one-time ``GET`` handshake. Returns the challenge or raises."""
    if not (expected_token or "").strip():
        raise WhatsAppSignatureError(
            "WHATSAPP_VERIFY_TOKEN_NOT_CONFIGURED",
            "The WhatsApp verify token is not configured, so the webhook cannot be subscribed.",
            503,
        )
    if (mode or "").strip() != "subscribe":
        raise WhatsAppSignatureError(
            "WHATSAPP_VERIFY_MODE_INVALID",
            "hub.mode must be 'subscribe'.",
        )
    if not hmac.compare_digest((token or "").strip(), expected_token.strip()):
        raise WhatsAppSignatureError(
            "WHATSAPP_VERIFY_TOKEN_INVALID",
            "hub.verify_token does not match the configured verify token.",
        )
    if not (challenge or "").strip():
        raise WhatsAppSignatureError(
            "WHATSAPP_VERIFY_CHALLENGE_MISSING",
            "hub.challenge is missing; there is nothing to echo.",
        )
    return challenge


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _iter_call_objects(payload: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    """Walk the envelope defensively: a malformed node is skipped, not fatal."""
    if not isinstance(payload, Mapping):
        return
    for entry in payload.get("entry") or ():
        if not isinstance(entry, Mapping):
            continue
        for change in entry.get("changes") or ():
            if not isinstance(change, Mapping):
                continue
            value = change.get("value")
            if not isinstance(value, Mapping):
                continue
            calls = value.get("calls")
            if not isinstance(calls, list):
                continue
            metadata = value.get("metadata")
            number_id = ""
            if isinstance(metadata, Mapping):
                number_id = str(metadata.get("phone_number_id") or "").strip()
            for call in calls:
                if isinstance(call, Mapping):
                    yield {**call, "__phone_number_id": number_id}


def parse_webhook(payload: Mapping[str, Any]) -> list[WhatsAppCallEvent]:
    """Every ``calls[]`` object in a webhook, or an empty list for any other field.

    A payload we cannot read is not an error: the same URL receives ``messages``
    and ``statuses`` webhooks, and answering 400 to those would make Meta disable
    the subscription.
    """
    events: list[WhatsAppCallEvent] = []
    for call in _iter_call_objects(payload):
        call_id = str(call.get("id") or "").strip()
        if not call_id:
            continue
        event = str(call.get("event") or "").strip().lower()
        status_field = call.get("status")
        if not event:
            # Business-initiated status updates carry `status` and no `event`.
            event = "status"
        session = call.get("session") if isinstance(call.get("session"), Mapping) else {}
        errors = call.get("errors")
        events.append(
            WhatsAppCallEvent(
                call_id=call_id,
                event=event,
                phone_number_id=str(call.get("__phone_number_id") or "").strip(),
                direction=str(call.get("direction") or "").strip().upper(),
                from_number=str(call.get("from") or "").strip(),
                to_number=str(call.get("to") or "").strip(),
                timestamp=_as_int(call.get("timestamp")),
                sdp_type=str(session.get("sdp_type") or "").strip(),
                sdp=str(session.get("sdp") or ""),
                status=_flatten_status(status_field),
                duration_seconds=_as_int(call.get("duration")),
                start_time=_as_int(call.get("start_time")),
                end_time=_as_int(call.get("end_time")),
                biz_opaque_callback_data=str(call.get("biz_opaque_callback_data") or ""),
                errors=tuple(e for e in (errors or ()) if isinstance(e, Mapping)),
            )
        )
    return events


def _flatten_status(value: Any) -> str:
    if isinstance(value, str):
        return value.upper()
    if isinstance(value, (list, tuple)):
        return ",".join(str(v).upper() for v in value if v)
    return ""


class WhatsAppCloudCalling:
    """Minimal client for ``POST /<PHONE_NUMBER_ID>/calls``.

    An injected ``transport`` (``httpx.MockTransport`` in the tests) is the only
    way to run this without the network, which is why the constructor takes one
    rather than reaching for a global.
    """

    def __init__(
        self,
        *,
        access_token: str,
        phone_number_id: str,
        graph_version: str,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        missing = [
            name
            for name, value in (
                ("access token", access_token),
                ("phone number id", phone_number_id),
                ("graph version", graph_version),
            )
            if not (value or "").strip()
        ]
        if missing:
            raise ProviderConfigurationError(
                "WhatsApp calling is not configured: missing " + ", ".join(missing) + "."
            )
        self._access_token = access_token.strip()
        self._phone_number_id = phone_number_id.strip()
        self._graph_version = graph_version.strip()
        self._base_url = (base_url or "https://graph.facebook.com").rstrip("/")
        self._transport = transport
        self._timeout = timeout

    @property
    def url(self) -> str:
        return (
            f"{self._base_url}/{self._graph_version}/"
            f"{self._phone_number_id}/calls"
        )

    async def post_action(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        body = {"messaging_product": "whatsapp", **payload}
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=self._timeout
            ) as client:
                response = await client.post(self.url, json=body, headers=headers)
        except httpx.HTTPError as exc:  # pragma: no cover - transport failure
            raise ProviderUnavailableError(
                f"WhatsApp calling API is unreachable: {exc.__class__.__name__}."
            ) from exc
        if response.status_code >= 400:
            detail = _graph_error(response)
            raise ProviderUnavailableError(
                f"WhatsApp calling API rejected the action with {response.status_code}: {detail}"
            )
        try:
            parsed = response.json()
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    # -- the five actions, named as Meta names them -------------------------

    async def connect(
        self, *, to: str, sdp_offer: str, callback_data: str = ""
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "to": to,
            "action": "connect",
            "session": {"sdp_type": "offer", "sdp": sdp_offer},
        }
        if callback_data:
            payload["biz_opaque_callback_data"] = callback_data[:512]
        return await self.post_action(payload)

    async def pre_accept(self, *, call_id: str, sdp_answer: str) -> dict[str, Any]:
        return await self.post_action(
            {
                "call_id": call_id,
                "action": "pre_accept",
                "session": {"sdp_type": "answer", "sdp": sdp_answer},
            }
        )

    async def accept(self, *, call_id: str, sdp_answer: str) -> dict[str, Any]:
        return await self.post_action(
            {
                "call_id": call_id,
                "action": "accept",
                "session": {"sdp_type": "answer", "sdp": sdp_answer},
            }
        )

    async def reject(self, *, call_id: str) -> dict[str, Any]:
        return await self.post_action({"call_id": call_id, "action": "reject"})

    async def terminate(self, *, call_id: str) -> dict[str, Any]:
        return await self.post_action({"call_id": call_id, "action": "terminate"})


def _graph_error(response: httpx.Response) -> str:
    """Meta's error shape, without echoing the token or the SDP."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or "no response body"
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        code = error.get("code")
        return f"{code}: {message}"[:300] if message else f"code {code}"
    return "unreadable error body"


def capabilities() -> dict[str, Any]:
    """What this provider can actually do, for the status API and the matrix."""
    return {
        "provider": "whatsapp_meta",
        "control_plane": True,
        "inbound_webhooks": True,
        "signature_verification": "x-hub-signature-256",
        "media_bridge": MEDIA_BRIDGE_IMPLEMENTED,
        "media_transport": "webrtc",
        "call_actions": list(CALL_ACTIONS),
        "call_events": list(CALL_EVENTS),
        "notes": (
            "Call control (accept/reject/terminate) is implemented. Audio is not: "
            "Cloud calling media is WebRTC and needs an SDP answer from a media "
            "stack this build does not include, so inbound calls are rejected."
        ),
    }
