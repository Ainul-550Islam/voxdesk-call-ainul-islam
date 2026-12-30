"""
P22: booking through the real service with Calendly and Acuity as the connected provider, and the
connection endpoints that set them up.

The provider's HTTP is the only fake. It answers by route (method and path), because the service
may ask for availability more than once and a fixed order of responses would break on that.
"""

from __future__ import annotations

import uuid
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.db.models import Appointment, CalendarIntegration
from app.integrations.calendar import service
from app.integrations.calendar.models import BookingOutcome
from app.integrations.calendar.timezones import resolve_local
from tests.conftest import FakeTransport, auth_headers, make_calendar_integration, make_scheduling_policy
from tests.test_calendar_api import NY, TUESDAY

CALENDLY_EVENT_TYPE = "https://api.calendly.com/event_types/EVT"
CALENDLY_BASE = "https://calendly.test"
ACUITY_BASE = "https://acuity.test/api/v1"


class RoutedTransport(FakeTransport):
    """Answer by (method, path suffix). Unknown routes answer 404, so a missed call is visible."""

    def __init__(self, routes: dict):
        super().__init__()
        self.routes = routes

    def _next(self):
        last = self.requests[-1]
        for (method, suffix), item in self.routes.items():
            if last["method"] == method and last["url"].endswith(suffix):
                return item
        return (404, {"message": f"no route for {last['method']} {last['url']}"})


def ny(day, hour, minute=0):
    """The instant of `hour:minute` on `day` in New York, as UTC."""
    return resolve_local(datetime.combine(day, time(hour, minute)), NY).utc


def ny_local_text(instant) -> str:
    """Acuity's wire format: local wall-clock time with a -0500 style offset."""
    return instant.astimezone(ZoneInfo(NY)).strftime("%Y-%m-%dT%H:%M:%S%z")


@pytest.fixture
async def calendly_tenant(db, tenant_a):
    tenant_a.timezone = NY
    await db.commit()
    await make_scheduling_policy(db, tenant_a)
    await make_calendar_integration(
        db, tenant_a, "calendly",
        credentials={"access_token": "PAT-SECRET-123456"},
        config={"event_type_uri": CALENDLY_EVENT_TYPE, "duration_minutes": 30, "base_url": CALENDLY_BASE},
    )
    return tenant_a


@pytest.fixture
async def acuity_tenant(db, tenant_a):
    tenant_a.timezone = NY
    await db.commit()
    await make_scheduling_policy(db, tenant_a)
    await make_calendar_integration(
        db, tenant_a, "acuity",
        credentials={"user_id": "777", "api_key": "KEY-SECRET"},
        config={"appointment_type_id": 4242, "duration_minutes": 30, "base_url": ACUITY_BASE},
    )
    return tenant_a


def _request(tenant, hour=10):
    return service.BookingRequest(
        tenant_id=tenant.id, start=ny(TUESDAY, hour),
        customer_name="Jane Doe", customer_phone="+15551230000",
        customer_email="jane@example.com",
    )


async def test_calendly_books_through_the_service_and_records_the_scheduled_event(
    db, calendly_tenant, monkeypatch
):
    start_utc = ny(TUESDAY, 10)
    transport = RoutedTransport({
        ("GET", "/event_type_available_times"): (200, {"collection": [
            {"status": "available", "invitees_remaining": 1,
             "start_time": start_utc.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
             "scheduling_url": "https://calendly.com/x"},
        ]}),
        ("POST", "/invitees"): (201, {"resource": {
            "uri": "https://api.calendly.com/scheduled_events/EVT-UUID-1/invitees/I1",
            "event": "https://api.calendly.com/scheduled_events/EVT-UUID-1",
        }}),
    })
    transport.install(monkeypatch)

    result = await service.book(db, calendly_tenant, _request(calendly_tenant), now=ny(TUESDAY, 6))

    assert result.outcome is BookingOutcome.BOOKED, result.message
    booking_call = next(r for r in transport.requests if r["method"] == "POST")
    assert booking_call["json"]["start_time"] == start_utc.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    assert booking_call["json"]["invitee"]["email"] == "jane@example.com"
    assert booking_call["headers"]["Authorization"] == "Bearer PAT-SECRET-123456"

    appointment = await db.get(Appointment, uuid.UUID(result.appointment_id))
    assert appointment.external_event_id == "EVT-UUID-1"


async def test_acuity_books_through_the_service_and_records_the_appointment_id(
    db, acuity_tenant, monkeypatch
):
    start_utc = ny(TUESDAY, 10)
    transport = RoutedTransport({
        ("GET", "/availability/times"): (200, [
            {"time": ny_local_text(start_utc)},
        ]),
        ("POST", "/appointments"): (200, {
            "id": 9001, "datetime": ny_local_text(start_utc), "duration": "30",
        }),
    })
    transport.install(monkeypatch)

    result = await service.book(db, acuity_tenant, _request(acuity_tenant), now=ny(TUESDAY, 6))

    assert result.outcome is BookingOutcome.BOOKED, result.message
    booking_call = next(r for r in transport.requests if r["method"] == "POST")
    assert booking_call["json"]["appointmentTypeID"] == 4242
    assert booking_call["json"]["email"] == "jane@example.com"

    appointment = await db.get(Appointment, uuid.UUID(result.appointment_id))
    assert appointment.external_event_id == "9001"


async def test_a_slot_the_provider_refuses_is_not_recorded_as_booked(db, calendly_tenant, monkeypatch):
    start_utc = ny(TUESDAY, 10)
    RoutedTransport({
        ("GET", "/event_type_available_times"): (200, {"collection": [
            {"status": "available", "invitees_remaining": 1,
             "start_time": start_utc.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
             "scheduling_url": "https://calendly.com/x"},
        ]}),
        ("POST", "/invitees"): (400, {"title": "Invalid Argument",
                                      "message": "This time is no longer available."}),
    }).install(monkeypatch)

    result = await service.book(db, calendly_tenant, _request(calendly_tenant), now=ny(TUESDAY, 6))

    assert result.outcome is not BookingOutcome.BOOKED
    rows = (await db.execute(select(Appointment))).scalars().all()
    assert all(row.external_event_id != "EVT-UUID-1" for row in rows)


# --------------------------------------------------- the connection endpoints ---

async def test_calendly_connection_needs_its_event_type_and_duration(client, db, owner_a, tenant_a):
    headers = await auth_headers(client, owner_a)
    response = await client.put(
        "/api/calendar/integrations/calendly", headers=headers,
        json={"credentials": {"access_token": "t"}, "config": {"duration_minutes": 30}},
    )
    assert response.status_code == 422
    assert "event_type_uri" in response.text


async def test_calendly_connection_refuses_a_plain_http_booking_link(client, db, owner_a, tenant_a):
    headers = await auth_headers(client, owner_a)
    response = await client.put(
        "/api/calendar/integrations/calendly", headers=headers,
        json={
            "credentials": {"access_token": "t"},
            "config": {"event_type_uri": CALENDLY_EVENT_TYPE, "duration_minutes": 30,
                       "booking_url": "http://calendly.com/x"},
        },
    )
    assert response.status_code == 422


async def test_calendly_connection_saves_and_never_echoes_the_token(client, db, owner_a, tenant_a):
    headers = await auth_headers(client, owner_a)
    response = await client.put(
        "/api/calendar/integrations/calendly", headers=headers,
        json={
            "credentials": {"access_token": "PAT-NEVER-ECHO-999"},
            "config": {"event_type_uri": CALENDLY_EVENT_TYPE, "duration_minutes": 30,
                       "booking_url": "https://calendly.com/bright-smile/visit"},
        },
    )
    assert response.status_code == 200, response.text
    assert "PAT-NEVER-ECHO-999" not in response.text


async def test_acuity_connection_needs_its_appointment_type(client, db, owner_a, tenant_a):
    headers = await auth_headers(client, owner_a)
    response = await client.put(
        "/api/calendar/integrations/acuity", headers=headers,
        json={"credentials": {"user_id": "777", "api_key": "k"}, "config": {"duration_minutes": 30}},
    )
    assert response.status_code == 422
    assert "appointment_type_id" in response.text


async def test_acuity_connection_saves_and_never_echoes_the_key(client, db, owner_a, tenant_a):
    headers = await auth_headers(client, owner_a)
    response = await client.put(
        "/api/calendar/integrations/acuity", headers=headers,
        json={
            "credentials": {"user_id": "777", "api_key": "KEY-NEVER-ECHO-999"},
            "config": {"appointment_type_id": 4242, "duration_minutes": 30},
        },
    )
    assert response.status_code == 200, response.text
    assert "KEY-NEVER-ECHO-999" not in response.text
    row = (await db.execute(select(CalendarIntegration))).scalars().first()
    assert row is not None


async def test_the_catalogue_reports_what_each_new_provider_can_do(client, db, owner_a):
    headers = await auth_headers(client, owner_a)
    response = await client.get("/api/calendar/providers", headers=headers)
    catalogue = {p["provider"]: p for p in response.json()["providers"]}
    assert "reschedule" not in catalogue["calendly"]["capabilities"]
    assert "reschedule" in catalogue["acuity"]["capabilities"]
    assert "get_availability" in catalogue["calendly"]["capabilities"]
    assert "booking_url" in catalogue["calendly"]["config_fields"]

