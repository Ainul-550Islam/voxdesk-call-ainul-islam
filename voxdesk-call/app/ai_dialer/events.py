"""AI Dialer customer-event names and reference-only payload construction.

No event is emitted here. A future service must publish using the existing
transactional outbox inside the business transaction, preserve tenant and
environment in its envelope, authenticate all IDs and provide an idempotency
key per occurrence. Payloads intentionally exclude phone numbers, recordings,
transcripts, outcomes and arbitrary customer metadata.
"""
from __future__ import annotations

from enum import Enum
import uuid


class DialerEvent(str, Enum):
    CAMPAIGN_LAUNCHED = "ai_dialer.campaign.launched"
    CAMPAIGN_PAUSED = "ai_dialer.campaign.paused"
    CAMPAIGN_RESUMED = "ai_dialer.campaign.resumed"
    CAMPAIGN_STOPPED = "ai_dialer.campaign.stopped"
    CAMPAIGN_COMPLETED = "ai_dialer.campaign.completed"
    CONTACT_ENROLLED = "ai_dialer.contact.enrolled"
    CONTACT_ENROLL_FAILED = "ai_dialer.contact.enroll_failed"
    CONTACT_ATTEMPTED = "ai_dialer.contact.attempted"
    CONTACT_CONNECTED = "ai_dialer.contact.connected"
    CONTACT_CONVERTED = "ai_dialer.contact.converted"
    CONTACT_STOPPED = "ai_dialer.contact.stopped"
    CONTACT_FAILED = "ai_dialer.contact.failed"


CAMPAIGN_EVENTS = frozenset(e.value for e in DialerEvent if e.value.startswith("ai_dialer.campaign."))
CONTACT_EVENTS = frozenset(e.value for e in DialerEvent if e.value.startswith("ai_dialer.contact."))
EVENT_NAMES = CAMPAIGN_EVENTS | CONTACT_EVENTS


def payload_for(event: DialerEvent, *, campaign_id: uuid.UUID, contact_id: uuid.UUID | None = None) -> dict[str, str]:
    """Build a minimal payload, rejecting a malformed event/identity shape."""
    if type(event) is not DialerEvent or not isinstance(campaign_id, uuid.UUID):
        raise ValueError("typed event and campaign UUID required")
    if event.value in CONTACT_EVENTS:
        if not isinstance(contact_id, uuid.UUID):
            raise ValueError("contact event requires contact UUID")
        return {"campaign_id": str(campaign_id), "contact_id": str(contact_id)}
    if contact_id is not None:
        raise ValueError("campaign event must not have a contact UUID")
    return {"campaign_id": str(campaign_id)}
