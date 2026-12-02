"""Offline calling-window calculations; never a legal authorization to call.

Caller supplies holidays and verified timezone information. This module does
not own a holiday database, schedule jobs, validate consent or place calls.
All instants are aware datetimes; comparisons are performed in UTC so DST
folds and gaps cannot silently move a proposed dial to the wrong instant.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class TimezoneMode(str, Enum):
    CONTACT_LOCAL = "contact_local"
    DYNAMIC_VARIABLE = "dynamic_variable"
    FIXED = "fixed"


def _zone(name: str) -> ZoneInfo:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("an IANA timezone name is required")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("unknown IANA timezone") from exc


def resolve_timezone(mode: TimezoneMode, *, fallback: str, fixed: str | None = None,
                     dynamic_value: str | None = None, contact_zone: str | None = None) -> ZoneInfo:
    """Resolve trusted upstream contact-zone data; missing data uses fallback.

    Callers must derive and validate contact_zone from current US/CA numbering
    data; this function does not guess a timezone from an area code. Invalid
    supplied names raise rather than silently guessing.
    """
    if not isinstance(mode, TimezoneMode):
        raise ValueError("typed timezone mode required")
    default = _zone(fallback)
    if mode is TimezoneMode.FIXED:
        return _zone(fixed)  # type: ignore[arg-type]
    candidate = dynamic_value if mode is TimezoneMode.DYNAMIC_VARIABLE else contact_zone
    return default if candidate is None else _zone(candidate)


@dataclass(frozen=True, order=True)
class Window:
    start_minute: int
    end_minute: int

    def __post_init__(self) -> None:
        if type(self.start_minute) is not int or type(self.end_minute) is not int:
            raise ValueError("window times must be integers in minutes")
        if not (0 <= self.start_minute < self.end_minute <= 1440):
            raise ValueError("windows must fit in one local day")
        if self.start_minute % 15 or self.end_minute % 15:
            raise ValueError("window times must be in 15-minute increments")


@dataclass(frozen=True)
class CallingWindow:
    """Mapping from weekday 0=Monday to nonoverlapping windows and holidays."""
    weekdays: Mapping[int, tuple[Window, ...]]
    holidays: frozenset[date] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.weekdays, Mapping) or not self.weekdays:
            raise ValueError("at least one day with a window is required")
        copied: dict[int, tuple[Window, ...]] = {}
        for weekday, intervals in self.weekdays.items():
            if type(weekday) is not int or not 0 <= weekday <= 6:
                raise ValueError("weekday must be 0 through 6")
            if not isinstance(intervals, tuple) or any(not isinstance(w, Window) for w in intervals):
                raise ValueError("day windows must be a tuple of Window")
            ordered = tuple(sorted(intervals))
            if any(a.end_minute > b.start_minute for a, b in zip(ordered, ordered[1:])):
                raise ValueError("overlapping windows are ambiguous")
            copied[weekday] = ordered
        if not any(copied.values()):
            raise ValueError("at least one window is required")
        if not isinstance(self.holidays, frozenset) or any(type(day) is not date for day in self.holidays):
            raise ValueError("holidays must be a frozenset of dates")
        from types import MappingProxyType
        object.__setattr__(self, "weekdays", MappingProxyType(copied))


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("an aware datetime is required")
    return value.astimezone(timezone.utc)


def is_open(schedule: CallingWindow, instant: datetime, zone: ZoneInfo) -> bool:
    """New dials stop exactly one minute before the local closing time."""
    if not isinstance(schedule, CallingWindow) or not isinstance(zone, ZoneInfo):
        raise ValueError("typed schedule and ZoneInfo required")
    local = _utc(instant).astimezone(zone)
    if local.date() in schedule.holidays:
        return False
    seconds = local.hour * 3600 + local.minute * 60 + local.second + local.microsecond / 1_000_000
    return any(w.start_minute * 60 <= seconds < w.end_minute * 60 - 60
               for w in schedule.weekdays.get(local.weekday(), ()))


def _real_instants(wall: datetime, zone: ZoneInfo) -> tuple[datetime, ...]:
    """Map a local wall time to zero, one or two real UTC instants."""
    found: set[datetime] = set()
    for fold in (0, 1):
        candidate = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if candidate.astimezone(zone).replace(tzinfo=None) == wall:
            found.add(candidate)
    return tuple(sorted(found))


def next_open(schedule: CallingWindow, instant: datetime, zone: ZoneInfo, *, max_days: int = 370) -> datetime | None:
    """Find the first permitted instant at or after instant, or None within horizon.

    Holidays must be complete for the relevant jurisdiction. At a DST gap the
    start moves to the first real local minute inside the same window. A fold
    considers both occurrences. The result is in UTC; this does not authorize
    or reserve any attempt and does not cover double-dial/callback exceptions.
    """
    if type(max_days) is not int or not 1 <= max_days <= 3700:
        raise ValueError("max_days must be 1..3700")
    utc = _utc(instant)
    if is_open(schedule, utc, zone):
        return utc
    first_day = utc.astimezone(zone).date()
    for offset in range(max_days):
        day = first_day + timedelta(days=offset)
        if day in schedule.holidays:
            continue
        candidates: list[datetime] = []
        for window in schedule.weekdays.get(day.weekday(), ()):
            window_candidates: list[datetime] = []
            # A start in a DST gap can advance to a later real local minute.
            for minute in range(window.start_minute, window.end_minute - 1):
                wall = datetime.combine(day, time.min) + timedelta(minutes=minute)
                real = _real_instants(wall, zone)
                for candidate in real:
                    if candidate >= utc and is_open(schedule, candidate, zone):
                        window_candidates.append(candidate)
                if window_candidates:
                    break
                # Continue: a fold can have a second future occurrence even when
                # its first occurrence is already in the past.
            candidates.extend(window_candidates)
        if candidates:
            return min(candidates)
    return None
