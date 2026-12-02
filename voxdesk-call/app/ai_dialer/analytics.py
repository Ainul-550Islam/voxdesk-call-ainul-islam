"""Bounded in-memory analytics for already tenant/campaign-scoped snapshots.

This is not a DB query or authorization layer. All instants are aware and the
range is [start, end). A contact's *current* stage and caller-ID number are
used for filters, not historical values. Dialed and connected count distinct
contacts with matching dial events in the range. Converted counts those same
contacts with conversion timestamps in range. Conversion rate is converted /
dialed, or None if dialed is zero. Dials-over-time counts individual dial events;
conversions-over-time counts distinct converted contacts in that dialed cohort.
These explicit definitions require product review before reporting live data.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Iterable
from zoneinfo import ZoneInfo


class Bucket(str, Enum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


@dataclass(frozen=True)
class ContactSnapshot:
    id: str
    stage: str
    caller_id_number_id: str | None = None
    converted_at: datetime | None = None


@dataclass(frozen=True)
class DialEvent:
    id: str
    contact_id: str
    started_at: datetime
    connected: bool


@dataclass(frozen=True)
class Analytics:
    dialed: int
    connected: int
    converted: int
    conversion_rate: float | None
    disposition_edges: tuple[tuple[str, str, int], ...]
    dials_over_time: tuple[tuple[date, int], ...]
    conversions_over_time: tuple[tuple[date, int], ...]


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _period(value: datetime, zone: ZoneInfo, bucket: Bucket) -> date:
    local = _utc(value).astimezone(zone).date()
    if bucket is Bucket.DAY:
        return local
    if bucket is Bucket.WEEK:
        return local - timedelta(days=local.weekday())
    return local.replace(day=1)


def summarize(contacts: Iterable[ContactSnapshot], dials: Iterable[DialEvent], *,
              start: datetime, end: datetime, bucket: Bucket, zone: ZoneInfo,
              stage: str | None = None, phone_number_id: str | None = None,
              contact_id: str | None = None, max_contacts: int = 100_000,
              max_dials: int = 1_000_000) -> Analytics:
    """Calculate aggregate numbers; caller must query all relevant scoped rows.

    IDs must be unique per kind. Unknown dial contacts fail rather than silently
    disappearing. Missing buckets are omitted. No event timestamps, names,
    phone numbers, transcripts or raw outcomes are returned.
    """
    start_utc, end_utc = _utc(start), _utc(end)
    if start_utc >= end_utc or type(bucket) is not Bucket or not isinstance(zone, ZoneInfo):
        raise ValueError("invalid interval, bucket, or timezone")
    if type(max_contacts) is not int or not 1 <= max_contacts <= 100_000 or type(max_dials) is not int or not 1 <= max_dials <= 1_000_000:
        raise ValueError("invalid row limits")
    for value in (stage, phone_number_id, contact_id):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("filters must be nonempty strings")
    all_contacts: dict[str, ContactSnapshot] = {}
    for index, contact in enumerate(contacts, 1):
        if index > max_contacts:
            raise ValueError("contact limit exceeded")
        if not isinstance(contact, ContactSnapshot) or not isinstance(contact.id, str) or not contact.id.strip() or not isinstance(contact.stage, str) or not contact.stage.strip():
            raise ValueError("invalid contact snapshot")
        if contact.caller_id_number_id is not None and (not isinstance(contact.caller_id_number_id, str) or not contact.caller_id_number_id.strip()):
            raise ValueError("invalid caller id")
        if contact.converted_at is not None:
            _utc(contact.converted_at)
        if contact.id in all_contacts:
            raise ValueError("duplicate contact id")
        all_contacts[contact.id] = contact
    selected = {key: c for key, c in all_contacts.items()
                if (stage is None or c.stage == stage)
                and (phone_number_id is None or c.caller_id_number_id == phone_number_id)
                and (contact_id is None or c.id == contact_id)}
    dialed: set[str] = set()
    connected: set[str] = set()
    events_by_date: Counter[date] = Counter()
    seen_dials: set[str] = set()
    for index, event in enumerate(dials, 1):
        if index > max_dials:
            raise ValueError("dial limit exceeded")
        if not isinstance(event, DialEvent) or not isinstance(event.id, str) or not event.id.strip() or not isinstance(event.contact_id, str) or type(event.connected) is not bool:
            raise ValueError("invalid dial event")
        if event.id in seen_dials:
            raise ValueError("duplicate dial id")
        seen_dials.add(event.id)
        if event.contact_id not in all_contacts:
            raise ValueError("dial references unknown contact")
        started = _utc(event.started_at)
        if event.contact_id not in selected or not start_utc <= started < end_utc:
            continue
        dialed.add(event.contact_id)
        if event.connected:
            connected.add(event.contact_id)
        events_by_date[_period(started, zone, bucket)] += 1
    converted = {key for key in dialed if selected[key].converted_at is not None
                 and start_utc <= _utc(selected[key].converted_at) < end_utc}
    conversions: Counter[date] = Counter(_period(selected[key].converted_at, zone, bucket) for key in converted)  # type: ignore[arg-type]
    dispositions = Counter(c.stage for c in selected.values())
    return Analytics(len(dialed), len(connected), len(converted),
                     len(converted) / len(dialed) if dialed else None,
                     tuple(("All contacts", key, count) for key, count in sorted(dispositions.items())),
                     tuple(sorted(events_by_date.items())), tuple(sorted(conversions.items())))
