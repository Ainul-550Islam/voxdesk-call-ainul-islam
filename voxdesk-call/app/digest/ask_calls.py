"""P21 ask-your-calls: a verified owner texts a question and gets an answer from the call records.

Security shape:
- Only a verified, enabled owner phone gets an answer. Any other sender gets ``handled=False``
  and no call data; the message then follows the ordinary inbound path.
- The business is the one the owner verified the number for. If the number is verified for
  several businesses, the business the number was texted to must be one of them; otherwise
  the question is refused.
- Questions map to a fixed set of tenant-scoped queries. The text is never turned into SQL,
  and no model writes queries.

Supported questions (matched case-insensitively, English or Bangla):
- who called today  /  আজ কে কে ফোন করেছিল
- how many calls today  /  আজ কতগুলো কল এসেছে
Anything else gets the list of questions it understands.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.digest_models import DigestPreference
from app.db.models import Call, CallDirection
from app.digest.summaries import DHAKA, SMS_CHANNELS
from app.telephony import phone

MAX_LISTED = 15
HELP = (
    "I can answer: \"who called today\" or \"how many calls today\". "
    "আজ কে কে ফোন করেছিল বা আজ কতগুলো কল এসেছে, এটা জিজ্ঞেস করতে পারেন।"
)
WHO_PHRASES = ("who called", "who rang", "callers today", "কে কে ফোন", "কে ফোন", "কারা ফোন")
COUNT_PHRASES = ("how many call", "how many", "number of call", "কতগুলো কল", "কতটি কল", "কত কল", "কয়টি কল")
NOT_AN_OWNER_REPLY = ""  # an unknown sender gets no reply from this module; the normal flow handles it


@dataclass(frozen=True)
class AskResult:
    handled: bool
    reply: str


def _today_window(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(DHAKA)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_local.astimezone(timezone.utc), now


def _intent(question: str) -> str | None:
    text = " ".join(question.lower().replace("?", " ").replace("।", " ").split())
    if any(p in text for p in WHO_PHRASES):
        return "who"
    if any(p in text for p in COUNT_PHRASES):
        return "count"
    return None


async def _owner_preferences(session: AsyncSession, from_number: str) -> list[DigestPreference]:
    try:
        key = phone.normalize(from_number)
    except phone.InvalidPhoneNumber:
        return []
    rows = await session.execute(
        select(DigestPreference).where(
            DigestPreference.destination == key,
            DigestPreference.channel.in_(SMS_CHANNELS),
            DigestPreference.verified.is_(True),
            DigestPreference.enabled.is_(True),
        )
    )
    return list(rows.scalars().all())


async def answer_question(session: AsyncSession, *, tenant_id: uuid.UUID, question: str, now: datetime | None = None) -> str:
    """Answer one question for one tenant from fixed queries. Caller has already checked the owner."""
    moment = now or datetime.now(timezone.utc)
    start, end = _today_window(moment)
    intent = _intent(question)
    if intent is None:
        return HELP
    rows = await session.execute(
        select(Call.from_number).where(
            Call.tenant_id == tenant_id,
            Call.direction == CallDirection.INBOUND,
            Call.started_at >= start,
            Call.started_at <= end,
        )
    )
    numbers = list(rows.scalars().all())
    if intent == "count":
        return f"Today ({moment.astimezone(DHAKA):%d %b}): {len(numbers)} inbound call(s)."
    if not numbers:
        return f"No inbound calls yet today ({moment.astimezone(DHAKA):%d %b})."
    counts = Counter(numbers)
    listed = [f"{num} ({n})" for num, n in counts.most_common(MAX_LISTED)]
    more = len(counts) - len(listed)
    tail = f" and {more} more" if more > 0 else ""
    return f"Today {len(numbers)} inbound call(s) from {len(counts)} number(s): " + ", ".join(listed) + tail + "."


async def answer_owner_text(
    session: AsyncSession,
    *,
    from_number: str,
    to_number: str,
    body: str,
    tenant_for_to: uuid.UUID | None = None,
    now: datetime | None = None,
) -> AskResult:
    """Answer a text from a possible owner. ``handled=False`` means not an owner: do not answer."""
    owned = await _owner_preferences(session, from_number)
    if not owned:
        return AskResult(handled=False, reply=NOT_AN_OWNER_REPLY)
    tenants = {p.tenant_id for p in owned}
    if tenant_for_to is not None:
        if tenant_for_to not in tenants:
            return AskResult(handled=True, reply="This number is not linked to that business.")
        tenant_id = tenant_for_to
    elif len(tenants) == 1:
        tenant_id = next(iter(tenants))
    else:
        return AskResult(handled=True, reply="This number is linked to more than one business. Text the business number you want.")
    reply = await answer_question(session, tenant_id=tenant_id, question=body, now=now)
    return AskResult(handled=True, reply=reply[:480])
