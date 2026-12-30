"""
Calendly adapter (Scheduling API, REST v2). Part 5 / P22.

Contract, each line checked against developer.calendly.com:

* Base ``https://api.calendly.com``, ``Authorization: Bearer <personal access token>``
* Slots:  ``GET  /event_type_available_times?event_type=<uri>&start_time=&end_time=``
          window at most 31 days per request. Response ``{"collection": [...]}``;
          by default only entries with ``status == "available"`` are returned.
* Book:   ``POST /invitees``  body ``{event_type, start_time (UTC), invitee: {email, name, timezone}}``
          needs scope ``scheduled_events:write``. Response ``{"resource": {uri, event, cancel_url,
          reschedule_url, ...}}``. ``event`` is the scheduled-event URI; its last path segment
          is the event UUID used everywhere else.
* Cancel: ``POST /scheduled_events/{uuid}/cancellation``  body ``{"reason": ...}``.
          An already-cancelled event answers 403 "Event is already canceled".
* Health: ``GET /users/me``

**What is not declared, and why.**

* ``RESCHEDULE``: Calendly has no reschedule endpoint. Its reschedule is a link the invitee
  opens (``reschedule_url``), so this adapter does not pretend to reschedule.
* ``GET_EVENT`` / ``FIND_EVENT_BY_KEY``: the invitee resource has no field we can write our
  idempotency key into, so a timed-out create cannot be looked up by key. The service's
  database slot lock is the defence for this provider, the same as for Cal.com.
* ``FREE_BUSY`` and ``UPDATE_EVENT``: not used by this integration.

The event duration is not in the availability response, so the owner states it in
``config.duration_minutes``. Guessing it would put a wrong end time on every booking.
"""
from __future__ import annotations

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

BASE_URL = "https://api.calendly.com"
#: The availability endpoint accepts at most 31 days per request.
MAX_WINDOW_DAYS = 31
EVENT_TYPE_PREFIX = "https://api.calendly.com/event_types/"


class CalendlyProvider(CalendarProvider):
    name = "calendly"
    capabilities = frozenset({
        CalendarCapability.GET_AVAILABILITY,
        CalendarCapability.CREATE_EVENT,
        CalendarCapability.CANCEL_EVENT,
        CalendarCapability.HEALTH_CHECK,
    })

    # ------------------------------------------------------------- plumbing ---

    @property
    def _token(self) -> str:
        token = (self.context.credentials or {}).get("access_token") or ""
        if not token:
            raise CalendarConfigurationError(
                "Calendly personal access token is not configured", provider=self.name
            )
        return token

    @property
    def _event_type_uri(self) -> str:
        uri = (self.context.config or {}).get("event_type_uri") or ""
        if not uri:
            raise CalendarConfigurationError(
                "Calendly requires config.event_type_uri (https://api.calendly.com/event_types/...)",
                provider=self.name,
            )
        if not str(uri).startswith(EVENT_TYPE_PREFIX):
            raise CalendarConfigurationError(
                "Calendly config.event_type_uri must be an api.calendly.com event type URI",
                provider=self.name,
            )
        return str(uri)

    @property
    def _duration(self) -> timedelta:
        raw = (self.context.config or {}).get("duration_minutes")
        try:
            minutes = int(raw)
        except (TypeError, ValueError):
            raise CalendarConfigurationError(
                "Calendly requires config.duration_minutes (the event type's length)",
                provider=self.name,
            )
        if minutes <= 0:
            raise CalendarConfigurationError(
                "Calendly config.duration_minutes must be positive", provider=self.name
            )
        return timedelta(minutes=minutes)

    def _base(self) -> str:
        # SSRF guard: this URL receives the bearer token.
        base = (self.context.config or {}).get("base_url") or BASE_URL
        try:
            validate_outbound_url(base, require_https=True)
        except OutboundUrlError as exc:
            raise CalendarConfigurationError(str(exc), provider=self.name)
        return base

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        headers["Authorization"] = f"Bearer {self._token}"
        return headers

    # ----------------------------------------------------------- operations ---

    async def get_slots(
        self, window: TimeWindow, *, timezone_name: str = "UTC"
    ) -> list[AvailabilitySlot]:
        """
        Bookable slots for the configured event type.

        A window longer than 31 days is split into consecutive requests rather than
        refused, so a caller asking for a quarter gets a complete answer.
        """
        slots: list[AvailabilitySlot] = []
        cursor = window.start.astimezone(UTC)
        end = window.end.astimezone(UTC)
        step = timedelta(days=MAX_WINDOW_DAYS)
        while cursor < end:
            chunk_end = min(cursor + step, end)
            _, raw = await self.request(
                "GET", f"{self._base()}/event_type_available_times",
                params={
                    "event_type": self._event_type_uri,
                    "start_time": _utc_iso(cursor),
                    "end_time": _utc_iso(chunk_end),
                },
            )
            collection = (raw or {}).get("collection") if isinstance(raw, dict) else None
            for entry in collection or []:
                if not isinstance(entry, dict) or entry.get("status") != "available":
                    continue
                start = _parse_dt(entry.get("start_time"))
                slots.append(AvailabilitySlot(
                    start=start,
                    end=start + self._duration,
                    timezone=timezone_name,
                    provider=self.name,
                    calendar_reference=self._event_type_uri,
                ))
            cursor = chunk_end
        return slots

    async def create_event(self, request: EventRequest) -> CalendarEvent:
        attendee = request.attendee
        if not attendee.email:
            raise CalendarValidationError(
                "Calendly requires an invitee email address to book", provider=self.name
            )
        invitee: dict[str, Any] = {
            "email": attendee.email,
            "timezone": request.timezone,
        }
        if attendee.name:  # the caller's name only; never a phone number standing in for a name
            invitee["name"] = attendee.name

        body = {
            "event_type": self._event_type_uri,
            "start_time": _utc_iso(request.start.astimezone(UTC)),
            "invitee": invitee,
        }
        try:
            _, raw = await self.request(
                "POST", f"{self._base()}/invitees", json_body=body
            )
        except CalendarValidationError as exc:
            if _looks_like_conflict(str(exc)):
                raise CalendarConflictError(
                    "that time is no longer available", provider=self.name
                ) from exc
            raise

        resource = (raw or {}).get("resource") if isinstance(raw, dict) else None
        if not isinstance(resource, dict) or not resource.get("event"):
            raise CalendarError(
                "Calendly accepted the booking but returned no scheduled event", provider=self.name
            )
        event_uuid = str(resource["event"]).rstrip("/").rsplit("/", 1)[-1]
        start = request.start.astimezone(UTC)
        return CalendarEvent(
            external_id=event_uuid,
            start=start,
            end=start + self._duration,
            title=request.title,
            status="confirmed",
            calendar_reference=self._event_type_uri,
            raw_reference={
                "invitee_uri": resource.get("uri"),
                "cancel_url": resource.get("cancel_url"),
            },
        )

    async def find_event_by_key(self, idempotency_key: str, window: TimeWindow) -> CalendarEvent | None:
        """
        Explicitly refuse reconciliation. Neither provider stores the key on the booking, so a
        search by key cannot prove absence. Raising (rather than inheriting the silent ``None``
        default) makes the service re-raise the original timeout and leave the booking
        unconfirmed for a person. ``None`` would read as "definitely absent".
        """
        raise CalendarUnsupportedError(
            "Calendly cannot be searched by idempotency key; an ambiguous create is left for a person to check"
        )

    async def cancel_event(
        self, external_id: str, *, reason: str = "", calendar_reference: str | None = None
    ) -> None:
        try:
            await self.request(
                "POST", f"{self._base()}/scheduled_events/{external_id}/cancellation",
                json_body={"reason": reason or "Cancelled by VoxDesk"},
            )
        except CalendarNotFoundError:
            return                                   # already gone; idempotent
        except CalendarError as exc:
            # Calendly answers "Event is already canceled" with 403. The end state we
            # want already holds, so repeating the cancel is not an error.
            detail = (exc.provider_detail or "").lower()
            if "already canceled" in detail or "already cancelled" in detail:
                return
            raise

    async def health_check(self) -> HealthResult:
        async def probe():
            await self.request("GET", f"{self._base()}/users/me")

        return await self._timed_health_check(probe)


# ----------------------------------------------------------------- helpers ---

def _utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_dt(value: Any) -> datetime:
    if not value:
        raise CalendarError("Calendly returned a slot with no start time", provider="calendly")
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise CalendarError("Calendly returned an unparseable timestamp", provider="calendly")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _looks_like_conflict(message: str) -> bool:
    lowered = message.lower()
    return any(
        marker in lowered
        for marker in ("no longer available", "not available", "no longer")
    )
