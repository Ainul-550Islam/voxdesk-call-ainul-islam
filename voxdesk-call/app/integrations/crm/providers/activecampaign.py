"""ActiveCampaign adapter (CRM v3, ``/api/3``).

Contract, per ActiveCampaign's published v3 API:

* Every account has its own API base, of the form
  ``https://<account>.api-<region>.com/api/3``. It is **tenant configuration**
  (``config["base_url"]``), never guessed from the account name — the region
  is not derivable and a wrong guess produces a DNS error that reads like an
  outage.
* Authentication is the ``Api-Token`` header. It is not a bearer token, and a
  ``Authorization: Bearer`` header is silently ignored by ActiveCampaign — the
  classic "it authenticates in curl, 403s in the app" bug.
* ``POST /contact/sync`` is the documented create-or-update call. It matches on
  email, and on email only, so a voice-first contact with a phone number and no
  email would be duplicated on every call. The adapter therefore looks the
  contact up first when there is no email (see :meth:`_find_contact`), which is
  the common path for this product rather than an edge case.
* A note is ``POST /notes`` with ``relid`` + ``reltype: "Contact"``. A tag needs
  the tag id first (``POST /tags``), then a ``contactTags`` row — two calls, and
  the second one is required for the tag to appear on the contact.
* ``GET /users/me`` is the cheap authenticated read the health check uses.

Declared capabilities are deliberately narrow. ActiveCampaign has no generic
"activity" object (a call outcome becomes a note), no calendar, and custom
field values need a field id discovered per account — so those three are not
claimed, and the service layer treats them as "nothing to do here" instead of
creating a permanent failure.
"""
from __future__ import annotations

from typing import Any

from app.core.ssrf import OutboundUrlError, validate_outbound_url
from app.integrations.crm.base import Capability, CrmProvider
from app.integrations.crm.errors import (
    CrmConfigurationError,
    CrmError,
    CrmValidationError,
)
from app.integrations.crm.models import (
    CrmResult,
    HealthResult,
    NormalizedActivity,
    NormalizedContact,
)

#: Only used when a tenant has not stored its account URL. It is the documented
#: US-hosted default; EU/AU accounts must set ``base_url``.
DEFAULT_BASE_URL = "https://account.api-us1.com/api/3"

#: ActiveCampaign's per-contact note relation type. ``Deal`` and ``Customer``
#: exist too; a call is about a contact.
REL_CONTACT = "Contact"


class ActiveCampaignProvider(CrmProvider):
    name = "activecampaign"
    capabilities = frozenset(
        {
            Capability.UPSERT_CONTACT,
            Capability.CREATE_CONTACT,
            Capability.UPDATE_CONTACT,
            Capability.GET_CONTACT,
            Capability.CREATE_NOTE,
            Capability.ADD_TAG,
            Capability.HEALTH_CHECK,
        }
    )
    # Deliberately absent: CREATE_ACTIVITY (no generic activity object),
    # ADD_CUSTOM_FIELDS (needs per-account field ids), CREATE_APPOINTMENT /
    # CANCEL_APPOINTMENT (ActiveCampaign has no calendar API).

    # ------------------------------------------------------------- plumbing ---

    @property
    def _token(self) -> str:
        token = (self.context.credentials or {}).get("api_token") or ""
        if not token:
            token = (self.context.credentials or {}).get("access_token") or ""
        if not token:
            raise CrmConfigurationError(
                "ActiveCampaign api_token is not configured", provider=self.name
            )
        return token

    def _base(self) -> str:
        base = ((self.context.config or {}).get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        try:
            # The Api-Token travels with every request, so the destination has
            # to pass the same SSRF guard the other adapters use.
            validate_outbound_url(base, require_https=True)
        except OutboundUrlError as exc:
            raise CrmConfigurationError(str(exc), provider=self.name) from exc
        return base

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        headers["Api-Token"] = self._token
        headers["Accept"] = "application/json"
        return headers

    # -------------------------------------------------------------- mapping ---

    def contact_payload(self, contact: NormalizedContact) -> dict[str, Any]:
        """VoxDesk contact -> ActiveCampaign ``contact`` body. Pure."""
        payload: dict[str, Any] = {}
        if contact.email:
            payload["email"] = contact.email
        if contact.phone:
            payload["phone"] = contact.phone
        payload["firstName"] = contact.first_name or "Unknown"
        payload["lastName"] = contact.last_name or "Caller"
        if contact.company:
            payload["orgname"] = contact.company
        if contact.notes:
            payload["fieldValues"] = payload.get("fieldValues", [])
        return payload

    @staticmethod
    def _contact_id(data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        contact = data.get("contact")
        if isinstance(contact, dict):
            value = contact.get("id")
            if value:
                return str(value)
        # `POST /contact/sync` returns {"contact": ..., "contactId": 12}
        value = data.get("contactId")
        return str(value) if value else ""

    # ----------------------------------------------------------- operations ---

    async def _find_contact(self, contact: NormalizedContact) -> str | None:
        """Look a contact up by email, then by phone. One request each."""
        if contact.email:
            _, data = await self.request(
                "GET", f"{self._base()}/contacts", params={"email": contact.email}
            )
            found = self._first_contact(data)
            if found:
                return found
        if contact.phone:
            _, data = await self.request(
                "GET", f"{self._base()}/contacts", params={"phone": contact.phone}
            )
            return self._first_contact(data)
        return None

    @staticmethod
    def _first_contact(data: Any) -> str | None:
        if not isinstance(data, dict):
            return None
        rows = data.get("contacts")
        if isinstance(rows, list) and rows:
            first = rows[0]
            if isinstance(first, dict) and first.get("id"):
                return str(first["id"])
        return None

    async def get_contact(
        self,
        *,
        external_id: str | None = None,
        phone: str | None = None,
        email: str | None = None,
    ) -> CrmResult | None:
        if external_id:
            _, data = await self.request("GET", f"{self._base()}/contacts/{external_id}")
            contact_id = self._contact_id(data) or str(external_id)
            return CrmResult(external_id=contact_id, details={"endpoint": "contacts/{id}"})
        found = await self._find_contact(
            NormalizedContact(email=email, phone=phone)
        )
        if found is None:
            return None
        return CrmResult(external_id=found, details={"endpoint": "contacts?email|phone"})

    async def upsert_contact(self, contact: NormalizedContact) -> CrmResult:
        """``POST /contact/sync``, with a phone-only fallback.

        ``contact/sync`` matches on email. With no email it would create a new
        contact every call, so the adapter searches first and updates by id.
        """
        if not contact.email:
            existing = await self._find_contact(contact)
            if existing:
                return await self.update_contact(existing, contact)

        _, data = await self.request(
            "POST",
            f"{self._base()}/contact/sync",
            json_body={"contact": self.contact_payload(contact)},
        )
        contact_id = self._contact_id(data)
        if not contact_id:
            raise CrmValidationError(
                "ActiveCampaign accepted the sync but returned no contact id",
                provider=self.name,
            )
        details = {"endpoint": "contact/sync"}
        if contact.tags:
            details.update(await self._apply_tags(contact_id, list(contact.tags)))
        return CrmResult(
            external_id=contact_id,
            already_existed=bool(contact.email),
            details=details,
        )

    async def create_contact(self, contact: NormalizedContact) -> CrmResult:
        _, data = await self.request(
            "POST",
            f"{self._base()}/contacts",
            json_body={"contact": self.contact_payload(contact)},
        )
        contact_id = self._contact_id(data)
        if not contact_id:
            raise CrmValidationError(
                "ActiveCampaign accepted the contact but returned no id",
                provider=self.name,
            )
        return CrmResult(external_id=contact_id, details={"endpoint": "contacts"})

    async def update_contact(
        self, external_id: str, contact: NormalizedContact
    ) -> CrmResult:
        body = {"contact": {"id": external_id, **self.contact_payload(contact)}}
        await self.request("PUT", f"{self._base()}/contacts/{external_id}", json_body=body)
        details = {"endpoint": "contacts/{id}"}
        if contact.tags:
            details.update(await self._apply_tags(external_id, list(contact.tags)))
        return CrmResult(
            external_id=str(external_id), already_existed=True, details=details
        )

    async def _apply_tags(self, external_contact_id: str, tags: list[str]) -> dict:
        """Tags are best-effort: the contact is the durable side effect.

        A tag endpoint that 500s must not turn a successful upsert into a
        failure — the service layer would then retry the whole write and the
        caller would be recorded twice. The outcome is reported in
        ``details`` instead.
        """
        try:
            result = await self.add_tag(external_contact_id, tags)
        except CrmError as exc:
            return {"tags_error": exc.safe_message[:200]}
        return {"tags": result.details.get("tags", [])}

    async def create_note(
        self, external_contact_id: str, activity: NormalizedActivity
    ) -> CrmResult:
        body = (
            activity.body
            or activity.title
            or "VoxDesk call"
        )
        if activity.title and activity.body and activity.title not in activity.body:
            body = f"{activity.title}\n\n{activity.body}"
        _, data = await self.request(
            "POST",
            f"{self._base()}/notes",
            json_body={
                "note": {
                    "note": body[:5000],
                    "relid": str(external_contact_id),
                    "reltype": REL_CONTACT,
                }
            },
        )
        note = data.get("note") if isinstance(data, dict) else None
        note_id = str(note.get("id")) if isinstance(note, dict) and note.get("id") else ""
        if not note_id:
            raise CrmValidationError(
                "ActiveCampaign accepted the note but returned no id", provider=self.name
            )
        return CrmResult(external_id=note_id, details={"endpoint": "notes"})

    async def add_tag(self, external_contact_id: str, tags: list[str]) -> CrmResult:
        """Create-or-find each tag, then attach it to the contact.

        Idempotent by construction: ``POST /tags`` answers 422 for a tag that
        exists, and that is treated as "find it", not as a failure.
        """
        applied: list[str] = []
        for raw in tags[:10]:
            name = str(raw or "").strip()
            if not name:
                continue
            tag_id = await self._ensure_tag(name)
            if not tag_id:
                continue
            try:
                await self.request(
                    "POST",
                    f"{self._base()}/contactTags",
                    json_body={"contactTag": {"contact": str(external_contact_id), "tag": tag_id}},
                )
            except CrmValidationError:
                # Already attached. The desired state holds.
                pass
            applied.append(tag_id)
        if not applied:
            raise CrmValidationError(
                "no usable tag name was supplied", provider=self.name
            )
        return CrmResult(
            external_id=str(external_contact_id),
            already_existed=False,
            details={"endpoint": "contactTags", "tags": applied},
        )

    async def _ensure_tag(self, name: str) -> str | None:
        try:
            _, data = await self.request(
                "POST",
                f"{self._base()}/tags",
                json_body={"tag": {"tag": name, "tagType": "contact"}},
            )
        except CrmValidationError:
            _, data = await self.request(
                "GET", f"{self._base()}/tags", params={"search": name}
            )
        tag = data.get("tag") if isinstance(data, dict) else None
        if isinstance(tag, dict) and tag.get("id"):
            return str(tag["id"])
        rows = data.get("tags") if isinstance(data, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            value = rows[0].get("id")
            if value:
                return str(value)
        return None

    async def health_check(self) -> HealthResult:
        async def probe() -> None:
            await self.request("GET", f"{self._base()}/users/me")

        return await self._timed_health_check(probe)


__all__ = ["ActiveCampaignProvider", "DEFAULT_BASE_URL"]
