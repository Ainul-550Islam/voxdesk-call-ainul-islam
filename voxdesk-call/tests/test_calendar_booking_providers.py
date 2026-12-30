"""
P22: Calendly and Acuity adapters, tested at the HTTP layer with FakeTransport.

Each test asserts on the request the adapter actually sent (method, path, body, auth) and on the
response it actually parsed. The fake answers only the scripted responses, so nothing reaches the
network.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta

import pytest

from app.integrations.calendar.base import CalendarCapability, CalendarContext
from app.integrations.calendar.errors import (
    CalendarConfigurationError,
    CalendarConflictError,
    CalendarError,
    CalendarValidationError,
)
from app.integrations.calendar.models import Attendee, EventRequest, TimeWindow
from app.integrations.calendar.providers.acuity import AcuityProvider, _parse_dt
from app.integrations.calendar.providers.calendly import CalendlyProvider
from app.integrations.calendar.timezones import UTC
from tests.conftest import FakeTransport

EVENT_TYPE = "https://api.calendly.com/event_types/EVT123"


def ctx(credentials, **config):
    return CalendarContext(
        tenant_id="t-1", credentials=credentials, config=config,
        timezone="Asia/Dhaka", timeout_seconds=5.0,
    )


def calendly(**config):
    settings = {
        "event_type_uri": EVENT_TYPE,
        "duration_minutes": 30,
        "base_url": "https://calendly.test",
    }
    settings.update(config)
    return CalendlyProvider(ctx({"access_token": "PAT-SECRET-123456"}, **settings))


def acuity(**config):
    settings = {
        "appointment_type_id": 4242,
        "duration_minutes": 45,
        "base_url": "https://acuity.test/api/v1",
    }
    settings.update(config)
    return AcuityProvider(ctx({"user_id": "777", "api_key": "KEY-SECRET"}, **settings))


def request_for(start: datetime, **over) -> EventRequest:
    base = dict(
        title="Consultation",
        start=start,
        end=start + timedelta(minutes=30),
        timezone="Asia/Dhaka",
        attendee=Attendee(name="Rahim Uddin", email="rahim@example.com", phone="+8801712345678"),
    )
    base.update(over)
    return EventRequest(**base)


DHAKA_10AM = datetime(2027, 1, 10, 10, 0, tzinfo=UTC) - timedelta(hours=6)  # 04:00 UTC == 10:00 Dhaka


# =========================================================== Calendly ===

class TestCalendlyCapabilities:
    def test_reschedule_is_not_claimed_because_calendly_has_no_endpoint(self):
        """Calendly reschedules through a link the invitee opens. Declaring RESCHEDULE would be inventing one."""
        assert not calendly().supports(CalendarCapability.RESCHEDULE)

    def test_the_declared_operations_are_the_documented_ones(self):
        provider = calendly()
        for cap in (
            CalendarCapability.GET_AVAILABILITY,
            CalendarCapability.CREATE_EVENT,
            CalendarCapability.CANCEL_EVENT,
            CalendarCapability.HEALTH_CHECK,
        ):
            assert provider.supports(cap), cap
        assert not provider.supports(CalendarCapability.GET_EVENT)
        assert not provider.supports(CalendarCapability.FREE_BUSY)


class TestCalendlyConfiguration:
    async def test_a_missing_event_type_is_a_configuration_error_before_any_request(self, monkeypatch):
        transport = FakeTransport((200, {}))
        transport.install(monkeypatch)
        provider = CalendlyProvider(ctx({"access_token": "t"}, duration_minutes=30, base_url="https://calendly.test"))
        with pytest.raises(CalendarConfigurationError):
            await provider.get_slots(TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(days=1)))
        assert transport.requests == []

    def test_an_event_type_from_another_host_is_refused(self):
        provider = calendly(event_type_uri="https://evil.example/event_types/X")
        with pytest.raises(CalendarConfigurationError):
            provider._event_type_uri

    def test_the_duration_must_be_stated_because_calendly_does_not_return_it(self):
        provider = calendly(duration_minutes=None)
        with pytest.raises(CalendarConfigurationError):
            provider._duration

    def test_a_plain_http_base_url_is_refused_before_the_token_is_sent(self):
        provider = calendly(base_url="http://calendly.test")
        with pytest.raises(CalendarConfigurationError):
            provider._base()

    def test_a_loopback_base_url_is_refused(self):
        provider = calendly(base_url="https://127.0.0.1")
        with pytest.raises(CalendarConfigurationError):
            provider._base()


class TestCalendlySlots:
    async def test_only_available_slots_are_kept_and_each_gets_the_stated_length(self, monkeypatch):
        FakeTransport((200, {"collection": [
            {"status": "available", "invitees_remaining": 1,
             "start_time": "2027-01-10T04:00:00.000000Z", "scheduling_url": "https://x"},
            {"status": "unavailable", "invitees_remaining": 0,
             "start_time": "2027-01-10T05:00:00.000000Z", "scheduling_url": "https://x"},
            {"status": "available", "invitees_remaining": 1,
             "start_time": "2027-01-10T06:30:00.000000Z", "scheduling_url": "https://x"},
        ]})).install(monkeypatch)

        slots = await calendly().get_slots(
            TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(days=1)),
            timezone_name="Asia/Dhaka",
        )
        assert [s.start for s in slots] == [
            datetime(2027, 1, 10, 4, 0, tzinfo=UTC),
            datetime(2027, 1, 10, 6, 30, tzinfo=UTC),
        ]
        assert all(s.end - s.start == timedelta(minutes=30) for s in slots)

    async def test_the_request_names_the_event_type_and_uses_the_bearer_token(self, monkeypatch):
        transport = FakeTransport((200, {"collection": []}))
        transport.install(monkeypatch)
        await calendly().get_slots(TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(days=1)))
        sent = transport.requests[0]
        assert sent["method"] == "GET"
        assert sent["url"] == "https://calendly.test/event_type_available_times"
        assert sent["params"]["event_type"] == EVENT_TYPE
        assert sent["params"]["start_time"].endswith("Z")
        assert sent["headers"]["Authorization"] == "Bearer PAT-SECRET-123456"

    async def test_a_window_longer_than_31_days_is_split_not_refused(self, monkeypatch):
        transport = FakeTransport((200, {"collection": []}))
        transport.install(monkeypatch)
        await calendly().get_slots(TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(days=40)))
        assert len(transport.requests) == 2
        first, second = transport.requests
        assert first["params"]["end_time"] == second["params"]["start_time"]


class TestCalendlyBooking:
    async def test_the_booking_body_is_the_documented_shape_in_utc(self, monkeypatch):
        transport = FakeTransport((201, {"resource": {
            "uri": "https://api.calendly.com/scheduled_events/EV1/invitees/INV1",
            "event": "https://api.calendly.com/scheduled_events/EV1",
            "cancel_url": "https://calendly.com/cancellations/INV1",
        }}))
        transport.install(monkeypatch)
        event = await calendly().create_event(request_for(DHAKA_10AM))

        sent = transport.requests[0]
        assert sent["method"] == "POST"
        assert sent["url"] == "https://calendly.test/invitees"
        assert sent["json"]["event_type"] == EVENT_TYPE
        assert sent["json"]["start_time"] == "2027-01-10T04:00:00.000000Z"
        assert sent["json"]["invitee"]["email"] == "rahim@example.com"
        assert sent["json"]["invitee"]["timezone"] == "Asia/Dhaka"
        assert event.external_id == "EV1"
        assert event.status == "confirmed"

    async def test_no_email_is_refused_without_calling_calendly(self, monkeypatch):
        transport = FakeTransport((201, {}))
        transport.install(monkeypatch)
        req = request_for(DHAKA_10AM, attendee=Attendee(name="Rahim", email=None))
        with pytest.raises(CalendarValidationError):
            await calendly().create_event(req)
        assert transport.requests == []

    async def test_a_201_without_a_scheduled_event_is_an_error_not_a_booking(self, monkeypatch):
        FakeTransport((201, {"resource": {"uri": "x"}})).install(monkeypatch)
        with pytest.raises(CalendarError):
            await calendly().create_event(request_for(DHAKA_10AM))

    async def test_a_slot_taken_by_someone_else_is_a_conflict_the_agent_can_offer_another_time_for(self, monkeypatch):
        FakeTransport((400, {"title": "Invalid Argument",
                             "message": "This time is no longer available."})).install(monkeypatch)
        with pytest.raises(CalendarConflictError):
            await calendly().create_event(request_for(DHAKA_10AM))


class TestCalendlyCancel:
    async def test_cancel_posts_the_reason_to_the_event_uuid(self, monkeypatch):
        transport = FakeTransport((201, {"resource": {"canceled_by": "x"}}))
        transport.install(monkeypatch)
        await calendly().cancel_event("EV1", reason="Caller asked")
        sent = transport.requests[0]
        assert sent["method"] == "POST"
        assert sent["url"] == "https://calendly.test/scheduled_events/EV1/cancellation"
        assert sent["json"] == {"reason": "Caller asked"}

    async def test_cancelling_twice_is_not_an_error(self, monkeypatch):
        FakeTransport((403, {"title": "Permission Denied",
                             "message": "Event is already canceled"})).install(monkeypatch)
        await calendly().cancel_event("EV1", reason="again")  # must not raise

    async def test_a_real_refusal_is_not_swallowed(self, monkeypatch):
        FakeTransport((403, {"title": "Permission Denied",
                             "message": "You are not allowed to cancel this event"})).install(monkeypatch)
        with pytest.raises(CalendarError):
            await calendly().cancel_event("EV1", reason="x")


class TestCalendlyHealth:
    async def test_a_working_token_reports_connected(self, monkeypatch):
        FakeTransport((200, {"resource": {"uri": "u"}})).install(monkeypatch)
        result = await calendly().health_check()
        assert result.connected is True

    async def test_a_rejected_token_reports_not_connected_without_raising(self, monkeypatch):
        FakeTransport((401, {"title": "Unauthenticated",
                             "message": "The access token is invalid"})).install(monkeypatch)
        result = await calendly().health_check()
        assert result.connected is False


# ============================================================= Acuity ===

class TestAcuityCapabilities:
    def test_reschedule_is_declared_because_acuity_has_the_endpoint(self):
        provider = acuity()
        assert provider.supports(CalendarCapability.RESCHEDULE)
        assert provider.supports(CalendarCapability.CANCEL_EVENT)
        assert not provider.supports(CalendarCapability.GET_EVENT)


class TestAcuityAuthAndConfig:
    async def test_basic_auth_is_user_id_colon_key(self, monkeypatch):
        transport = FakeTransport((200, []))
        transport.install(monkeypatch)
        await acuity().get_slots(TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(hours=2)))
        expected = "Basic " + base64.b64encode(b"777:KEY-SECRET").decode()
        assert transport.requests[0]["headers"]["Authorization"] == expected

    def test_both_user_id_and_key_are_required(self):
        provider = AcuityProvider(ctx({"user_id": "777"}, appointment_type_id=1, duration_minutes=30))
        with pytest.raises(CalendarConfigurationError):
            provider._headers()

    def test_the_appointment_type_must_be_an_integer(self):
        with pytest.raises(CalendarConfigurationError):
            acuity(appointment_type_id="not-a-number")._appointment_type_id

    def test_plain_http_is_refused(self):
        with pytest.raises(CalendarConfigurationError):
            acuity(base_url="http://acuity.test")._base()


class TestAcuitySlots:
    async def test_one_request_per_day_and_offsets_without_a_colon_are_read(self, monkeypatch):
        transport = FakeTransport((200, [{"time": "2027-01-10T10:00:00+0600"},
                                         {"time": "2027-01-10T11:00:00+0600"}]),
                                  (200, [{"time": "2027-01-11T10:00:00+0600"}]),
                                  (200, []))
        transport.install(monkeypatch)
        slots = await acuity().get_slots(
            TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(days=2)),
            timezone_name="Asia/Dhaka",
        )
        dates = [r["params"]["date"] for r in transport.requests]
        assert dates == ["2027-01-10", "2027-01-11", "2027-01-12"]
        assert len(slots) == 3
        assert slots[0].start == datetime(2027, 1, 10, 4, 0, tzinfo=UTC)
        assert all(s.end - s.start == timedelta(minutes=45) for s in slots)

    async def test_a_window_longer_than_14_days_is_refused_without_requests(self, monkeypatch):
        transport = FakeTransport((200, []))
        transport.install(monkeypatch)
        with pytest.raises(CalendarValidationError):
            await acuity().get_slots(TimeWindow(start=DHAKA_10AM, end=DHAKA_10AM + timedelta(days=20)))
        assert transport.requests == []

    def test_parse_reads_both_acuity_and_iso_offsets(self):
        assert _parse_dt("2016-02-04T13:00:00-0800") == datetime(2016, 2, 4, 21, 0, tzinfo=UTC)
        assert _parse_dt("2016-02-04T13:00:00-08:00") == datetime(2016, 2, 4, 21, 0, tzinfo=UTC)


class TestAcuityBooking:
    async def test_the_appointment_body_carries_the_type_name_email_and_time(self, monkeypatch):
        transport = FakeTransport((200, {"id": 9001, "datetime": "2027-01-10T10:00:00+0600",
                                         "duration": "45", "calendarID": 3}))
        transport.install(monkeypatch)
        event = await acuity().create_event(request_for(DHAKA_10AM))

        sent = transport.requests[0]
        assert sent["method"] == "POST"
        assert sent["url"] == "https://acuity.test/api/v1/appointments"
        body = sent["json"]
        assert body["appointmentTypeID"] == 4242
        assert body["firstName"] == "Rahim" and body["lastName"] == "Uddin"
        assert body["email"] == "rahim@example.com"
        # The offset travels with the instant: the same moment as 10:00 in Dhaka.
        assert datetime.fromisoformat(body["datetime"]) == DHAKA_10AM
        assert event.external_id == "9001"
        assert event.end - event.start == timedelta(minutes=45)

    async def test_a_slot_no_longer_free_is_a_conflict(self, monkeypatch):
        FakeTransport((400, {"error": "not_available",
                             "message": "The time \"2027-01-10T10:00:00+0600\" is not an available time slot."})
                      ).install(monkeypatch)
        with pytest.raises(CalendarConflictError):
            await acuity().create_event(request_for(DHAKA_10AM))

    async def test_an_appointment_without_an_id_is_an_error_not_a_booking(self, monkeypatch):
        FakeTransport((200, {"datetime": "2027-01-10T10:00:00+0600"})).install(monkeypatch)
        with pytest.raises(CalendarError):
            await acuity().create_event(request_for(DHAKA_10AM))


class TestAcuityRescheduleAndCancel:
    async def test_reschedule_puts_the_new_datetime(self, monkeypatch):
        transport = FakeTransport((200, {"id": 9001, "datetime": "2027-01-10T12:00:00+0600",
                                         "duration": "45"}))
        transport.install(monkeypatch)
        event = await acuity().reschedule("9001", DHAKA_10AM + timedelta(hours=2))
        sent = transport.requests[0]
        assert sent["method"] == "PUT"
        assert sent["url"] == "https://acuity.test/api/v1/appointments/9001/reschedule"
        assert "datetime" in sent["json"]
        assert event.external_id == "9001"

    async def test_cancel_puts_the_note(self, monkeypatch):
        transport = FakeTransport((200, {"id": 9001}))
        transport.install(monkeypatch)
        await acuity().cancel_event("9001", reason="Caller asked")
        sent = transport.requests[0]
        assert sent["method"] == "PUT"
        assert sent["url"] == "https://acuity.test/api/v1/appointments/9001/cancel"
        assert sent["json"] == {"cancelNote": "Caller asked"}

    async def test_cancelling_an_appointment_that_is_gone_is_not_an_error(self, monkeypatch):
        FakeTransport((404, {"status_code": 404, "message": "not found"})).install(monkeypatch)
        await acuity().cancel_event("9001", reason="again")  # must not raise


class TestAcuityHealth:
    async def test_the_probe_is_the_appointment_types_list(self, monkeypatch):
        transport = FakeTransport((200, []))
        transport.install(monkeypatch)
        result = await acuity().health_check()
        assert transport.requests[0]["url"] == "https://acuity.test/api/v1/appointment-types"
        assert result.connected is True
