"""F5: WhatsApp Cloud calling — bindings, the event ledger, and the action policy.

Three jobs, no HTTP and no provider object, so each can be tested on its own:

* **Bindings.** Which tenant answers a given Meta business phone number. The
  number id is unique platform-wide; a second claim is a 409, and another
  tenant's id is a 404 rather than a 403 (a 403 would confirm the row exists).
* **The event ledger.** Meta delivers calling webhooks with no exactly-once
  guarantee and no ordering guarantee, so "have I already acted on this?" has to
  be answered by the database. The unique key is ``(call_id, event,
  event_timestamp)``; a retry loses the insert and the handler does nothing twice.
* **The action policy.** A pure function: given an event and what this build can
  actually do, say what to call. It is separate from the HTTP handler and from the
  provider client because it is the part with a judgement call in it — see
  ``decide_action``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.whatsapp_call_models import WhatsAppCallBinding, WhatsAppCallEvent
from app.telephony.providers.whatsapp_meta import WhatsAppCallEvent as ParsedEvent


class WhatsAppCallError(Exception):
    """A refusal with a stable code, in the same shape the call-link API uses."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- #
# bindings
# --------------------------------------------------------------------------- #

async def create_binding(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    phone_number_id: str,
    display_number: str = "",
    agent_id: uuid.UUID | None = None,
    environment_id: uuid.UUID | None = None,
    label: str = "",
    created_by: uuid.UUID | None = None,
) -> WhatsAppCallBinding:
    """Claim a business phone number for a tenant. One number, one tenant."""
    number_id = (phone_number_id or "").strip()
    if not number_id:
        raise WhatsAppCallError(
            422,
            "WHATSAPP_PHONE_NUMBER_ID_REQUIRED",
            "A WhatsApp business phone number id is required.",
        )
    existing = await session.scalar(
        select(WhatsAppCallBinding).where(
            WhatsAppCallBinding.phone_number_id == number_id
        )
    )
    if existing is not None:
        if existing.tenant_id == tenant_id:
            raise WhatsAppCallError(
                409,
                "WHATSAPP_BINDING_EXISTS",
                "This WhatsApp business phone number is already bound to your account.",
            )
        # Another tenant holds it. Saying so would leak the fact that the number
        # exists on the platform; the operator can only learn "not available".
        raise WhatsAppCallError(
            409,
            "WHATSAPP_BINDING_UNAVAILABLE",
            "This WhatsApp business phone number is not available.",
        )
    row = WhatsAppCallBinding(
        tenant_id=tenant_id,
        environment_id=environment_id,
        phone_number_id=number_id,
        display_number=(display_number or "").strip()[:32],
        agent_id=agent_id,
        label=(label or "").strip()[:120],
        created_by=created_by,
    )
    session.add(row)
    await session.flush()
    return row


async def list_bindings(
    session: AsyncSession, *, tenant_id: uuid.UUID
) -> list[WhatsAppCallBinding]:
    rows = await session.scalars(
        select(WhatsAppCallBinding)
        .where(WhatsAppCallBinding.tenant_id == tenant_id)
        .order_by(WhatsAppCallBinding.created_at.desc())
    )
    return list(rows)


async def delete_binding(
    session: AsyncSession, *, tenant_id: uuid.UUID, binding_id: uuid.UUID
) -> None:
    row = await session.scalar(
        select(WhatsAppCallBinding).where(
            WhatsAppCallBinding.id == binding_id,
            WhatsAppCallBinding.tenant_id == tenant_id,
        )
    )
    if row is None:
        raise WhatsAppCallError(
            404, "WHATSAPP_BINDING_NOT_FOUND", "WhatsApp call binding not found."
        )
    await session.delete(row)
    await session.flush()


def binding_view(row: WhatsAppCallBinding) -> dict[str, Any]:
    """The operator's view. No secrets live on the row, so nothing is hidden."""
    return {
        "id": str(row.id),
        "phone_number_id": row.phone_number_id,
        "display_number": row.display_number,
        "label": row.label,
        "agent_id": str(row.agent_id) if row.agent_id else None,
        "enabled": bool(row.enabled),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def resolve_binding(
    session: AsyncSession,
    *,
    phone_number_id: str = "",
    e164_candidates: tuple[str, ...] = (),
) -> WhatsAppCallBinding | None:
    """Find whose call this is.

    The webhook's stable identifier for the business is Meta's number id, which
    arrives in ``value.metadata.phone_number_id``; the E.164 numbers in
    ``from``/``to`` are a documented fallback for a payload that omits metadata.
    Both paths end at an *enabled* binding — a disabled one is not a match.
    """
    number_id = (phone_number_id or "").strip()
    if number_id:
        row = await session.scalar(
            select(WhatsAppCallBinding).where(
                WhatsAppCallBinding.phone_number_id == number_id,
                WhatsAppCallBinding.enabled.is_(True),
            )
        )
        if row is not None:
            return row
    for candidate in e164_candidates:
        cleaned = (candidate or "").strip()
        if not cleaned:
            continue
        row = await session.scalar(
            select(WhatsAppCallBinding).where(
                WhatsAppCallBinding.display_number == cleaned,
                WhatsAppCallBinding.enabled.is_(True),
            )
        )
        if row is not None:
            return row
    return None


# --------------------------------------------------------------------------- #
# the event ledger
# --------------------------------------------------------------------------- #

async def find_event(
    session: AsyncSession, event: ParsedEvent
) -> WhatsAppCallEvent | None:
    """The row for this exact delivery, if it has already been handled.

    Checked **before** any call action, not after: a retry must not re-issue a
    ``reject`` or a ``terminate`` to Meta, and doing the action first and the
    insert second would make every duplicate ask Meta to hang up a call that is
    already gone. The ledger is the gate, the unique constraint is the backstop.
    """
    return await session.scalar(
        select(WhatsAppCallEvent).where(
            WhatsAppCallEvent.call_id == event.call_id,
            WhatsAppCallEvent.event == event.event,
            WhatsAppCallEvent.event_timestamp == int(event.timestamp or 0),
        )
    )


async def record_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    binding: WhatsAppCallBinding | None,
    event: ParsedEvent,
    action: str,
    action_status: str,
) -> tuple[WhatsAppCallEvent, bool]:
    """Insert the event, or return the existing row and ``False`` for a duplicate.

    ``event_timestamp`` is stored as ``0`` when Meta omits it: the column takes
    part in the unique key, and in SQL two NULLs are not equal — a nullable
    column would let the same duplicate insert twice, which is exactly the bug
    the constraint exists to prevent.
    """
    timestamp = int(event.timestamp or 0)
    existing = await session.scalar(
        select(WhatsAppCallEvent).where(
            WhatsAppCallEvent.call_id == event.call_id,
            WhatsAppCallEvent.event == event.event,
            WhatsAppCallEvent.event_timestamp == timestamp,
        )
    )
    if existing is not None:
        return existing, False

    row = WhatsAppCallEvent(
        tenant_id=tenant_id,
        binding_id=binding.id if binding is not None else None,
        call_id=event.call_id,
        event=event.event,
        direction=event.direction,
        event_timestamp=timestamp,
        from_number=event.from_number,
        to_number=event.to_number,
        status=event.status,
        duration_seconds=event.duration_seconds,
        action=action,
        action_status=action_status,
        payload=event.summary(),
    )
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        # The unique constraint is the real guard; the SELECT above is only a
        # cheap short-circuit for the common duplicate.
        again = await session.scalar(
            select(WhatsAppCallEvent).where(
                WhatsAppCallEvent.call_id == event.call_id,
                WhatsAppCallEvent.event == event.event,
                WhatsAppCallEvent.event_timestamp == timestamp,
            )
        )
        if again is None:  # pragma: no cover - constraint fired without a row
            raise
        return again, False
    return row, True


# --------------------------------------------------------------------------- #
# the action policy
# --------------------------------------------------------------------------- #

def decide_action(
    event: ParsedEvent,
    *,
    media_bridge_enabled: bool,
    provider_configured: bool,
) -> tuple[str, str]:
    """What to do about one event: ``(action, action_status)``.

    The judgement call is here. An inbound ``connect`` carries the caller's SDP
    offer and the business has 30–60 seconds to answer it. This build has no
    WebRTC media stack, so it cannot produce an SDP answer — and a call that is
    pre-accepted without one connects to silence: the caller hears nothing while
    both sides believe the call is up. **Rejecting is the honest failure**: the
    caller gets a normal "call ended" and can message instead.

    ``media_bridge_enabled`` is a configuration fact, not a promise: it is only
    true when somebody has actually wired a bridge, and even then the policy says
    ``reject`` because the bridge itself is not implemented in this build. That
    is not dead code — it is the switch the bridge will flip, and it is asserted
    in the tests so it cannot quietly become "accept and hope".
    """
    if event.event == "connect":
        if not event.is_inbound:
            return "none", "outbound_call_connected"
        if not provider_configured:
            return "none", "provider_not_configured"
        if media_bridge_enabled and event.has_sdp:
            # No implemented path reaches this yet; see the docstring.
            return "reject", "media_bridge_not_implemented"
        return "reject", "media_bridge_not_implemented"
    if event.event == "terminate":
        return "none", "call_terminated"
    return "none", "status_update"


def config_state(*, app_secret: str, access_token: str, phone_number_id: str, verify_token: str) -> dict[str, Any]:
    """Which of the four values a deployment needs are present. Never the values."""
    return {
        "app_secret": bool((app_secret or "").strip()),
        "verify_token": bool((verify_token or "").strip()),
        "access_token": bool((access_token or "").strip()),
        "phone_number_id": bool((phone_number_id or "").strip()),
        "webhooks_ready": bool((app_secret or "").strip() and (verify_token or "").strip()),
        "call_control_ready": bool(
            (access_token or "").strip() and (phone_number_id or "").strip()
        ),
    }
