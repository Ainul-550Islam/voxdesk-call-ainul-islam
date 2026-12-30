"""
Human transfer orchestration.

This is the module that makes `escalate_to_human` mean something. Before it,
the tool set `call.escalated = True`, returned `{"action": "transfer"}` and
told the caller "let me put you through" -- and nothing else happened. The
comment in `functions.py` claimed the pipeline watched for `action ==
"transfer"`; it did not. `transfer.execute_transfer` had no callers at all.

The rule this module exists to enforce:

    A transfer is only "transferred" once the provider has accepted the
    redirect. The AI asking for a transfer is a *request*, not an outcome.

So the flow is deliberately two-phase:

    REQUESTED  -- intent recorded, destination validated, nothing dialled yet
    DIALING    -- provider accepted the redirect; the human's phone is ringing
    CONNECTED  -- the human answered (proved by a provider callback)
    FAILED     -- validation, provider, or the human not picking up

`CallStatus.TRANSFERRED` is only set at DIALING, i.e. after the provider has
actually taken the instruction. It is never set from REQUESTED.

Idempotency is enforced by `Call.transfer_state`. Any second request while a
transfer is in flight returns the existing state instead of placing another
call to the human. That matters: LLMs retry tool calls, and a duplicate here
means a real second phone ringing on somebody's desk.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import structlog
from sqlalchemy import select

from app.audit.redaction import configured_secret_values, redact_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    TRANSFER_IN_FLIGHT,
    Call,
    CallStatus,
    Speaker,
    Tenant,
    TransferState,
    Turn,
)
from app.telephony import call_state, phone
from app.telephony.provider import TelephonyProvider, get_provider
from app.telephony.transfer import transfer_twiml, transfer_whisper_url

log = structlog.get_logger()


class TransferOutcome(str, enum.Enum):
    """
    The internal result vocabulary the agent layer reasons about.

    These are internal codes. What the caller *hears* is a separate, friendly
    sentence -- raw provider errors never reach a phone line.
    """

    TRANSFER_STARTED = "TRANSFER_STARTED"
    TRANSFER_COMPLETED = "TRANSFER_COMPLETED"
    TRANSFER_FAILED = "TRANSFER_FAILED"
    ALREADY_TRANSFERRED = "ALREADY_TRANSFERRED"


#: Prefix marking a failure we *inferred* rather than one the provider told us
#: about. If the parent call ends while the human's phone is still ringing we
#: assume the transfer failed -- but the authoritative <Dial> callback can
#: arrive afterwards and say otherwise, and the provider always wins over our
#: guess. Provider-reported failures ("busy", "no-answer") carry no prefix and
#: are never overridden.
INFERRED_PREFIX = "inferred: "


#: Why a transfer could not be attempted. Kept separate from the outcome so
#: logs and tests can distinguish "no number configured" from "Twilio 500".
class TransferError(str, enum.Enum):
    NO_DESTINATION = "no_destination"
    INVALID_DESTINATION = "invalid_destination"
    COUNTRY_NOT_ALLOWED = "country_not_allowed"
    CALL_ALREADY_ENDED = "call_already_ended"
    CALL_NOT_TRANSFERABLE = "call_not_transferable"
    PROVIDER_ERROR = "provider_error"
    TENANT_MISMATCH = "tenant_mismatch"
    #: L3: recording is on for this call and nobody can show the caller was told
    #: before a human was bridged into the line.
    CONSENT_REQUIRED = "consent_required"


@dataclass(frozen=True)
class TransferResult:
    outcome: TransferOutcome
    #: Sentence safe to speak to the caller. Never contains provider detail.
    message: str
    state: TransferState
    error: TransferError | None = None
    destination: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome in (
            TransferOutcome.TRANSFER_STARTED,
            TransferOutcome.TRANSFER_COMPLETED,
            TransferOutcome.ALREADY_TRANSFERRED,
        )

    def as_tool_result(self) -> dict:
        """
        Shape handed back to the LLM.

        Only the friendly message and the internal outcome code cross this
        boundary -- no provider error strings, no phone numbers.
        """
        return {
            "ok": self.ok,
            "outcome": self.outcome.value,
            "message": self.message,
        }


# What the caller hears. Deliberately generic.
_CALLER_MESSAGE = {
    TransferOutcome.TRANSFER_STARTED: "Sure, connecting you to someone now. One moment.",
    TransferOutcome.ALREADY_TRANSFERRED: "I'm already connecting you. One moment.",
    TransferOutcome.TRANSFER_FAILED: "I'm sorry, I can't reach anyone right now. "
    "I can take a message and have someone call you back.",
}


# --------------------------------------------------------------- utilities ---


def transfer_available(tenant: Tenant, call: Call) -> bool:
    """
    Whether the escalation tool should be offered to the model at all.

    Hiding the tool when it cannot work stops the AI from promising a transfer
    it is about to fail to deliver -- which is worse than never offering it.
    """
    if not phone.is_valid(tenant.escalation_number):
        return False
    if call_state.is_terminal(call.status):
        return False
    # Kept as an explicit ladder rather than a single boolean expression:
    # each clause is a distinct business rule and gets its own line.
    return call.transfer_state not in TRANSFER_IN_FLIGHT


def resolve_destination(
    tenant: Tenant, destination_override: str | None = None
) -> tuple[str | None, TransferError | None]:
    """Resolve a normalized, validated human destination for this tenant.

    Agent-originated transfers default to the tenant's configured escalation
    number. The administrative API may provide an explicit E.164 destination;
    its route enforces CALL_WRITE and tenant/environment scope before calling
    this service.
    """
    raw = destination_override or tenant.escalation_number
    if not raw or not raw.strip():
        return None, TransferError.NO_DESTINATION
    try:
        return phone.normalize(raw), None
    except phone.InvalidPhoneNumber:
        return None, TransferError.INVALID_DESTINATION


# ===========================================================================
# L3 — may a third party be bridged into this call?
# ===========================================================================
#
# A warm transfer ends with a human, the caller and (until the AI detaches) the
# agent all on one line, and the recording the tenant switched on keeps running
# through it. Under a two-party rule the caller has to know that before somebody
# else joins. Nothing enforced that: `initiate_warm_transfer` dialled and
# `complete_warm_transfer` bridged, whatever the consent table said.
#
# The rule below is deliberately not the recording rule. Recording asks "may we
# capture?" (``consent.evaluate``, category-aware). Bridging asks "was this
# caller warned?" — and that question is answerable even under a one-party rule.
#
# Three outcomes, no fourth:
#
#   recording off            -> allowed ("recording_off"): there is nothing to disclose
#   witness present          -> allowed (the witness state)
#   disclosure sentence said -> allowed, and the witness is written down
#   otherwise                -> refused ("disclosure_not_played")
#
# Refusing is not the same as failing: the caller stays with the AI, the human's
# phone is never dialled, and the reason is on the call row.

#: Shortest disclosure sentence we will look for in the transcript. Shorter text
#: ("recorded") would match almost any conversation and prove nothing.
MIN_DISCLOSURE_CHARS = 20

_NORMALISE = re.compile(r"[^\w\s]+", re.UNICODE)


def _norm_for_match(text: str | None) -> str:
    return " ".join(_NORMALISE.sub(" ", (text or "").lower()).split())


async def _recording_is_on(session: AsyncSession, tenant: Tenant, call: Call) -> bool:
    """Is this call being recorded, by tenant setting or by an existing row?"""
    from app.telephony.recording import CallRecording

    if bool(getattr(tenant, "record_calls", False)):
        return True
    existing = await session.scalar(
        select(CallRecording.id)
        .where(
            CallRecording.call_id == call.id,
            CallRecording.state.in_(("requested", "recording", "processing", "ready")),
        )
        .limit(1)
    )
    return existing is not None


async def _disclosure_sentence(session: AsyncSession, tenant: Tenant, call: Call) -> str:
    """The sentence this tenant configured, policy first, then the tenant default."""
    from app.telephony.recording_policy import effective

    try:
        policy = await effective(session, tenant, environment_id=getattr(call, "environment_id", None))
        text = str(policy.get("disclosure_text") or "")
    except Exception:  # a policy read must never block a transfer decision
        text = ""
    return text or str(getattr(tenant, "recording_disclaimer", "") or "")


async def _disclosure_heard(session: AsyncSession, tenant: Tenant, call: Call) -> bool:
    """Did the agent actually say the disclosure to this caller?"""
    wanted = _norm_for_match(await _disclosure_sentence(session, tenant, call))
    if len(wanted) < MIN_DISCLOSURE_CHARS:
        # No usable sentence configured: we cannot claim anyone was told.
        return False
    rows = (
        await session.execute(
            select(Turn.text).where(
                Turn.call_id == call.id,
                Turn.speaker == Speaker.ASSISTANT,
            )
        )
    ).scalars()
    return any(wanted in _norm_for_match(text) for text in rows)


async def bridge_allowed(
    session: AsyncSession, tenant: Tenant, call: Call
) -> tuple[bool, str]:
    """``(allowed, reason)`` for bridging a human into this call. Never raises."""
    from app.telephony import consent as telephony_consent

    if not await _recording_is_on(session, tenant, call):
        return True, "recording_off"
    witness = await telephony_consent.witness_for_call(session, call.id)
    if witness is not None:
        state = (witness.state or "unknown").strip().lower()
        if state in telephony_consent.BRIDGE_WITNESS_STATES:
            return True, state
        if state == "denied":
            return False, "consent_denied"
    if await _disclosure_heard(session, tenant, call):
        # Write down what we found, so the next decision does not rescan the
        # transcript and an auditor can see when it was established.
        await telephony_consent.record_disclosure(
            session,
            tenant_id=tenant.id,
            call_id=call.id,
            jurisdiction=str(
                (witness.jurisdiction if witness is not None else "") or "one_party"
            ),
            source="transcript_disclosure",
        )
        return True, "disclosure_heard"
    return False, "disclosure_not_played"


async def _warm_destination_country_allowed(
    session: AsyncSession, tenant: Tenant, call: Call, destination: str
) -> TransferError | None:
    """Country policy for a warm-transfer destination. ``None`` means allowed.

    The cold path grew this check in PART 13 and the warm path did not inherit it,
    which is the kind of gap that only shows up when a tenant's regulator asks why
    a Dhaka clinic dialled a US premium number from a warm transfer.
    """
    if not destination.startswith("+"):
        return None
    from app.db.telephony_models import TelephonyPhoneNumber
    from app.telephony.country_policy import decide_for_session

    source_number_id = await session.scalar(
        select(TelephonyPhoneNumber.id)
        .where(
            TelephonyPhoneNumber.tenant_id == tenant.id,
            TelephonyPhoneNumber.e164_number == call.from_number,
        )
        .limit(1)
    )
    decision = await decide_for_session(
        session,
        tenant.id,
        destination,
        stage="transfer",
        number_id=str(source_number_id) if source_number_id is not None else None,
        agent_id=str(call.agent_id) if call.agent_id is not None else None,
    )
    if decision.allowed:
        return None
    log.warning(
        "transfer_failed",
        reason="country_policy_denied",
        country=decision.country,
        matched_scope=decision.matched_scope,
        call_id=str(call.id),
        mode="warm",
    )
    return TransferError.COUNTRY_NOT_ALLOWED


async def add_system_event(session: AsyncSession, call: Call, text: str) -> Turn | None:
    """
    Append a `Speaker.SYSTEM` transcript event, at most once per exact text.

    The de-duplication is what keeps a retried Twilio callback from writing
    "Human transfer connected." into the transcript three times.

    The existence check is an explicit SELECT rather than a walk over
    `call.turns`: the relationship is lazy, and touching it from async code
    raises MissingGreenlet. Flushing first means an event added earlier in this
    same uncommitted transaction is still seen.
    """
    await session.flush()
    existing = (
        await session.execute(
            select(Turn.id)
            .where(
                Turn.call_id == call.id,
                Turn.speaker == Speaker.SYSTEM,
                Turn.text == text,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None

    turn = Turn(call_id=call.id, speaker=Speaker.SYSTEM, text=text)
    session.add(turn)
    await session.flush()
    return turn


SYSTEM_EVENT = {
    "requested": "Human transfer requested.",
    "started": "Human transfer started.",
    "connected": "Human transfer connected.",
    "failed": "Human transfer failed.",
}


# ------------------------------------------------------------------ request ---


async def request_transfer(
    session: AsyncSession,
    tenant: Tenant,
    call: Call,
    *,
    reason: str = "",
    provider: TelephonyProvider | None = None,
    whisper: str | None = None,
    destination_override: str | None = None,
    timeout_seconds: int = 25,
    answer_on_bridge: bool = True,
) -> TransferResult:
    """
    Validate, record intent, and actually perform the transfer.

    A normal provider rejection returns a ``TransferResult`` and persists the
    failure. A transport exception is allowed to propagate after ``REQUESTED``
    is committed because the provider outcome may be ambiguous; callers must
    preserve the idempotency lock and never automatically redial.
    """
    provider = provider or get_provider()
    log_ctx = {
        "call_id": str(call.id),
        "call_sid": call.call_sid,
        "tenant_id": str(call.tenant_id),
        "transfer_attempt": call.transfer_attempts + 1,
    }

    # -- 0. tenant scoping -------------------------------------------------
    # Defence in depth. The caller already loaded both rows, but a mismatch
    # here would mean dialling one tenant's human about another's call.
    if call.tenant_id != tenant.id:
        log.error("invalid_transfer_state", reason="tenant_mismatch", **log_ctx)
        return _fail_result(TransferError.TENANT_MISMATCH, call.transfer_state)

    # -- 1. idempotency ----------------------------------------------------
    if call.transfer_state in TRANSFER_IN_FLIGHT:
        log.info("transfer_duplicate", state=call.transfer_state.value, **log_ctx)
        outcome = (
            TransferOutcome.TRANSFER_COMPLETED
            if call.transfer_state is TransferState.CONNECTED
            else TransferOutcome.ALREADY_TRANSFERRED
        )
        return TransferResult(
            outcome=outcome,
            message=_CALLER_MESSAGE[TransferOutcome.ALREADY_TRANSFERRED],
            state=call.transfer_state,
            destination=call.transfer_destination,
        )

    # -- 2. is the call still transferable? --------------------------------
    if call_state.is_terminal(call.status):
        log.warning(
            "invalid_transfer_state", reason="call_ended", status=call.status.value, **log_ctx
        )
        return _fail_result(TransferError.CALL_ALREADY_ENDED, call.transfer_state)

    if not call_state.can_transition(call.status, CallStatus.TRANSFERRED):
        log.warning(
            "invalid_transfer_state", reason="not_transferable", status=call.status.value, **log_ctx
        )
        return _fail_result(TransferError.CALL_NOT_TRANSFERABLE, call.transfer_state)

    # -- 3. destination ----------------------------------------------------
    destination, dest_error = resolve_destination(tenant, destination_override)
    if dest_error is not None:
        await _record_failure(session, call, dest_error.value, error=dest_error)
        log.warning("transfer_failed", reason=dest_error.value, **log_ctx)
        await session.commit()
        return _fail_result(dest_error, call.transfer_state)

    if destination.startswith("+"):
        from app.db.telephony_models import TelephonyPhoneNumber
        from app.telephony.country_policy import decide_for_session

        source_number_id = await session.scalar(
            select(TelephonyPhoneNumber.id)
            .where(
                TelephonyPhoneNumber.tenant_id == tenant.id,
                TelephonyPhoneNumber.e164_number == call.from_number,
            )
            .limit(1)
        )
        decision = await decide_for_session(
            session,
            tenant.id,
            destination,
            stage="transfer",
            number_id=str(source_number_id) if source_number_id is not None else None,
            agent_id=str(call.agent_id) if call.agent_id is not None else None,
        )
        if not decision.allowed:
            await _record_failure(
                session,
                call,
                "country_policy_denied",
                error=TransferError.COUNTRY_NOT_ALLOWED,
            )
            log.warning(
                "transfer_failed",
                reason="country_policy_denied",
                country=decision.country,
                matched_scope=decision.matched_scope,
                **log_ctx,
            )
            await session.commit()
            return _fail_result(TransferError.COUNTRY_NOT_ALLOWED, call.transfer_state)

    # The Twilio redirect path can honor E.164, a private called-party
    # whisper, and AMD gating. Use the v2 planner for that supported subset;
    # conference hold music and three-way bridging remain unavailable here.
    try:
        plan = plan_transfer_v2(
            tenant,
            call,
            destination=destination,
            style="whisper",
            caller_id_mode="agent",
            hold_music=False,
            require_human=True,
            reason=reason,
            whisper=whisper,
        )
    except TransferDestinationError as exc:
        await _record_failure(
            session,
            call,
            "transfer_v2_plan_rejected",
            error=TransferError.INVALID_DESTINATION,
        )
        log.warning("transfer_failed", reason="transfer_v2_plan_rejected", code=exc.code, **log_ctx)
        await session.commit()
        return _fail_result(TransferError.INVALID_DESTINATION, call.transfer_state)

    # The country policy above must apply to the exact number sent to the
    # carrier. If the planner ever changes normalization behavior, fail closed.
    if plan.destination.kind != "e164" or plan.destination.resolved != destination:
        await _record_failure(
            session,
            call,
            "transfer_v2_plan_destination_mismatch",
            error=TransferError.INVALID_DESTINATION,
        )
        await session.commit()
        return _fail_result(TransferError.INVALID_DESTINATION, call.transfer_state)

    # -- 4. record intent (REQUESTED) --------------------------------------
    now = datetime.now(timezone.utc)
    call.escalated = True
    call.intent = call.intent or "escalation"
    call.transfer_state = TransferState.REQUESTED
    call.transfer_requested_at = call.transfer_requested_at or now
    call.transfer_destination = destination
    call.transfer_reason = _redact_reason_for_storage(reason)
    call.transfer_attempts += 1
    call.transfer_error = None
    transfer_context = dict(call.transfer_context or {})
    transfer_context["transfer_v2"] = {
        "style": plan.style,
        "require_human": plan.require_human,
        "whisper": plan.whisper or "",
    }
    call.transfer_context = transfer_context
    await add_system_event(session, call, SYSTEM_EVENT["requested"])
    # Committed before touching the provider so that if the process dies
    # mid-redirect we still know a transfer was attempted.
    await session.commit()

    log.info(
        "transfer_requested",
        destination=phone.redact(destination),
        reason_present=bool(reason),
        **log_ctx,
    )

    # -- 5. perform the actual transfer ------------------------------------
    twiml = transfer_twiml(
        plan.destination.resolved,
        whisper=plan.whisper or "",
        caller_id=plan.caller_id,
        timeout=timeout_seconds,
        answer_on_bridge=answer_on_bridge,
        record=bool(tenant.record_calls),
        whisper_url=transfer_whisper_url(call.id),
        require_human=plan.require_human,
    )
    result = await provider.redirect_call(call.call_sid, twiml)

    if not result.ok:
        await _record_failure(
            session,
            call,
            f"{result.error_code}: {result.error_message}"[:300],
            error=TransferError.PROVIDER_ERROR,
        )
        if dict((call.transfer_context or {}).get("transfer_v2") or {}):
            await record_transfer_v2_event(session, call, "cancelled", detail="provider_error")
        await session.commit()
        # Provider detail is logged, not spoken and not returned to the LLM.
        log.error(
            "transfer_failed",
            reason="provider_error",
            error_code=result.error_code,
            error_message=result.error_message,
            **log_ctx,
        )
        return _fail_result(TransferError.PROVIDER_ERROR, call.transfer_state)

    # -- 6. provider accepted: now, and only now, it is TRANSFERRED --------
    call.transfer_state = TransferState.DIALING
    call.transfer_started_at = datetime.now(timezone.utc)
    transition_result = call_state.apply_status(call, CallStatus.TRANSFERRED, source="transfer_service")
    await call_state.publish_transition(session, call, transition_result)
    await add_system_event(session, call, SYSTEM_EVENT["started"])
    await record_transfer_v2_event(session, call, "started")
    await session.commit()

    log.info("transfer_started", destination=phone.redact(destination), **log_ctx)
    return TransferResult(
        outcome=TransferOutcome.TRANSFER_STARTED,
        message=_CALLER_MESSAGE[TransferOutcome.TRANSFER_STARTED],
        state=TransferState.DIALING,
        destination=destination,
    )


# ----------------------------------------------------------------- callbacks ---

#: States from which an authoritative "the human answered" callback is accepted.
_CONNECTABLE = (TransferState.REQUESTED, TransferState.DIALING)


async def mark_transfer_connected(session: AsyncSession, call: Call) -> bool:
    """
    The human answered. Driven by a provider callback, never by the AI.

    Returns True if this changed anything, so callers can tell a real event
    from a retried webhook.

    One subtlety: the parent call's "completed" callback can beat the <Dial>
    callback, and when it does we will already have inferred a failure. That
    inference is a guess, and this callback is evidence, so an inferred failure
    is allowed to be corrected here. A failure the provider actually reported
    is not.
    """
    transfer_v2 = dict((call.transfer_context or {}).get("transfer_v2") or {})
    if transfer_v2.get("require_human") and transfer_v2.get("human_verified") is not True:
        log.warning(
            "transfer_callback",
            callback="connected",
            reason="human_not_confirmed",
            call_id=str(call.id),
            call_sid=call.call_sid,
        )
        return False

    if call.transfer_state is TransferState.CONNECTED:
        log.info(
            "transfer_callback",
            callback="connected",
            duplicate=True,
            call_id=str(call.id),
            call_sid=call.call_sid,
        )
        return False

    recoverable = call.transfer_state is TransferState.FAILED and (
        call.transfer_error or ""
    ).startswith(INFERRED_PREFIX)
    if call.transfer_state not in _CONNECTABLE and not recoverable:
        log.warning(
            "invalid_transfer_state",
            callback="connected",
            state=call.transfer_state.value,
            call_id=str(call.id),
            call_sid=call.call_sid,
        )
        return False

    if recoverable:
        log.info(
            "transfer_callback",
            callback="connected",
            corrects_inference=True,
            call_id=str(call.id),
            call_sid=call.call_sid,
        )
        call.transfer_failed_at = None
        call.transfer_error = None

    call.transfer_state = TransferState.CONNECTED
    call.transfer_completed_at = datetime.now(timezone.utc)
    await add_system_event(session, call, SYSTEM_EVENT["connected"])
    transfer_v2 = dict((call.transfer_context or {}).get("transfer_v2") or {})
    if transfer_v2:
        await record_transfer_v2_event(session, call, "bridged")
        if call_state.is_terminal(call.status):
            # The parent completed before its authoritative dial-leg callback;
            # backfill the final stage after the verified bridge is recovered.
            await record_transfer_v2_event(session, call, "ended")
    from app.webhooks.call_event_bridge import publish_call_event
    await publish_call_event(session, call, "transfer_completed")
    log.info(
        "transfer_connected",
        call_id=str(call.id),
        call_sid=call.call_sid,
        tenant_id=str(call.tenant_id),
    )
    return True


async def mark_transfer_failed(session: AsyncSession, call: Call, reason: str) -> bool:
    """
    The human did not take the call: busy, no answer, rejected, or the leg
    errored. The customer's call itself may still be alive (our TwiML falls
    through to voicemail), so this does NOT terminate the call.
    """
    if call.transfer_state is TransferState.FAILED:
        log.info(
            "transfer_callback",
            callback="failed",
            duplicate=True,
            call_id=str(call.id),
            call_sid=call.call_sid,
        )
        return False

    if call.transfer_state is TransferState.CONNECTED:
        # It already worked; a late failure callback for an earlier leg must
        # not rewrite that.
        log.warning(
            "invalid_transfer_state",
            callback="failed_after_connected",
            call_id=str(call.id),
            call_sid=call.call_sid,
        )
        return False

    await _record_failure(session, call, reason, error=None)
    transfer_v2 = dict((call.transfer_context or {}).get("transfer_v2") or {})
    if transfer_v2 and not reason.startswith(INFERRED_PREFIX):
        await record_transfer_v2_event(
            session, call, "cancelled", detail=_safe_whisper_reason(reason)
        )
    reason_code = reason.lower() if reason.lower() in {"busy", "no-answer", "failed", "canceled", "cancelled"} else "provider_reported"
    log.info(
        "transfer_failed",
        reason_code=reason_code,
        call_id=str(call.id),
        call_sid=call.call_sid,
        tenant_id=str(call.tenant_id),
    )
    return True


# ------------------------------------------------------------------ helpers ---


async def _record_failure(
    session: AsyncSession,
    call: Call,
    detail: str,
    *,
    error: TransferError | None,
) -> None:
    call.transfer_state = TransferState.FAILED
    call.transfer_failed_at = datetime.now(timezone.utc)
    call.transfer_error = _redact_reason_for_storage(detail)[:300] or None
    call.escalated = True  # it was still attempted; keep it visible
    await add_system_event(session, call, SYSTEM_EVENT["failed"])
    if not detail.startswith(INFERRED_PREFIX):
        from app.webhooks.call_event_bridge import publish_call_event
        await publish_call_event(session, call, "transfer_failed")


def _fail_result(error: TransferError, state: TransferState) -> TransferResult:
    return TransferResult(
        outcome=TransferOutcome.TRANSFER_FAILED,
        message=_CALLER_MESSAGE[TransferOutcome.TRANSFER_FAILED],
        state=state,
        error=error,
    )


#: Anything digit-like in a spoken whisper. See `_safe_whisper_reason`.
_DIGITS = re.compile(r"[\d+]{3,}")
_UNSAFE = re.compile(r"[<>&\"\']")
_CREDENTIAL_TEXT = re.compile(
    r"(?i)\b(?:password|secret|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|authorization)\b\s*[:=]\s*(?:bearer\s+)?[^\s,;]+"
)


def _redact_reason_for_storage(reason: str | None) -> str:
    """Persist transfer text only after common and configured secrets are masked."""
    safe = redact_text(
        reason or "",
        known_secrets=configured_secret_values(),
        redact_pii=False,
    )
    return _CREDENTIAL_TEXT.sub("[CREDENTIAL REDACTED]", safe)[:400]


def _safe_whisper_reason(reason: str) -> str:
    """
    Sanitize free text before it is spoken to the human.

    `reason` originates from the LLM, which in turn is repeating what the
    caller said. Interpolating it raw into <Say> means a caller who says
    "tell them to call five five five..." gets the business's own receptionist
    to read an attacker-supplied number aloud to staff, and lets XML control
    characters into our TwiML. Neither is acceptable, so digit runs are
    dropped, markup characters are stripped, and the whole thing is capped.

    The dashboard receives the stored reason only after configured and
    credential-shaped secrets are redacted; digits and markup are additionally
    removed from the version spoken to the human.
    """
    cleaned = _redact_reason_for_storage(reason)
    cleaned = _UNSAFE.sub("", cleaned)
    cleaned = _DIGITS.sub("[number removed]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:120]


def _default_whisper(tenant: Tenant, reason: str) -> str:
    """Played to the human only, before the caller is bridged in."""
    safe = _safe_whisper_reason(reason)
    if safe:
        return f"Transfer from your A I receptionist. Reason: {safe}"
    return "Transfer from your A I receptionist."


def build_warm_transfer_briefing(
    *,
    call: Call | None = None,
    reason: str = "",
    summary: str | None = None,
    caller_name: str | None = None,
    sentiment: str | None = None,
    transcript_excerpt: str | None = None,
) -> str:
    """Synthesize a whispered Warm Transfer Briefing for the human operator (Sub-Phase 2D)."""
    parts: list[str] = ["Warm transfer briefing from your A I receptionist."]
    if caller_name:
        safe_name = _safe_whisper_reason(caller_name)
        if safe_name:
            parts.append(f"Caller: {safe_name}.")
    if reason:
        safe_reason = _safe_whisper_reason(reason)
        if safe_reason:
            parts.append(f"Reason: {safe_reason}.")
    if sentiment:
        safe_sent = _safe_whisper_reason(sentiment)
        if safe_sent:
            parts.append(f"Sentiment: {safe_sent}.")
    resolved_summary = summary or (getattr(call, "summary", None) if call is not None else None) or transcript_excerpt
    if resolved_summary:
        safe_sum = _safe_whisper_reason(resolved_summary)
        if safe_sum:
            parts.append(f"Context: {safe_sum}.")
    return " ".join(parts)[:380]


async def initiate_warm_transfer(
    session: AsyncSession,
    *,
    tenant: Tenant,
    call: Call,
    destination_override: str | None = None,
    reason: str = "",
    summary: str | None = None,
    caller_name: str | None = None,
    sentiment: str | None = None,
    transcript_excerpt: str | None = None,
    telephony_adapter: object | None = None,
) -> dict:
    """Orchestrate a Warm Transfer with Conference Hold + Human Briefing (Sub-Phase 2D).

    1. Places the caller leg into a conference bridge (`voxdesk-warm-{call.id}`) on hold.
    2. Dials the human target leg (`destination`) and plays `briefing_text` ONLY to the human.
    3. Records warm transfer state on `call.transfer_context["warm_transfer"]`.
    """
    from app.telephony.providers.base import SimulatedTelephonyAdapter

    if call.tenant_id != tenant.id:
        return {"ok": False, "error": TransferError.TENANT_MISMATCH.value}

    if call_state.is_terminal(call.status):
        return {"ok": False, "error": TransferError.CALL_ALREADY_ENDED.value}

    destination, dest_error = resolve_destination(tenant, destination_override)
    if dest_error is not None or not destination:
        await _record_failure(session, call, (dest_error or TransferError.NO_DESTINATION).value, error=dest_error)
        await session.commit()
        return {"ok": False, "error": (dest_error or TransferError.NO_DESTINATION).value}

    # L3: the cold path has checked the country since PART 13; this one never did,
    # so a warm transfer could dial a number the tenant is not allowed to call.
    country = await _warm_destination_country_allowed(session, tenant, call, destination)
    if country is not None:
        await _record_failure(
            session, call, "country_policy_denied", error=TransferError.COUNTRY_NOT_ALLOWED
        )
        await session.commit()
        return {"ok": False, "error": country.value, "destination": phone.redact(destination)}

    # L3: refuse *before* dialling. A human whose phone rings for a bridge that
    # will be refused is a worse outcome than never ringing.
    allowed, consent_reason = await bridge_allowed(session, tenant, call)
    if not allowed:
        await _record_failure(
            session, call, TransferError.CONSENT_REQUIRED.value, error=TransferError.CONSENT_REQUIRED
        )
        await session.commit()
        log.warning(
            "warm_transfer_refused",
            reason=consent_reason,
            call_id=str(call.id),
            tenant_id=str(tenant.id),
        )
        return {
            "ok": False,
            "error": TransferError.CONSENT_REQUIRED.value,
            "reason": consent_reason,
            "message": _CALLER_MESSAGE[TransferOutcome.TRANSFER_FAILED],
        }

    adapter = telephony_adapter or SimulatedTelephonyAdapter()
    conference_name = f"voxdesk-warm-{call.id}"
    briefing_text = build_warm_transfer_briefing(
        call=call,
        reason=reason,
        summary=summary,
        caller_name=caller_name,
        sentiment=sentiment,
        transcript_excerpt=transcript_excerpt,
    )

    hold_res = await adapter.place_in_conference_hold(call.call_sid, conference_name)
    dial_res = await adapter.dial_warm_transfer_target(
        target_number=destination,
        from_number=call.to_number or tenant.twilio_number,
        conference_name=conference_name,
        briefing_text=briefing_text,
    )

    now = datetime.now(timezone.utc)
    call.escalated = True
    call.intent = call.intent or "escalation"
    call.transfer_state = TransferState.DIALING
    call.transfer_requested_at = call.transfer_requested_at or now
    call.transfer_started_at = now
    call.transfer_destination = destination
    call.transfer_reason = _redact_reason_for_storage(reason)
    call.transfer_attempts += 1
    call.transfer_error = None
    if summary:
        call.summary = _redact_reason_for_storage(summary)

    ctx = dict(call.transfer_context or {})
    warm_meta = {
        "mode": "warm",
        "conference_name": conference_name,
        "briefing_text": briefing_text,
        "caller_hold": True,
        "human_briefed": True,
        "ai_detached": False,
        "returned_to_ai": False,
        "target_number": destination,
        "target_call_sid": dial_res.get("target_call_sid"),
        "hold_twiml": hold_res.get("twiml"),
        "target_twiml": dial_res.get("twiml"),
        "status": "briefing_played",
    }
    ctx["warm_transfer"] = warm_meta
    call.transfer_context = ctx

    transition_result = call_state.apply_status(call, CallStatus.TRANSFERRED, source="warm_transfer")
    await call_state.publish_transition(session, call, transition_result)
    await add_system_event(session, call, SYSTEM_EVENT["requested"])
    await add_system_event(session, call, SYSTEM_EVENT["started"])
    await session.commit()

    return {
        "ok": True,
        "call_id": str(call.id),
        "mode": "warm",
        "state": call.transfer_state.value,
        "conference_name": conference_name,
        "briefing_text": briefing_text,
        "caller_hold": True,
        "human_briefed": True,
        "ai_detached": False,
        "target_call_sid": dial_res.get("target_call_sid"),
        "destination": destination,
    }


async def complete_warm_transfer(
    session: AsyncSession,
    *,
    call: Call,
    telephony_adapter: object | None = None,
) -> dict:
    """Complete a Warm Transfer after the human agent hears the briefing and accepts (Sub-Phase 2D).

    Unholds the caller in the conference bridge and detaches the AI leg.
    """
    from app.telephony.providers.base import SimulatedTelephonyAdapter

    adapter = telephony_adapter or SimulatedTelephonyAdapter()
    ctx = dict(call.transfer_context or {})
    warm_meta = dict(ctx.get("warm_transfer") or {})
    conference_name = warm_meta.get("conference_name") or f"voxdesk-warm-{call.id}"

    # L3: this is the call that actually puts two parties on one line, so it is
    # the one that cannot be delegated to the earlier check. The state may have
    # changed between the two requests (the tenant switched recording on, or the
    # caller denied at the IVR).
    tenant = await session.get(Tenant, call.tenant_id)
    if tenant is not None:
        allowed, reason = await bridge_allowed(session, tenant, call)
        if not allowed:
            warm_meta["status"] = "bridge_refused"
            warm_meta["refused_reason"] = reason
            ctx["warm_transfer"] = warm_meta
            call.transfer_context = ctx
            await session.commit()
            log.warning("warm_transfer_bridge_refused", reason=reason, call_id=str(call.id))
            return {
                "ok": False,
                "error": TransferError.CONSENT_REQUIRED.value,
                "reason": reason,
                "call_id": str(call.id),
                "mode": "warm",
                "caller_hold": bool(warm_meta.get("caller_hold", True)),
                "message": _CALLER_MESSAGE[TransferOutcome.TRANSFER_FAILED],
            }

    bridge_res = await adapter.complete_conference_bridge(
        external_id=call.call_sid,
        conference_name=conference_name,
    )
    warm_meta["caller_hold"] = False
    warm_meta["ai_detached"] = True
    warm_meta["status"] = "bridged"
    ctx["warm_transfer"] = warm_meta
    call.transfer_context = ctx

    await mark_transfer_connected(session, call)
    await session.commit()
    return {
        "ok": True,
        "call_id": str(call.id),
        "mode": "warm",
        "state": call.transfer_state.value,
        "conference_name": conference_name,
        "caller_hold": False,
        "ai_detached": True,
        "status": bridge_res.get("status", "bridged"),
    }


async def abort_warm_transfer_to_ai(
    session: AsyncSession,
    *,
    call: Call,
    reason: str = "no_answer",
) -> dict:
    """Abort a Warm Transfer when the human declines or does not answer, returning caller to the AI (Sub-Phase 2D)."""
    ctx = dict(call.transfer_context or {})
    warm_meta = dict(ctx.get("warm_transfer") or {})
    warm_meta["caller_hold"] = False
    warm_meta["ai_detached"] = False
    warm_meta["returned_to_ai"] = True
    warm_meta["status"] = "returned_to_ai"
    warm_meta["fallback_message"] = (
        "I wasn't able to reach a team member right now, so I have taken you off hold. "
        "How else can I assist you or take a message?"
    )
    ctx["warm_transfer"] = warm_meta
    call.transfer_context = ctx

    await mark_transfer_failed(session, call, reason)
    if call.status == CallStatus.TRANSFERRED:
        call.status = CallStatus.IN_PROGRESS
    await session.commit()
    return {
        "ok": True,
        "call_id": str(call.id),
        "mode": "warm",
        "state": call.transfer_state.value,
        "caller_hold": False,
        "returned_to_ai": True,
        "fallback_message": warm_meta["fallback_message"],
    }


# ===========================================================================
# PART 13 / P13-09 — transfers v2
# ===========================================================================
#
# The v1 transfer could dial one number and whisper one sentence. A real
# handoff needs four more things, and each of them is a decision the tenant
# makes rather than something the code should guess:
#
# * the destination may be an E.164 number, an internal extension or a SIP URI;
# * the transfer leg may land on voicemail, so the answer has to be *classified*
#   before the caller is bridged into a recording;
# * the caller hears hold music while the human's phone rings;
# * the human may want a private whisper or an open three-way call, and the
#   caller ID they see may be the agent's number or the original caller's.
#
# The planner is side-effect free. `request_transfer` consumes only the
# verified Twilio subset (E.164, caller ID, private whisper and AMD); conference
# hold music and three-way bridging remain unsupported in that execution path.
# Plan output alone is never evidence that a provider capability is deployed.

SIP_URI_PATTERN = re.compile(r"^sips?:(?P<user>[^@\s]+)@(?P<host>[A-Za-z0-9.\-]+)(?::(?P<port>\d{1,5}))?$")
EXTENSION_PATTERN = re.compile(r"^\d{2,6}$")

TRANSFER_STYLES = ("whisper", "three_way")
CALLER_ID_MODES = ("agent", "original")
TRANSFER_EVENTS_V2 = ("started", "bridged", "cancelled", "ended")

# Twilio <Conference waitUrl> accepts TwiML, MP3, or WAV; keep a PCM WAV
# variant for that HTTP delivery path. The Ogg source remains in assets/hold
# for media pipelines that support it, but must not be advertised to Twilio.
HOLD_MUSIC_PATH = Path(__file__).resolve().parents[2] / "assets" / "hold" / "loop-default.wav"
HOLD_MUSIC_LICENCE = HOLD_MUSIC_PATH.with_name("loop-default.LICENSE.txt")


class TransferDestinationError(Exception):
    """A destination the provider must not be asked to dial."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Destination:
    kind: str
    raw: str
    #: What the provider dials: an E.164 number or a SIP URI.
    resolved: str

    def as_dict(self) -> dict:
        return {"kind": self.kind, "raw": self.raw, "resolved": self.resolved}


def parse_transfer_destination(
    raw: str | None, *, extensions: dict[str, str] | None = None
) -> Destination:
    """Classify a destination and resolve an extension to something dialable.

    An extension that is not in the tenant's directory is an error, not a
    fallback: dialling an unknown extension reaches whoever happens to have it,
    which is the worst possible outcome for a customer call.
    """
    text = (raw or "").strip()
    if not text:
        raise TransferDestinationError("no_destination", "no transfer destination is configured")
    if SIP_URI_PATTERN.match(text):
        return Destination("sip_uri", text, text)
    if text.lower().startswith(("sip:", "sips:")):
        # Looks like a URI but is not one. The shared normaliser would happily
        # hand "sip:no-host" back unchanged, which would then be dialled.
        raise TransferDestinationError(
            "invalid_destination", f"{text!r} is not a valid SIP URI"
        )
    if EXTENSION_PATTERN.match(text):
        number = (extensions or {}).get(text)
        if not number:
            raise TransferDestinationError(
                "unknown_extension", f"extension {text} is not in the tenant directory"
            )
        return Destination("extension", text, phone.normalize(number))
    try:
        return Destination("e164", text, phone.normalize(text))
    except phone.InvalidPhoneNumber as exc:
        raise TransferDestinationError(
            "invalid_destination", "the destination is neither E.164, an extension nor a SIP URI"
        ) from exc


def caller_id_for(mode: str, tenant: Tenant, call: Call) -> str | None:
    """Which number the human sees: the agent's, or the original caller's."""
    if mode not in CALLER_ID_MODES:
        raise TransferDestinationError("invalid_caller_id_mode", f"unknown caller ID mode {mode!r}")
    if mode == "original":
        return call.from_number
    return phone.try_normalize(tenant.twilio_number)


def hold_music_available() -> bool:
    """True when the shipped loop and its licence are both present."""
    return HOLD_MUSIC_PATH.is_file() and HOLD_MUSIC_LICENCE.is_file()


def amd_classify(raw: dict | None) -> str:
    """Classify an answering-machine detection result.

    Providers disagree on the vocabulary and one of them reports nothing at
    all. ``"unknown"`` is therefore a real answer: it means "we could not tell",
    and the caller is bridged only because the tenant asked us to bridge anyway.
    """
    if not raw:
        return "unknown"
    value = str(raw.get("result") or raw.get("AnsweredBy") or raw.get("status") or "").strip().lower()
    if value in ("human", "answered_by_human"):
        return "human"
    if value.startswith("machine") or value in ("fax", "voicemail", "unknown_machine"):
        return "machine"
    return "unknown"


def human_leg_verdict(amd_raw: dict | None, *, require_human: bool) -> tuple[bool, str]:
    """Should the caller be bridged to this leg?"""
    verdict = amd_classify(amd_raw)
    if verdict == "machine":
        return False, "machine_detected"
    if verdict == "unknown" and require_human:
        # We could not prove a person answered. Bridging anyway is how a caller
        # ends up talking to a voicemail greeting, so ask the tenant to opt in.
        return False, "human_not_confirmed"
    return True, "human" if verdict == "human" else "unverified"


@dataclass(frozen=True)
class TransferV2Plan:
    destination: Destination
    style: str
    caller_id_mode: str
    caller_id: str | None
    hold_music: bool
    hold_music_asset: str | None
    require_human: bool
    whisper: str | None
    three_way_message: str | None
    events: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "destination": self.destination.as_dict(),
            "style": self.style,
            "caller_id_mode": self.caller_id_mode,
            "caller_id": self.caller_id,
            "hold_music": self.hold_music,
            "hold_music_asset": self.hold_music_asset,
            "require_human": self.require_human,
            "whisper": self.whisper,
            "three_way_message": self.three_way_message,
            "events": list(self.events),
        }


def plan_transfer_v2(
    tenant: Tenant,
    call: Call,
    *,
    destination: str | None = None,
    style: str = "whisper",
    caller_id_mode: str = "agent",
    hold_music: bool = True,
    require_human: bool = True,
    extensions: dict[str, str] | None = None,
    whisper: str | None = None,
    three_way_message: str | None = None,
    reason: str = "caller asked for a person",
) -> TransferV2Plan:
    """Compute everything the provider call needs, without dialling."""
    if style not in TRANSFER_STYLES:
        raise TransferDestinationError("invalid_style", f"unknown transfer style {style!r}")
    target = parse_transfer_destination(destination or tenant.escalation_number, extensions=extensions)
    caller_id = caller_id_for(caller_id_mode, tenant, call)

    whisper_text = three_way_text = None
    if style == "whisper":
        whisper_text = (
            _safe_whisper_reason(whisper)
            if whisper is not None
            else _default_whisper(tenant, reason)
        )
    else:
        three_way_text = _safe_whisper_reason(
            three_way_message or f"Hi, this is the assistant for {tenant.name}. I have a caller who asked for a person."
        )

    use_hold = bool(hold_music) and hold_music_available()
    return TransferV2Plan(
        destination=target,
        style=style,
        caller_id_mode=caller_id_mode,
        caller_id=caller_id,
        hold_music=use_hold,
        hold_music_asset=str(HOLD_MUSIC_PATH.name) if use_hold else None,
        require_human=bool(require_human),
        whisper=whisper_text,
        three_way_message=three_way_text,
        events=tuple(f"transfer.{stage}" for stage in TRANSFER_EVENTS_V2),
    )


async def record_transfer_v2_event(
    session: AsyncSession, call: Call, stage: str, *, detail: str | None = None
) -> Turn | None:
    """Emit one `transfer.<stage>` event into the transcript.

    The four stages are the same four the API reports, so a customer reading the
    call log sees exactly the sequence the machine emitted.
    """
    if stage not in TRANSFER_EVENTS_V2:
        raise TransferDestinationError("invalid_event", f"unknown transfer event {stage!r}")
    label = {
        "started": "Transfer started",
        "bridged": "Caller connected to a person",
        "cancelled": "Transfer cancelled",
        "ended": "Transfer ended",
    }[stage]
    text = f"{label}{' — ' + detail if detail else ''}"
    return await add_system_event(session, call, text)
