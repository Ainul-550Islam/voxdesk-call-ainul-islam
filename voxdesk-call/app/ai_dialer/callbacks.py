"""Pure callback time and inbound routing decisions; no telephony side effects."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .calling_window import CallingWindow, next_open


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def requested_callback_at(wall_time: datetime, *, timezone_name: str, fold: int | None = None) -> datetime:
    """Convert an explicit wall time, refusing nonexistent or ambiguous times.

    Callers should obtain the contact's confirmation, not infer human intent
    from this conversion. ``fold`` selects first (0) or second (1) occurrence.
    """
    if not isinstance(wall_time, datetime) or wall_time.tzinfo is not None:
        raise ValueError("wall_time must be naive local datetime")
    if fold is not None and (type(fold) is not int or fold not in (0, 1)):
        raise ValueError("fold must be 0, 1 or None")
    try:
        zone = ZoneInfo(timezone_name)
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("valid timezone name required") from exc
    choices: dict[int, datetime] = {}
    for index in (0, 1):
        instant = wall_time.replace(tzinfo=zone, fold=index).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None) == wall_time:
            choices[index] = instant
    if not choices:
        raise ValueError("nonexistent local callback time")
    if len(set(choices.values())) > 1 and fold is None:
        raise ValueError("ambiguous callback time requires fold")
    return choices[0 if fold is None else fold]


def plan_callback(*, now: datetime, explicit_at: datetime | None, schedule: CallingWindow,
                  contact_zone: ZoneInfo, max_days: int = 370) -> datetime | None:
    """Explicit times bypass windows; missing times use first opening ≥24h later.

    Returned times are only proposals. All authorization, DNC, billing, pause,
    cancellation, durable coordination and provider checks remain required.
    """
    now_utc = _utc(now, "now")
    if explicit_at is not None:
        result = _utc(explicit_at, "explicit_at")
        if result < now_utc:
            raise ValueError("explicit callback time is in the past")
        return result
    return next_open(schedule, now_utc + timedelta(hours=24), contact_zone, max_days=max_days)


@dataclass(frozen=True)
class InboundCallbackCandidate:
    campaign_status: str
    contact_stage: str
    node_channel: str
    last_dial_at: datetime
    matched_campaign_number: bool
    matched_contact: bool
    node_agent_id: str
    override_inbound_agent_id: str | None = None


def inbound_callback_agent(candidate: InboundCallbackCandidate, *, now: datetime) -> str | None:
    """Return a candidate agent only for an already tenant-scoped matched call.

    The caller is responsible for authorization, unambiguous number/contact
    matching, database isolation, availability and transaction boundaries.
    """
    if not isinstance(candidate, InboundCallbackCandidate):
        raise ValueError("typed candidate required")
    if type(candidate.matched_campaign_number) is not bool or type(candidate.matched_contact) is not bool:
        raise ValueError("match flags must be boolean")
    if not isinstance(candidate.node_agent_id, str) or not candidate.node_agent_id.strip():
        raise ValueError("node agent required")
    if candidate.override_inbound_agent_id is not None and (not isinstance(candidate.override_inbound_agent_id, str) or not candidate.override_inbound_agent_id.strip()):
        raise ValueError("override agent must be nonempty")
    now_utc, dial_utc = _utc(now, "now"), _utc(candidate.last_dial_at, "last_dial_at")
    if dial_utc > now_utc or now_utc - dial_utc > timedelta(days=30):
        return None
    if (candidate.campaign_status not in {"running", "paused"} or candidate.contact_stage != "enrolled"
            or candidate.node_channel != "call" or not candidate.matched_campaign_number or not candidate.matched_contact):
        return None
    return candidate.override_inbound_agent_id or candidate.node_agent_id
