# File: app/telephony/caller_block.py — F9: the inbound caller blocklist
"""Decide whether an inbound call is admitted, and manage the list that decides it.

The enforcement point is one function, ``admit_inbound``, called from
``app/telephony/twilio_handler.py`` *after* the webhook signature and tenant
lookup and *before* a ``Call`` row exists. That order is the whole design: a
blocked caller must not create a call, a session, a stream, a usage event or a
billing line, and a caller cannot spend the tenant's money by being refused.

Two properties worth stating out loud
-------------------------------------
* **Unparseable caller ids are not blocked.** Twilio sends ``anonymous`` and
  ``unavailable`` for withheld numbers. ``phone.normalize`` refuses to guess, and
  this module does not treat "I cannot parse it" as "block it" — a fail-closed
  blocklist would refuse every withheld number in the world.
* **Expiry needs no scheduler.** ``expires_at`` is compared at read time, so a
  temporary block stops being enforced the moment it lapses even if the worker
  that was supposed to tidy it up never ran. The row stays visible as history.

The cost on the hot path is one indexed lookup on ``(tenant_id, phone_e164)``.
That is deliberately not cached: a cache would put a window between "operator
unblocked the caller" and "the caller can reach reception", and the receptionist
who just unblocked them is the person who will notice the delay.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import log
from app.db.caller_block_models import CallerBlock
from app.telephony import phone as phone_util

#: Longest human-readable reason accepted. The column is 255; refusing longer
#: input is friendlier than truncating it silently.
MAX_REASON_LENGTH = 255
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500

CALLER_BLOCK_PHONE_INVALID = "CALLER_BLOCK_PHONE_INVALID"
CALLER_BLOCK_EXISTS = "CALLER_BLOCK_EXISTS"
CALLER_BLOCK_NOT_FOUND = "CALLER_BLOCK_NOT_FOUND"
CALLER_BLOCK_ALREADY_RELEASED = "CALLER_BLOCK_ALREADY_RELEASED"
CALLER_BLOCK_EXPIRY_IN_PAST = "CALLER_BLOCK_EXPIRY_IN_PAST"
CALLER_BLOCK_REASON_TOO_LONG = "CALLER_BLOCK_REASON_TOO_LONG"

STATE_ACTIVE = "active"
STATE_EXPIRED = "expired"
STATE_RELEASED = "released"


class CallerBlockError(Exception):
    """A refused request, carrying the code the API returns verbatim."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class CallerBlockVerdict:
    """The answer the inbound path needs, and nothing else."""

    blocked: bool
    phone: str
    reason: str = ""
    block_id: uuid.UUID | None = None
    expires_at: datetime | None = None
    #: True when a block exists but has lapsed. The caller is admitted; the
    #: distinction is kept because "expired" and "never blocked" look the same in
    #: a call log and are completely different in a support conversation.
    expired: bool = False


def _utc(value: datetime | None) -> datetime | None:
    """Treat a naive timestamp as UTC.

    SQLite (the test database) does not preserve offsets, so a column written as
    ``2026-12-29T12:00:00+00:00`` comes back naive. Comparing that to an aware
    ``datetime.now(timezone.utc)`` raises ``TypeError``, which would turn a
    perfectly ordinary expiry check into a 500 on the call path.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalise_caller(raw: str | None) -> str:
    """Return the E.164 form of a caller id, or raise ``CALLER_BLOCK_PHONE_INVALID``.

    Endpoint-style ids (``client:alice``, ``sip:...``) are refused on purpose:
    they are not phone numbers, and a blocklist that accepted them would let one
    tenant block a shared endpoint name it does not own.
    """
    text = (raw or "").strip()
    if not text or phone_util.looks_like_endpoint(text):
        raise CallerBlockError(
            CALLER_BLOCK_PHONE_INVALID,
            "A caller block needs a phone number in E.164 format (for example +15550101234).",
        )
    try:
        return phone_util.normalize(text)
    except phone_util.InvalidPhoneNumber as exc:
        raise CallerBlockError(CALLER_BLOCK_PHONE_INVALID, str(exc)) from exc


async def _find(session: AsyncSession, tenant_id: uuid.UUID, phone_e164: str) -> CallerBlock | None:
    return (
        await session.execute(
            select(CallerBlock).where(
                CallerBlock.tenant_id == tenant_id,
                CallerBlock.phone_e164 == phone_e164,
            )
        )
    ).scalar_one_or_none()


def _state(row: CallerBlock, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if not row.is_active:
        return STATE_RELEASED
    expires_at = _utc(row.expires_at)
    if expires_at is not None and expires_at <= now:
        return STATE_EXPIRED
    return STATE_ACTIVE


def view(row: CallerBlock, *, now: datetime | None = None) -> dict[str, Any]:
    """Public shape of a block. ``effective`` is the only field callers must check."""
    now = now or datetime.now(timezone.utc)
    state = _state(row, now)
    return {
        "id": str(row.id),
        "phone_e164": row.phone_e164,
        "reason": row.reason,
        "source": row.source,
        "state": state,
        "effective": state == STATE_ACTIVE,
        "is_active": bool(row.is_active),
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "released_at": row.released_at.isoformat() if row.released_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def is_blocked(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    phone: str,
    *,
    now: datetime | None = None,
) -> CallerBlockVerdict:
    """Is this already-normalised number currently blocked for this tenant?"""
    now = now or datetime.now(timezone.utc)
    row = await _find(session, tenant_id, phone)
    if row is None:
        return CallerBlockVerdict(blocked=False, phone=phone)
    state = _state(row, now)
    if state == STATE_ACTIVE:
        return CallerBlockVerdict(
            blocked=True,
            phone=phone,
            reason=row.reason,
            block_id=row.id,
            expires_at=_utc(row.expires_at),
        )
    return CallerBlockVerdict(
        blocked=False,
        phone=phone,
        reason=row.reason if state == STATE_EXPIRED else "",
        block_id=row.id,
        expires_at=_utc(row.expires_at),
        expired=state == STATE_EXPIRED,
    )


async def admit_inbound(
    session: AsyncSession, tenant_id: uuid.UUID, from_number: str | None
) -> CallerBlockVerdict:
    """The call-path entry point: verdict for a raw provider caller id.

    Unparseable ids (``anonymous``, ``unavailable``, a truncated trunk number)
    are admitted. See the module docstring: refusing them would block every
    withheld caller, which is not what any operator asked for.
    """
    try:
        normalised = normalise_caller(from_number)
    except CallerBlockError:
        return CallerBlockVerdict(blocked=False, phone="")
    return await is_blocked(session, tenant_id, normalised)


async def create_block(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    phone: str,
    reason: str = "",
    source: str = "manual",
    expires_at: datetime | None = None,
    created_by: uuid.UUID | None = None,
    now: datetime | None = None,
) -> tuple[CallerBlock, bool]:
    """Block a caller. Returns ``(row, created)``.

    A number that was released earlier is **reactivated** on the same row instead
    of raising: "block them again" is the operator's intent, and the earlier block
    is history worth keeping. A number that is currently blocked raises
    ``CALLER_BLOCK_EXISTS`` rather than silently overwriting someone else's reason.
    """
    now = now or datetime.now(timezone.utc)
    normalised = normalise_caller(phone)
    text = (reason or "").strip()
    if len(text) > MAX_REASON_LENGTH:
        raise CallerBlockError(
            CALLER_BLOCK_REASON_TOO_LONG,
            f"The reason may be at most {MAX_REASON_LENGTH} characters.",
        )
    expiry = _utc(expires_at)
    if expiry is not None and expiry <= now:
        raise CallerBlockError(
            CALLER_BLOCK_EXPIRY_IN_PAST, "The expiry must be in the future."
        )

    existing = await _find(session, tenant_id, normalised)
    if existing is not None:
        state = _state(existing, now)
        if state == STATE_ACTIVE:
            raise CallerBlockError(
                CALLER_BLOCK_EXISTS,
                f"{normalised} is already blocked for this tenant.",
                409,
            )
        existing.is_active = True
        existing.reason = text
        existing.source = source
        existing.expires_at = expiry
        existing.released_at = None
        existing.released_by = None
        existing.created_by = created_by or existing.created_by
        existing.updated_at = now
        await session.flush()
        log.info(
            "caller_block.reactivated",
            tenant_id=str(tenant_id),
            phone=phone_util.redact(normalised),
            previous_state=state,
        )
        return existing, False

    row = CallerBlock(
        tenant_id=tenant_id,
        phone_e164=normalised,
        reason=text,
        source=source,
        created_by=created_by,
        expires_at=expiry,
        is_active=True,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError as exc:
        # Two operators blocked the same number at once; the unique constraint is
        # the arbiter and the second one gets the same answer as a plain duplicate.
        await session.rollback()
        raise CallerBlockError(
            CALLER_BLOCK_EXISTS, f"{normalised} is already blocked for this tenant.", 409
        ) from exc
    log.info(
        "caller_block.created",
        tenant_id=str(tenant_id),
        phone=phone_util.redact(normalised),
        source=source,
    )
    return row, True


async def release_block(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    block_id: uuid.UUID,
    *,
    released_by: uuid.UUID | None = None,
    now: datetime | None = None,
) -> CallerBlock:
    """Let the caller back in. The row is kept, so the history survives."""
    now = now or datetime.now(timezone.utc)
    row = (
        await session.execute(
            select(CallerBlock).where(
                CallerBlock.tenant_id == tenant_id, CallerBlock.id == block_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise CallerBlockError(CALLER_BLOCK_NOT_FOUND, "No such caller block.", 404)
    if not row.is_active:
        raise CallerBlockError(
            CALLER_BLOCK_ALREADY_RELEASED, "This caller block is already released.", 409
        )
    row.is_active = False
    row.released_at = now
    row.released_by = released_by
    row.updated_at = now
    await session.flush()
    log.info(
        "caller_block.released",
        tenant_id=str(tenant_id),
        phone=phone_util.redact(row.phone_e164),
    )
    return row


async def list_blocks(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    include_released: bool = False,
    limit: int = DEFAULT_LIST_LIMIT,
    offset: int = 0,
) -> tuple[Sequence[CallerBlock], int]:
    """This tenant's blocks, newest first, plus the total for the same filter.

    Expired-but-unreleased rows are included: they are no longer enforced, and
    hiding them would make "why did we block them last month" unanswerable.
    """
    limit = max(1, min(int(limit), MAX_LIST_LIMIT))
    offset = max(0, int(offset))
    conditions = [CallerBlock.tenant_id == tenant_id]
    if not include_released:
        conditions.append(CallerBlock.is_active.is_(True))
    rows = (
        await session.execute(
            select(CallerBlock)
            .where(*conditions)
            .order_by(CallerBlock.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    total = (
        await session.execute(select(func.count()).select_from(CallerBlock).where(*conditions))
    ).scalar_one()
    return rows, int(total)
