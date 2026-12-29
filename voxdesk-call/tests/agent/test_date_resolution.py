"""P13: relative and ISO dates are resolved on the server, in the business timezone."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.agent.date_resolution import (
    resolve_caller_day,
    resolved_iso_day,
    resolved_iso_slot,
    to_english_hint,
)
from app.agent.functions import FunctionHandlers
from app.integrations.calendar import service as calendar_service

DHAKA = ZoneInfo("Asia/Dhaka")
NOW = datetime(2026, 12, 27, 10, 0, tzinfo=DHAKA)  # a Sunday


def test_iso_date_is_kept_as_is():
    r = resolve_caller_day("2027-01-04", timezone_name="Asia/Dhaka", now=NOW)
    assert r is not None and r.day.isoformat() == "2027-01-04" and r.at is None


def test_iso_datetime_is_split_into_day_and_time():
    r = resolve_caller_day("2027-01-04T10:30", timezone_name="Asia/Dhaka", now=NOW)
    assert r is not None
    assert r.day.isoformat() == "2027-01-04"
    assert r.at.strftime("%H:%M") == "10:30"


def test_tomorrow_resolves_to_the_next_local_day():
    r = resolve_caller_day("tomorrow", timezone_name="Asia/Dhaka", now=NOW)
    assert r is not None
    assert r.day == (NOW + timedelta(days=1)).date()


def test_unresolvable_input_is_none_not_a_guess():
    assert resolve_caller_day("hjkl qwerty", timezone_name="Asia/Dhaka", now=NOW) is None
    assert resolved_iso_day("", timezone_name="Asia/Dhaka", now=NOW) is None


def _handlers() -> FunctionHandlers:
    tenant = SimpleNamespace(
        id=uuid.uuid4(), name="Bright Smile Dental", timezone="Asia/Dhaka",
        appointment_minutes=30, google_calendar_id=None, notify_sms_number=None,
    )
    call = SimpleNamespace(id=uuid.uuid4(), from_number="+8801700000000", booked=False)
    return FunctionHandlers(session=None, tenant=tenant, call=call)


@pytest.mark.asyncio
async def test_read_back_of_a_relative_day_stores_the_absolute_date():
    h = _handlers()
    rb = await h.read_back_detail("date", "tomorrow")
    assert rb["ok"] is True
    local_tomorrow = (datetime.now(DHAKA) + timedelta(days=1)).date().isoformat()
    assert h.entity_ledger.is_confirmed("date", local_tomorrow) is False  # not confirmed yet
    assert (await h.confirm_detail("date", "tomorrow"))["ok"] is True
    assert h.entity_ledger.is_confirmed("date", local_tomorrow) is True


@pytest.mark.asyncio
async def test_unresolvable_day_is_refused_at_read_back():
    h = _handlers()
    rb = await h.read_back_detail("date", "hjkl qwerty")
    assert rb["ok"] is False


@pytest.mark.asyncio
async def test_natural_language_booking_goes_through_once_the_day_is_confirmed(monkeypatch):
    reached = []

    async def _record_book(*a, **k):
        reached.append(True)
        raise RuntimeError("stop after the gate")

    monkeypatch.setattr(calendar_service, "book", _record_book)
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"), ("email", "rahim@example.com"), ("date", "tomorrow at 10am"),
    ]:
        assert (await h.read_back_detail(kind, value))["ok"] is True
        assert (await h.confirm_detail(kind, value))["ok"] is True
    result = await h.dispatch("book_appointment", {
        "customer_name": "Rahim", "customer_phone": "01712345678",
        "customer_email": "rahim@example.com", "when": "tomorrow", "at": "10am",
    })
    assert result.get("outcome") != "NEEDS_CONFIRMATION"
    assert reached == [True]


@pytest.mark.asyncio
async def test_reschedule_is_refused_without_read_back(monkeypatch):
    from app.integrations.calendar.tools import SchedulingTools

    async def _found(self, phone):
        return SimpleNamespace(id=uuid.uuid4())

    async def _must_not_move(*a, **k):
        raise AssertionError("provider reached before the read-back gate")

    monkeypatch.setattr(SchedulingTools, "_find_upcoming", _found)
    monkeypatch.setattr(calendar_service, "reschedule", _must_not_move)

    h = _handlers()
    result = await h.dispatch("reschedule_appointment", {
        "customer_phone": "01712345678", "when": "2027-01-04", "at": "10:30",
    })
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert "phone number" in result["missing"] and "appointment date and time" in result["missing"]


def test_relative_day_with_a_time_keeps_the_time():
    r = resolve_caller_day("tomorrow at 10am", timezone_name="Asia/Dhaka", now=NOW)
    assert r is not None and r.at is not None and r.at.strftime("%H:%M") == "10:00"


def test_slot_value_carries_the_time_when_given():
    slot = resolved_iso_slot("tomorrow at 10am", timezone_name="Asia/Dhaka", now=NOW)
    assert slot == f"{(NOW + timedelta(days=1)).date().isoformat()}T10:00"


@pytest.mark.asyncio
async def test_booking_refused_when_only_the_day_was_confirmed(monkeypatch):
    """A confirmed day without its time is not enough: the time must be read back too."""
    from app.integrations.calendar import service as calendar_service

    async def _must_not_book(*a, **k):
        raise AssertionError("calendar reached with the time unconfirmed")

    monkeypatch.setattr(calendar_service, "book", _must_not_book)
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"), ("email", "rahim@example.com"), ("date", "tomorrow"),
    ]:
        await h.read_back_detail(kind, value)
        await h.confirm_detail(kind, value)
    result = await h.dispatch("book_appointment", {
        "customer_name": "Rahim", "customer_phone": "01712345678",
        "customer_email": "rahim@example.com", "when": "tomorrow", "at": "10am",
    })
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert "appointment date and time" in result["missing"]


def test_bangla_day_and_time_resolve_to_the_same_slot_as_english():
    english = resolved_iso_slot("tomorrow at 10am", timezone_name="Asia/Dhaka", now=NOW)
    bangla = resolved_iso_slot("কাল সকাল ১০টা", timezone_name="Asia/Dhaka", now=NOW)
    assert bangla is not None and bangla == english


def test_bangla_afternoon_and_evening_times_are_pm():
    assert to_english_hint("আজ বিকেল ৫টা") == "today 5pm"
    assert to_english_hint("কাল দুপুর ২টা") == "tomorrow 2pm"
    assert to_english_hint("কাল সন্ধ্যা ৭টা") == "tomorrow 7pm"
    assert to_english_hint("কাল সকাল ১০টা") == "tomorrow 10am"


def test_bangla_weekday_and_digit_time_resolve():
    r = resolve_caller_day("সোমবার ১০:৩০", timezone_name="Asia/Dhaka", now=NOW)
    assert r is not None and r.at is not None and r.at.strftime("%H:%M") == "10:30"
