"""P13 accuracy: phone, email and date must be read back and confirmed before a write.

Pure ledger tests plus FunctionHandlers gate tests. The gate tests stop before any
calendar, database or CRM call, so nothing here needs a provider or a database.
"""
from __future__ import annotations

import uuid
from datetime import timezone
from types import SimpleNamespace

import pytest

from app.agent.entity_confirmation import (
    EntityConfirmationLedger,
    EntityError,
    check_write_gate,
    ledger_for_call,
    normalize_date,
    normalize_email,
    normalize_phone,
)
from app.agent.functions import FunctionHandlers


# ----------------------------------------------------------- normalising ---

def test_bangla_digits_become_ascii_phone():
    assert normalize_phone("০১৭১২৩৪৫৬৭৮") == "01712345678"


def test_phone_keeps_plus_and_drops_separators():
    assert normalize_phone("+880 1712-345 678") == "+8801712345678"


@pytest.mark.parametrize("bad", ["12345", "abc", "", "1" * 16])
def test_phone_rejects_wrong_length_or_letters(bad):
    with pytest.raises(EntityError):
        normalize_phone(bad)


def test_email_is_lowercased_and_validated():
    assert normalize_email("  Rahim.Ali@Example.COM ") == "rahim.ali@example.com"
    with pytest.raises(EntityError):
        normalize_email("rahim at example dot com")


def test_date_with_time_normalises_to_minute_precision():
    assert normalize_date("2027-01-04T10:30:45") == "2027-01-04T10:30"


def test_date_only_and_bangla_digits_in_date():
    assert normalize_date("2027-01-04") == "2027-01-04"
    assert normalize_date("২০২৭-০১-০৪") == "2027-01-04"


def test_invalid_date_is_rejected():
    with pytest.raises(EntityError):
        normalize_date("next tuesday")


# ---------------------------------------------------------------- read-back ---

def test_phone_readback_is_spelled_one_digit_at_a_time():
    ledger = EntityConfirmationLedger()
    entry = ledger.read_back("phone", "01712345678")
    assert entry.readback_en.startswith(
        "Your number is zero, one, seven, one, two, three, four, five, six, seven, eight."
    )
    assert entry.readback_en.endswith("Is that right?")


def test_email_readback_spells_symbols():
    ledger = EntityConfirmationLedger()
    entry = ledger.read_back("email", "ali@mail.com")
    assert "a, l, i, at, m, a, i, l, dot, c, o, m" in entry.readback_en


def test_bangla_readback_is_present_for_every_kind():
    ledger = EntityConfirmationLedger()
    assert ledger.read_back("phone", "01712345678").readback_bn.endswith("ঠিক আছে?")
    assert ledger.read_back("email", "a@b.co").readback_bn.endswith("ঠিক আছে?")
    assert ledger.read_back("date", "2027-01-04T10:30").readback_bn.endswith("ঠিক আছে?")


def test_value_is_not_confirmed_until_confirm_is_called():
    ledger = EntityConfirmationLedger()
    ledger.read_back("phone", "01712345678")
    assert ledger.is_confirmed("phone", "01712345678") is False
    ledger.confirm("phone", "01712345678")
    assert ledger.is_confirmed("phone", "01712345678") is True


def test_confirming_a_value_never_read_back_is_refused():
    ledger = EntityConfirmationLedger()
    with pytest.raises(EntityError):
        ledger.confirm("phone", "01712345678")


def test_wrong_readback_corrected_old_value_cannot_be_confirmed():
    ledger = EntityConfirmationLedger()
    ledger.read_back("phone", "01712345678")
    # Caller says "no, it ends in 9". The corrected value replaces the pending one.
    ledger.read_back("phone", "01712345679")
    with pytest.raises(EntityError):
        ledger.confirm("phone", "01712345678")  # the old, rejected value
    assert ledger.is_confirmed("phone", "01712345678") is False
    ledger.confirm("phone", "01712345679")
    assert ledger.is_confirmed("phone", "01712345679") is True


def test_correction_clears_an_earlier_confirmation():
    ledger = EntityConfirmationLedger()
    ledger.read_back("phone", "01712345678")
    ledger.confirm("phone", "01712345678")
    ledger.read_back("phone", "01712345679")  # caller corrects it
    assert ledger.is_confirmed("phone", "01712345678") is False
    assert ledger.is_confirmed("phone", "01712345679") is False


def test_unknown_kind_is_refused():
    with pytest.raises(EntityError):
        EntityConfirmationLedger().read_back("passport", "X123")


# -------------------------------------------------------------------- gate ---

def test_gate_refuses_booking_until_all_three_confirmed():
    ledger = EntityConfirmationLedger()
    refusal = check_write_gate(
        ledger, phone="01712345678", email="a@b.co", when="2027-01-04T10:30", require_all=True
    )
    assert refusal["ok"] is False
    assert refusal["outcome"] == "NEEDS_CONFIRMATION"
    assert set(refusal["missing"]) == {"phone number", "email address", "appointment date and time"}


def test_gate_allows_booking_when_all_three_confirmed():
    ledger = EntityConfirmationLedger()
    for kind, value in [
        ("phone", "01712345678"),
        ("email", "a@b.co"),
        ("date", "2027-01-04T10:30"),
    ]:
        ledger.read_back(kind, value)
        ledger.confirm(kind, value)
    assert (
        check_write_gate(
            ledger, phone="01712345678", email="a@b.co", when="2027-01-04T10:30", require_all=True
        )
        is None
    )


def test_gate_for_crm_write_only_checks_values_that_were_given():
    ledger = EntityConfirmationLedger()
    assert check_write_gate(ledger, phone=None, email=None, require_all=False) is None
    refusal = check_write_gate(ledger, phone="01712345678", require_all=False)
    assert refusal is not None and refusal["missing"] == ["phone number"]


# ------------------------------------------------------ FunctionHandlers gate ---

def _handlers(call_id: uuid.UUID | None = None) -> FunctionHandlers:
    tenant = SimpleNamespace(
        id=uuid.uuid4(),
        name="Bright Smile Dental",
        timezone="Asia/Dhaka",
        appointment_minutes=30,
        google_calendar_id=None,
        notify_sms_number=None,
    )
    call = SimpleNamespace(id=call_id or uuid.uuid4(), from_number="+8801700000000", booked=False)
    return FunctionHandlers(session=None, tenant=tenant, call=call)


@pytest.mark.asyncio
async def test_booking_refused_without_confirmation_and_never_reaches_calendar():
    h = _handlers()

    async def _must_not_be_called(*a, **k):
        raise AssertionError("calendar reached before the read-back gate")

    h.calendar.list_busy = _must_not_be_called
    h.calendar.create_event = _must_not_be_called
    result = await h.book_appointment(
        customer_name="Rahim",
        customer_phone="01712345678",
        customer_email="rahim@example.com",
        starts_at="2027-01-04T10:30",
    )
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_booking_passes_the_gate_after_confirmation():
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"),
        ("email", "rahim@example.com"),
        ("date", "2027-01-04T10:30"),
    ]:
        assert (await h.read_back_detail(kind, value))["ok"] is True
        assert (await h.confirm_detail(kind, value))["ok"] is True

    async def _busy(*a, **k):
        # Reached only if the gate let the booking through. Returning a busy slot
        # stops the flow before any write, so the test needs no database.
        return [object()]

    h.calendar.list_busy = _busy
    result = await h.book_appointment(
        customer_name="Rahim",
        customer_phone="01712345678",
        customer_email="rahim@example.com",
        starts_at="2027-01-04T10:30",
    )
    assert result.get("outcome") != "NEEDS_CONFIRMATION"
    assert result["ok"] is False
    assert "just taken" in result["message"]


@pytest.mark.asyncio
async def test_qualify_lead_refused_for_unconfirmed_phone():
    h = _handlers()
    result = await h.qualify_lead(need="teeth whitening", customer_phone="01712345678")
    assert result["outcome"] == "NEEDS_CONFIRMATION"


@pytest.mark.asyncio
async def test_confirmations_survive_a_new_handler_for_the_same_call():
    call_id = uuid.uuid4()
    first = _handlers(call_id)
    await first.read_back_detail("phone", "01712345678")
    await first.confirm_detail("phone", "01712345678")

    later_turn = _handlers(call_id)  # the pipeline builds a new handler per turn
    assert later_turn.entity_ledger is first.entity_ledger
    assert later_turn.entity_ledger.is_confirmed("phone", "01712345678") is True


def test_ledger_for_unknown_call_is_fresh_and_not_shared():
    assert ledger_for_call(None) is not ledger_for_call(None)


@pytest.mark.asyncio
async def test_new_tools_are_on_the_dispatch_allowlist():
    h = _handlers()
    readback = await h.dispatch("read_back_detail", {"kind": "phone", "value": "01712345678"})
    assert readback["ok"] is True
    confirm = await h.dispatch("confirm_detail", {"kind": "phone", "value": "01712345678"})
    assert confirm["ok"] is True


def test_ledger_accepts_non_uuid_thread_identifiers():
    # Messaging channels pass a thread object whose id need not be a UUID.
    first = ledger_for_call("thread-42")
    assert ledger_for_call("thread-42") is first
    assert ledger_for_call("thread-43") is not first


def test_prompt_asks_for_email_and_read_back_before_booking():
    from app.agent.prompts import AGENT_RULES

    assert "email address" in AGENT_RULES
    assert "read_back_detail" in AGENT_RULES
    assert "confirm_detail" in AGENT_RULES


# ------------------------------------------- live path: dispatch -> SchedulingTools ---
# The live agent never calls FunctionHandlers.book_appointment directly. dispatch()
# routes it to SchedulingTools, so these tests go through dispatch() as well.

# The calendar parser takes a day and a time as separate fields, so the live
# arguments are passed as `when` + `at` (see the ISO datetime note in the P13 report).
_BOOK_ARGS = {
    "customer_name": "Rahim",
    "customer_phone": "01712345678",
    "customer_email": "rahim@example.com",
    "when": "2027-01-04",
    "at": "10:30",
}


@pytest.mark.asyncio
async def test_live_dispatch_booking_refused_before_any_service_call(monkeypatch):
    from app.integrations.calendar import service as calendar_service

    async def _must_not_book(*a, **k):
        raise AssertionError("calendar service reached before the read-back gate")

    monkeypatch.setattr(calendar_service, "book", _must_not_book)
    h = _handlers()
    result = await h.dispatch("book_appointment", dict(_BOOK_ARGS))
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert result["ok"] is False
    assert set(result["missing"]) == {"phone number", "email address", "appointment date and time"}


@pytest.mark.asyncio
async def test_live_dispatch_booking_refused_for_email_never_read_back(monkeypatch):
    from app.integrations.calendar import service as calendar_service

    async def _must_not_book(*a, **k):
        raise AssertionError("calendar service reached with an unconfirmed email")

    monkeypatch.setattr(calendar_service, "book", _must_not_book)
    h = _handlers()
    for kind, value in [("phone", "01712345678"), ("date", "2027-01-04T10:30")]:
        await h.read_back_detail(kind, value)
        await h.confirm_detail(kind, value)
    result = await h.dispatch("book_appointment", dict(_BOOK_ARGS))
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert result["missing"] == ["email address"]


@pytest.mark.asyncio
async def test_live_dispatch_books_only_after_all_three_confirmed(monkeypatch):
    from app.integrations.calendar import service as calendar_service

    reached = []

    async def _record_book(*a, **k):
        reached.append(True)
        raise RuntimeError("stop after the gate; the test only checks the gate")

    monkeypatch.setattr(calendar_service, "book", _record_book)
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"),
        ("email", "rahim@example.com"),
        ("date", "2027-01-04T10:30"),
    ]:
        await h.read_back_detail(kind, value)
        await h.confirm_detail(kind, value)
    # The calendar parser reads a day and a time as separate fields (see the
    # ISO datetime note in the P13 report), so this test passes them that way.
    args = {
        "customer_name": "Rahim",
        "customer_phone": "01712345678",
        "customer_email": "rahim@example.com",
        "when": "2027-01-04",
        "at": "10:30",
    }
    result = await h.dispatch("book_appointment", args)
    assert result.get("outcome") != "NEEDS_CONFIRMATION"
    assert reached == [True]


# ------------------------------------------------ day-only confirmation ---
# The caller may confirm only the day ("কাল", "2027-01-04"). A booking needs the
# day AND the time, read back and confirmed as one slot, so a day-only
# confirmation must never let a write through.

_DAY_ONLY_ARGS = {
    "customer_name": "Rahim",
    "customer_phone": "01712345678",
    "customer_email": "rahim@example.com",
}


@pytest.mark.asyncio
async def test_live_dispatch_day_only_confirmation_never_books_with_a_time(monkeypatch):
    from app.integrations.calendar import service as calendar_service

    async def _must_not_book(*a, **k):
        raise AssertionError("calendar reached on a day-only confirmation")

    monkeypatch.setattr(calendar_service, "book", _must_not_book)
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"),
        ("email", "rahim@example.com"),
        ("date", "2027-01-04"),  # the day only, no time
    ]:
        await h.read_back_detail(kind, value)
        await h.confirm_detail(kind, value)
    args = {**_DAY_ONLY_ARGS, "when": "2027-01-04", "at": "10:30"}
    result = await h.dispatch("book_appointment", args)
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert result["missing"] == ["appointment date and time"]


@pytest.mark.asyncio
async def test_live_dispatch_day_only_booking_asks_for_the_time(monkeypatch):
    from app.integrations.calendar import service as calendar_service

    reached = []

    async def _record_book(*a, **k):
        reached.append(True)
        raise AssertionError("calendar reached without a time")

    monkeypatch.setattr(calendar_service, "book", _record_book)
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"),
        ("email", "rahim@example.com"),
        ("date", "2027-01-04"),
    ]:
        await h.read_back_detail(kind, value)
        await h.confirm_detail(kind, value)
    result = await h.dispatch(
        "book_appointment", {**_DAY_ONLY_ARGS, "when": "2027-01-04"}
    )
    assert result["outcome"] == "NEEDS_CLARIFICATION"
    assert reached == []


def _scheduling_tools(ledger):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.integrations.calendar.tools import SchedulingTools

    tenant = SimpleNamespace(
        id=uuid.uuid4(),
        name="Bright Smile Dental",
        timezone="Asia/Dhaka",
        appointment_minutes=30,
        google_calendar_id=None,
        notify_sms_number=None,
    )
    now = datetime(2026, 12, 27, 9, 0, tzinfo=ZoneInfo("Asia/Dhaka"))
    return SchedulingTools(None, tenant, now=now, entity_ledger=ledger)


def _ledger_with(*pairs):
    ledger = EntityConfirmationLedger()
    for kind, value in pairs:
        ledger.read_back(kind, value)
        ledger.confirm(kind, value)
    return ledger


@pytest.mark.asyncio
async def test_reschedule_refused_when_only_the_day_was_confirmed(monkeypatch):
    from app.integrations.calendar import service as calendar_service
    from app.integrations.calendar.tools import SchedulingTools

    async def _find(self, customer_phone):
        return SimpleNamespace(id=uuid.uuid4())

    async def _must_not_reschedule(*a, **k):
        raise AssertionError("reschedule reached on a day-only confirmation")

    monkeypatch.setattr(SchedulingTools, "_find_upcoming", _find)
    monkeypatch.setattr(calendar_service, "reschedule", _must_not_reschedule)
    tools = _scheduling_tools(
        _ledger_with(("phone", "01712345678"), ("date", "2027-01-04"))
    )
    result = await tools.reschedule_appointment("01712345678", "2027-01-04", "10:30")
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert result["missing"] == ["appointment date and time"]


@pytest.mark.asyncio
async def test_reschedule_proceeds_when_the_full_slot_was_confirmed(monkeypatch):
    """Positive control: the refusal above is the gate, not a broken fixture."""
    from app.integrations.calendar import service as calendar_service
    from app.integrations.calendar.tools import SchedulingTools

    async def _find(self, customer_phone):
        return SimpleNamespace(id=uuid.uuid4())

    reached = []

    async def _record_reschedule(*a, **k):
        reached.append(True)
        raise RuntimeError("stop after the gate; the test only checks the gate")

    monkeypatch.setattr(SchedulingTools, "_find_upcoming", _find)
    monkeypatch.setattr(calendar_service, "reschedule", _record_reschedule)
    tools = _scheduling_tools(
        _ledger_with(("phone", "01712345678"), ("date", "2027-01-04T10:30"))
    )
    # The RuntimeError is caught by _bounded or surfaces; either way the gate passed.
    try:
        await tools.reschedule_appointment("01712345678", "2027-01-04", "10:30")
    except RuntimeError:
        pass
    assert reached == [True]


@pytest.mark.asyncio
async def test_live_dispatch_advertised_starts_at_iso_reaches_the_calendar(monkeypatch):
    """The schema the model is shown asks for `starts_at` (ISO local datetime).

    dispatch renames it to `when`, and the scheduling tool splits the time out of
    the ISO value. A full ISO value that was confirmed as a slot must reach the
    calendar service with that exact local time.
    """
    from app.integrations.calendar import service as calendar_service

    seen = []

    async def _record_book(session, tenant, request, now=None):
        seen.append(request.start)
        raise RuntimeError("stop after the gate; the test only checks the gate")

    monkeypatch.setattr(calendar_service, "book", _record_book)
    h = _handlers()
    for kind, value in [
        ("phone", "01712345678"),
        ("email", "rahim@example.com"),
        ("date", "2027-01-04T10:30"),
    ]:
        await h.read_back_detail(kind, value)
        await h.confirm_detail(kind, value)
    result = await h.dispatch(
        "book_appointment",
        {
            "customer_name": "Rahim",
            "customer_phone": "01712345678",
            "customer_email": "rahim@example.com",
            "starts_at": "2027-01-04T10:30",
        },
    )
    assert result.get("outcome") != "NEEDS_CONFIRMATION"
    assert len(seen) == 1
    # Asia/Dhaka is UTC+6, so 10:30 local is 04:30 UTC.
    assert seen[0].utcoffset() is not None
    assert seen[0].astimezone(timezone.utc).strftime("%H:%M") == "04:30"


# ------------------------------------------- cancel and message write gates ---
# A destructive or saving write keyed on a caller phone must not run on a number
# that was never read back. Each refusal test has a positive control.


@pytest.mark.asyncio
async def test_cancel_refused_for_unconfirmed_phone_and_never_looks_up(monkeypatch):
    from app.integrations.calendar import service as calendar_service
    from app.integrations.calendar.tools import SchedulingTools

    async def _must_not_look_up(self, customer_phone):
        raise AssertionError("appointment looked up for an unconfirmed phone")

    async def _must_not_cancel(*a, **k):
        raise AssertionError("cancel reached for an unconfirmed phone")

    monkeypatch.setattr(SchedulingTools, "_find_upcoming", _must_not_look_up)
    monkeypatch.setattr(calendar_service, "cancel", _must_not_cancel)
    h = _handlers()
    result = await h.dispatch("cancel_appointment", {"customer_phone": "01712345678"})
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert result["missing"] == ["phone number"]


@pytest.mark.asyncio
async def test_cancel_proceeds_after_the_phone_is_confirmed(monkeypatch):
    """Positive control: with the phone confirmed, the lookup and cancel are reached."""
    from app.integrations.calendar.tools import SchedulingTools

    looked_up = []

    async def _find(self, customer_phone):
        looked_up.append(customer_phone)
        return None  # no appointment: the tool answers NOT_FOUND, and that is the proof

    monkeypatch.setattr(SchedulingTools, "_find_upcoming", _find)
    h = _handlers()
    await h.read_back_detail("phone", "01712345678")
    await h.confirm_detail("phone", "01712345678")
    result = await h.dispatch("cancel_appointment", {"customer_phone": "01712345678"})
    assert looked_up == ["01712345678"]
    assert result["outcome"] == "NOT_FOUND"


class _FakeSession:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


def _message_handlers():
    h = _handlers()
    h.session = _FakeSession()
    return h


@pytest.mark.asyncio
async def test_take_message_refused_for_unconfirmed_phone_saves_and_texts_nothing(monkeypatch):
    from app.agent import functions as fn

    sent = []

    async def _record_sms(*a, **k):
        sent.append(a)

    monkeypatch.setattr(fn, "send_sms", _record_sms)
    h = _message_handlers()
    h.tenant.notify_sms_number = "+8801800000000"
    result = await h.dispatch(
        "take_message", {"message": "call me back", "customer_phone": "01712345678"}
    )
    assert result["outcome"] == "NEEDS_CONFIRMATION"
    assert sent == []
    assert h.session.commits == 0
    assert getattr(h.call, "intent", None) != "message"


@pytest.mark.asyncio
async def test_take_message_saves_after_phone_confirmed(monkeypatch):
    """Positive control: a confirmed phone lets the message be saved and texted."""
    from app.agent import functions as fn

    sent = []

    async def _record_sms(*a, **k):
        sent.append(a)

    monkeypatch.setattr(fn, "send_sms", _record_sms)
    h = _message_handlers()
    h.tenant.notify_sms_number = "+8801800000000"
    await h.read_back_detail("phone", "01712345678")
    await h.confirm_detail("phone", "01712345678")
    result = await h.dispatch(
        "take_message", {"message": "call me back", "customer_phone": "01712345678"}
    )
    assert result == {"ok": True, "message": "Message saved."}
    assert h.session.commits == 1
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_take_message_without_a_phone_needs_no_confirmation(monkeypatch):
    from app.agent import functions as fn

    async def _noop_sms(*a, **k):
        return None

    monkeypatch.setattr(fn, "send_sms", _noop_sms)
    h = _message_handlers()
    result = await h.dispatch("take_message", {"message": "call me back"})
    assert result == {"ok": True, "message": "Message saved."}
