"""Customer-hosted LLM over WebSocket (PART 12, P12-11).

Retell-compatible shape: the *customer* runs the model, we run the call. The contract is a small
set of JSON events in both directions, an HMAC signature on every frame, exponential-backoff
reconnects, and a hard 2 s budget for the first token — after which the pipeline fails over to the
configured fallback LLM rather than leaving the caller in silence.

The transport is injected (`send`), and every message is built by a pure function, so the whole
protocol is testable without a socket. That matters more here than anywhere else in the codebase:
this is the one integration the customer implements themselves, so the shape has to be pinned by
tests rather than described in prose.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

#: Events the customer's server sends us.
INBOUND_EVENTS: tuple[str, ...] = ("config", "update_only", "response_required", "reminder_required")

#: Events we send the customer's server.
OUTBOUND_EVENTS: tuple[str, ...] = ("response", "tool_call", "end_call")

#: First token must arrive within this many seconds or we fail over.
FIRST_TOKEN_TIMEOUT_S = 2.0


class CustomLlmProtocolError(ValueError):
    """A frame that does not match the contract."""


class WebhookSignatureError(CustomLlmProtocolError):
    """The HMAC on an inbound frame did not verify."""


def sign_frame(body: bytes, secret: str) -> str:
    """Hex HMAC-SHA256 of the raw frame body."""
    if not secret:
        raise ValueError("a signing secret is required")
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_frame(body: bytes, signature: str, secret: str) -> bool:
    """Constant-time verification. Returns False rather than raising for a bad signature."""
    if not secret or not signature:
        return False
    expected = sign_frame(body, secret)
    return hmac.compare_digest(expected, signature.strip().lower())


@dataclass(frozen=True)
class ReconnectPolicy:
    """Exponential backoff with a cap, plus jitter that stays inside the cap."""

    initial_s: float = 0.5
    factor: float = 2.0
    max_s: float = 8.0
    max_attempts: int = 5

    def delay_for(self, attempt: int) -> float:
        if attempt < 1:
            raise ValueError("attempt numbers start at 1")
        delay = self.initial_s * (self.factor ** (attempt - 1))
        return round(min(delay, self.max_s), 3)

    def exhausted(self, attempt: int) -> bool:
        return attempt > self.max_attempts

    def sequence(self) -> list[float]:
        return [self.delay_for(attempt) for attempt in range(1, self.max_attempts + 1)]


@dataclass(frozen=True)
class InboundEvent:
    name: str
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def wants_response(self) -> bool:
        return self.name in {"response_required", "reminder_required"}

    @property
    def is_control_only(self) -> bool:
        return self.name in {"config", "update_only"}


def parse_inbound(raw: str | bytes | dict[str, Any], *, secret: str = "", signature: str = "") -> InboundEvent:
    """Parse and (when a secret is configured) authenticate one inbound frame.

    `update_only` carries a config delta with no turn to answer; `response_required` and
    `reminder_required` both demand an assistant turn — the reminder is Retell's way of saying
    "the caller is still waiting", so dropping it leaves dead air.
    """
    body = raw.encode("utf-8") if isinstance(raw, str) else (
        json.dumps(raw, separators=(",", ":")).encode("utf-8") if isinstance(raw, dict) else raw
    )
    if secret and not verify_frame(body, signature, secret):
        raise WebhookSignatureError("inbound frame signature did not verify")

    data = json.loads(body)
    name = str(data.get("event") or data.get("type") or "").strip().lower()
    if name not in INBOUND_EVENTS:
        raise CustomLlmProtocolError(
            f"unknown inbound event {name!r}; expected one of {list(INBOUND_EVENTS)}"
        )
    return InboundEvent(name=name, payload={k: v for k, v in data.items() if k not in {"event", "type"}})


class FirstTokenWatchdog:
    """Tracks the 2 s first-token budget with an injectable clock."""

    def __init__(self, timeout_s: float = FIRST_TOKEN_TIMEOUT_S, *, clock: Callable[[], float] | None = None) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.timeout_s = timeout_s
        self._clock = clock or (lambda: 0.0)
        self._started: float | None = None

    def start(self, at: float | None = None) -> None:
        self._started = self._clock() if at is None else float(at)

    def expired(self, at: float | None = None) -> bool:
        if self._started is None:
            return False
        now = self._clock() if at is None else float(at)
        return (now - self._started) >= self.timeout_s

    def on_token(self, at: float | None = None) -> str:
        """`ok` if the token arrived in budget, `failover` if it did not."""
        if self._started is None:
            self.start(at)
            return "ok"
        return "failover" if self.expired(at) else "ok"


@dataclass(frozen=True)
class CustomLlmConfig:
    """The `config` frame we send when the socket opens."""

    url: str
    model: str = "customer-model"
    voice_id: str = ""
    transcript_id: str = ""
    tools: tuple[dict[str, Any], ...] = ()
    variables: dict[str, Any] = field(default_factory=dict)
    response_timeout_ms: int = 2000

    def to_frame(self) -> dict[str, Any]:
        return {
            "event": "config",
            "config": {
                "model": self.model,
                "voice_id": self.voice_id,
                "transcript_id": self.transcript_id,
                "tools": list(self.tools),
                "variables": dict(self.variables),
                "response_timeout_ms": int(self.response_timeout_ms),
            },
        }


def response_frame(
    *,
    response_id: str,
    content: str,
    content_complete: bool = True,
    end_call: bool = False,
) -> dict[str, Any]:
    return {
        "event": "response",
        "response_id": response_id,
        "content": content,
        "content_complete": content_complete,
        "end_call": end_call,
    }


def tool_call_frame(
    *,
    call_id: str,
    name: str,
    arguments: dict[str, Any],
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    if not name:
        raise CustomLlmProtocolError("a tool call needs a name")
    return {
        "event": "tool_call",
        "call": {
            "id": call_id,
            "name": name,
            "arguments": arguments,
            "timeout_seconds": timeout_seconds,
        },
    }


def end_call_frame(*, reason: str = "agent_ended") -> dict[str, Any]:
    return {"event": "end_call", "reason": reason}


async def send_frame(send: Callable[[str], Any], frame: dict[str, Any]) -> str:
    """Send one frame; returns the exact bytes (as text) that went out, for the audit log."""
    text = json.dumps(frame, separators=(",", ":"))
    await send(text)
    return text


# --------------------------------------------------------------------------- #
# Client half of the same protocol.
#
# The functions above are the *customer server's* view (`response_month`… the
# frames it sends us). A VoxDesk call is the other end: it opens the socket,
# sends `config` once and then one `response_required` per turn, and consumes
# `response` / `tool_call` / `end_call`. Those builders and the parser live
# here rather than in a second module so there is exactly one file to read when
# the contract changes.
# --------------------------------------------------------------------------- #

#: Events *we* send. The inverse of INBOUND_EVENTS, and the check below keeps
#: the two halves honest: an event may not be both.
CLIENT_EVENTS: tuple[str, ...] = ("config", "update_only", "response_required", "reminder_required")

#: Events the customer's server sends back to us.
SERVER_EVENTS: tuple[str, ...] = ("response", "tool_call", "end_call")

assert not set(CLIENT_EVENTS) & set(SERVER_EVENTS), "an event cannot be both directions"


@dataclass(frozen=True)
class TranscriptTurn:
    """One turn as Retell's protocol describes it: role + content."""

    role: str
    content: str

    def to_frame(self) -> dict[str, Any]:
        return {"role": self.role, "content": self.content}


def response_required_frame(
    *, response_id: str, transcript: list[TranscriptTurn]
) -> dict[str, Any]:
    """Ask the customer's model for one assistant turn."""
    return {
        "event": "response_required",
        "response_id": response_id,
        "transcript": [turn.to_frame() for turn in transcript],
    }


def update_only_frame(*, transcript: list[TranscriptTurn]) -> dict[str, Any]:
    """Tell the customer's server what was said without asking for a reply."""
    return {"event": "update_only", "transcript": [turn.to_frame() for turn in transcript]}


def reminder_required_frame(*, response_id: str) -> dict[str, Any]:
    """The caller is still waiting; ask for the assistant turn again."""
    return {"event": "reminder_required", "response_id": response_id}


def tool_call_result_frame(
    *, call_id: str, content: str, error: str = ""
) -> dict[str, Any]:
    """The result of a `tool_call` the customer's model asked us to run."""
    frame: dict[str, Any] = {"event": "tool_call_result", "call_id": call_id, "content": content}
    if error:
        frame["error"] = error[:300]
    return frame


@dataclass(frozen=True)
class ServerFrame:
    """One parsed frame from the customer's server."""

    name: str
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def content(self) -> str:
        return str(self.payload.get("content") or "")

    @property
    def response_id(self) -> str:
        return str(self.payload.get("response_id") or "")

    @property
    def complete(self) -> bool:
        return bool(self.payload.get("content_complete", True))

    @property
    def ends_call(self) -> bool:
        return bool(self.payload.get("end_call")) or self.name == "end_call"

    @property
    def tool_call(self) -> dict[str, Any]:
        call = self.payload.get("call")
        return dict(call) if isinstance(call, dict) else {}


def parse_server_frame(raw: str | bytes, *, secret: str = "", signature: str = "") -> ServerFrame:
    """Parse and (when a secret is configured) authenticate one server frame."""
    body = raw.encode("utf-8") if isinstance(raw, str) else raw
    if secret and not verify_frame(body, signature, secret):
        raise WebhookSignatureError("server frame signature did not verify")

    try:
        data = json.loads(body)
    except ValueError as exc:
        raise CustomLlmProtocolError("a server frame is not valid JSON") from exc
    if not isinstance(data, dict):
        raise CustomLlmProtocolError("a server frame must be a JSON object")

    name = str(data.get("event") or data.get("type") or "").strip().lower()
    if name not in SERVER_EVENTS:
        raise CustomLlmProtocolError(
            f"unknown server event {name!r}; expected one of {list(SERVER_EVENTS)}"
        )
    return ServerFrame(
        name=name, payload={k: v for k, v in data.items() if k not in {"event", "type"}}
    )


def validate_custom_llm_ws_url(url: str, *, allow_private_hosts: bool) -> str:
    """Validate a ``ws://`` / ``wss://`` endpoint before a socket is opened.

    ``app.core.ssrf`` speaks http/https, so the URL is re-labelled to its HTTP
    equivalent and handed to the same guard the CRM/calendar adapters use: no
    userinfo, no metadata address, no private or loopback literal unless the
    caller explicitly allows a private host (development and tests against a
    local customer stub). Production requires ``wss`` because the frame
    signatures and the transcript travel over it.
    """

    raw = (url or "").strip()
    if not raw:
        raise CustomLlmProtocolError("CUSTOM_LLM_WS_URL is not configured")
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise CustomLlmProtocolError("CUSTOM_LLM_WS_URL is malformed") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"ws", "wss"}:
        raise CustomLlmProtocolError("CUSTOM_LLM_WS_URL must use ws:// or wss://")
    if not allow_private_hosts and scheme != "wss":
        raise CustomLlmProtocolError(
            "CUSTOM_LLM_WS_URL must use wss:// — the transcript and frame "
            "signatures are sent over it"
        )

    from app.core.ssrf import OutboundUrlError, validate_outbound_url

    probe = urlunsplit(
        ("https" if scheme == "wss" else "http", parts.netloc, parts.path, parts.query, "")
    )
    if allow_private_hosts:
        # The static guard rejects loopback/private literals by design. For a
        # customer stub on the same host that is exactly what we want to allow,
        # and *only* there: the scheme, the userinfo rule and the malformed-host
        # rule are still enforced below.
        if parts.username or parts.password:
            raise CustomLlmProtocolError("CUSTOM_LLM_WS_URL must not embed credentials")
        if not parts.hostname:
            raise CustomLlmProtocolError("CUSTOM_LLM_WS_URL has no host")
        return raw
    try:
        validate_outbound_url(probe, require_https=True)
    except OutboundUrlError as exc:
        raise CustomLlmProtocolError(
            "CUSTOM_LLM_WS_URL is not an allowed outbound destination"
        ) from exc
    return raw


def transcript_from_messages(messages: list[dict[str, Any]]) -> list[TranscriptTurn]:
    """OpenAI-shaped context messages -> protocol turns.

    Tool chatter is folded into the transcript as text so the customer's model
    sees what happened; a message with no textual content is dropped rather
    than sent as an empty turn.
    """
    turns: list[TranscriptTurn] = []
    for message in messages or []:
        role = str(message.get("role") or "").strip()
        if role not in {"user", "assistant", "system"}:
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        text = str(content or "").strip()
        if not text:
            continue
        turns.append(TranscriptTurn(role=role, content=text))
    return turns


#: The one key a server frame may carry that is not part of the event payload.
SIGNATURE_KEY = "signature"


def _canonical(payload: dict[str, Any]) -> bytes:
    """Deterministic JSON for signing: same bytes on both ends, always."""
    return json.dumps(
        {k: v for k, v in payload.items() if k != SIGNATURE_KEY},
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    ).encode("utf-8")


def sign_payload(payload: dict[str, Any], secret: str) -> str:
    """HMAC-SHA256 (hex) over the canonical frame, excluding the signature.

    A WebSocket upgrade has no header a caller can sign the way an HTTP webhook
    has ``X-Signature``, so the signature travels in the frame. The customer's
    server signs the canonical JSON it is about to send and puts the hex digest
    in ``signature``; :func:`parse_signed_server_frame` recomputes it.
    """
    return sign_frame(_canonical(payload), secret)


def parse_signed_server_frame(raw: str | bytes, *, secret: str = "") -> ServerFrame:
    """Parse a server frame, requiring a valid ``signature`` when one is set.

    Fail closed: with a secret configured, a frame that is unsigned or badly
    signed raises :class:`WebhookSignatureError` — it is never spoken to a
    caller. With no secret configured, the frame is accepted as-is (development
    against a local stub), which is why the secret is a deployment requirement
    in production.
    """
    body = raw.encode("utf-8") if isinstance(raw, str) else raw
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise CustomLlmProtocolError("a server frame is not valid JSON") from exc
    if not isinstance(data, dict):
        raise CustomLlmProtocolError("a server frame must be a JSON object")
    if secret:
        signature = str(data.get(SIGNATURE_KEY) or "")
        if not verify_frame(_canonical(data), signature, secret):
            raise WebhookSignatureError("server frame signature did not verify")
    return parse_server_frame(body)
