"""
Acuity Scheduling adapter (API v1). Part 5 / P22.

Contract, each line checked against developers.acuityscheduling.com:

* Base ``https://acuityscheduling.com/api/v1``, HTTP Basic: user ID as the username,
  API key as the password.
* Slots:      ``GET /availability/times?date=YYYY-MM-DD&appointmentTypeID=&calendarID=&timezone=``
              returns ``[{"time": "2016-02-04T13:00:00-0800"}, ...]`` for one date only. The
              adapter asks one request per day in the window, capped at 14 days.
* Book:       ``POST /appointments``  body ``{datetime, appointmentTypeID, firstName, lastName,
              email, calendarID?, timezone?}``. Response is the appointment (``id``,
              ``datetime``, ``duration`` in minutes).
* Cancel:     ``PUT /appointments/{id}/cancel``  body ``{cancelNote}``
* Reschedule: ``PUT /appointments/{id}/reschedule``  body ``{datetime}``, which Acuity does
              support directly. Unlike Calendly, it is declared.
* Health:     ``GET /appointment-types``

**Not declared.** ``GET_EVENT`` and ``FIND_EVENT_BY_KEY``. Acuity has no field for an
idempotency key on an appointment, so a timed-out create cannot be looked up by key, and the
service's database slot lock is the defence here, as it is for Cal.com and Calendly.

The appointment length is not in the availability response, so the owner states it in
``config.duration_minutes``.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta
from typing import Any

from app.core.ssrf import OutboundUrlError, validate_outbound_url
from app.integrations.calendar.base import CalendarCapability, CalendarProvider
from app.integrations.calendar.errors import (
    CalendarConfigurationError,
    CalendarConflictError,
    CalendarError,
    CalendarNotFoundError,
    CalendarUnsupportedError,
    CalendarValidationError,
)
from app.integrations.calendar.models import (
    AvailabilitySlot,
    CalendarEvent,
    EventRequest,
    HealthResult,
    TimeWindow,
)
from app.integrations.calendar.timezones import UTC

BASE_URL = "https://acuityscheduling.com/api/v1"
#: One availability request per day, so keep the fan-out bounded.
MAX_WINDOW_DAYS = 14


class AcuityProvider(CalendarProvider):
    name = "acuity"
    capabilities = frozenset({
        CalendarCapability.GET_AVAILABILITY,
        CalendarCapability.CREATE_EVENT,
        CalendarCapability.CANCEL_EVENT,
        CalendarCapability.RESCHEDULE,
        CalendarCapability.HEALTH_CHECK,
    })

    # ------------------------------------------------------------- plumbing ---

    @property
    def _appointment_type_id(self) -> int:
        raw = (self.context.config or {}).get("appointment_type_id")
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise CalendarConfigurationError(
                "Acuity requires config.appointment_type_id (an integer)", provider=self.name
            )

    @property
    def _calendar_id(self) -> int | None:
        raw = (self.context.config or {}).get("calendar_id")
        if raw in (None, ""):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise CalendarConfigurationError(
                "Acuity config.calendar_id must be an integer", provider=self.name
            )

    @property
    def _duration(self) -> timedelta:
        raw = (self.context.config or {}).get("duration_minutes")
        try:
            minutes = int(raw)
        except (TypeError, ValueError):
            raise CalendarConfigurationError(
                "Acuity requires config.duration_minutes (the appointment type's length)",
                provider=self.name,
            )
        if minutes <= 0:
            raise CalendarConfigurationError(
                "Acuity config.duration_minutes must be positive", provider=self.name
            )
        return timedelta(minutes=minutes)

    def _base(self) -> str:
        # SSRF guard: this URL receives the Basic-auth credentials.
        base = (self.context.config or {}).get("base_url") or BASE_URL
        try:
            validate_outbound_url(base, require_https=True)
        except OutboundUrlError as exc:
            raise CalendarConfigurationError(str(exc), provider=self.name)
        return base

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        user_id = (self.context.credentials or {}).get("user_id") or ""
        api_key = (self.context.credentials or {}).get("api_key") or ""
        if not user_id or not api_key:
            raise CalendarConfigurationError(
                "Acuity user ID and API key are both required", provider=self.name
            )
        token = base64.b64encode(f"{user_id}:{api_key}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
        return headers

    # ----------------------------------------------------------- operations ---

    async def get_slots(
        self, window: TimeWindow, *, timezone_name: str = "UTC"
    ) -> list[AvailabilitySlot]:
        start_local = window.start.astimezone(UTC)
        end_local = window.end.astimezone(UTC)
        if (end_local - start_local) > timedelta(days=MAX_WINDOW_DAYS):
            raise CalendarValidationError(
                f"Acuity availability is read at most {MAX_WINDOW_DAYS} days at a time",
                provider=self.name,
            )

        slots: list[AvailabilitySlot] = []
        day = start_local.date()
        last = end_local.date()
        while day <= last:
            params: dict[str, Any] = {
                "date": day.isoformat(),
                "appointmentTypeID": self._appointment_type_id,
                "timezone": timezone_name,
            }
            if self._calendar_id is not None:
                params["calendarID"] = self._calendar_id
            _, raw = await self.request(
                "GET", f"{self._base()}/availability/times", params=params,
            )
            for entry in raw or []:
                if not isinstance(entry, dict):
                    continue
                start = _parse_dt(entry.get("time"))
                if not (start_local <= start < end_local):
                    continue
                slots.append(AvailabilitySlot(
                    start=start,
                    end=start + self._duration,
                    timezone=timezone_name,
                    provider=self.name,
                    calendar_reference=str(self._appointment_type_id),
                ))
            day = day + timedelta(days=1)
        return slots

    async def create_event(self, request: EventRequest) -> CalendarEvent:
        attendee = request.attendee
        if not attendee.email:
            raise CalendarValidationError(
                "Acuity requires a client email address to book", provider=self.name
            )
        first, _, last = (attendee.name or "Caller").partition(" ")  # the name only, never a phone
        body: dict[str, Any] = {
            "datetime": request.start.isoformat(),
            "appointmentTypeID": self._appointment_type_id,
            "firstName": first or "Caller",
            "lastName": last or "-",
            "email": attendee.email,
            "timezone": request.timezone,
        }
        if attendee.phone:
            body["phone"] = attendee.phone
        if self._calendar_id is not None:
            body["calendarID"] = self._calendar_id

        try:
            _, raw = await self.request(
                "POST", f"{self._base()}/appointments", json_body=body
            )
        except CalendarValidationError as exc:
            if _looks_like_conflict(str(exc)):
                raise CalendarConflictError(
                    "that time is no longer available", provider=self.name
                ) from exc
            raise
        return self._to_event(raw, title=request.title)

    async def reschedule(
        self, external_id: str, new_start: datetime, *, reason: str = ""
    ) -> CalendarEvent:
        try:
            _, raw = await self.request(
                "PUT", f"{self._base()}/appointments/{external_id}/reschedule",
                json_body={"datetime": new_start.isoformat()},
            )
        except CalendarValidationError as exc:
            if _looks_like_conflict(str(exc)):
                raise CalendarConflictError(
                    "that time is no longer available", provider=self.name
                ) from exc
            raise
        return self._to_event(raw, title="")

    async def find_event_by_key(self, idempotency_key: str, window: TimeWindow) -> CalendarEvent | None:
        """
        Explicitly refuse reconciliation. Neither provider stores the key on the booking, so a
        search by key cannot prove absence. Raising (rather than inheriting the silent ``None``
        default) makes the service re-raise the original timeout and leave the booking
        unconfirmed for a person. ``None`` would read as "definitely absent".
        """
        raise CalendarUnsupportedError(
            "Acuity cannot be searched by idempotency key; an ambiguous create is left for a person to check"
        )

    async def cancel_event(
        self, external_id: str, *, reason: str = "", calendar_reference: str | None = None
    ) -> None:
        try:
            await self.request(
                "PUT", f"{self._base()}/appointments/{external_id}/cancel",
                json_body={"cancelNote": reason or "Cancelled by VoxDesk"},
            )
        except CalendarNotFoundError:
            return                                   # already gone; idempotent

    async def health_check(self) -> HealthResult:
        async def probe():
            await self.request("GET", f"{self._base()}/appointment-types")

        return await self._timed_health_check(probe)

    # --------------------------------------------------------------- mapping ---

    def _to_event(self, raw: Any, *, title: str) -> CalendarEvent:
        if not isinstance(raw, dict) or raw.get("id") in (None, ""):
            raise CalendarError(
                "Acuity accepted the appointment but returned no id", provider=self.name
            )
        start = _parse_dt(raw.get("datetime"))
        minutes = raw.get("duration")
        length = timedelta(minutes=int(minutes)) if str(minutes or "").isdigit() else self._duration
        return CalendarEvent(
            external_id=str(raw["id"]),
            start=start,
            end=start + length,
            title=title,
            status="confirmed",
            calendar_reference=str(self._appointment_type_id),
            raw_reference={"calendar_id": raw.get("calendarID")},
        )


# ----------------------------------------------------------------- helpers ---

def _parse_dt(value: Any) -> datetime:
    if not value:
        raise CalendarError("Acuity returned a timestamp that is missing", provider="acuity")
    text = str(value).strip()
    # Acuity writes offsets as -0800; ISO 8601 with a colon is the form Python reads everywhere.
    if len(text) >= 5 and text[-5] in "+-" and text[-3] != ":":
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise CalendarError("Acuity returned an unparseable timestamp", provider="acuity")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _looks_like_conflict(message: str) -> bool:
    lowered = message.lower()
    return "not an available time slot" in lowered or "no_available_calendar" in lowered or "not_available" in lowered
