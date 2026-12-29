"""ActiveCampaign adapter, exercised against a fake ``/api/3`` endpoint.

The generic contract suite (``tests/test_crm_contract.py``) proves that every
registered provider honours the ``CrmProvider`` interface. This file covers the
part that is specific to ActiveCampaign and that a generic suite cannot see:

* the ``Api-Token`` header (ActiveCampaign ignores ``Authorization: Bearer``,
  which is the classic "works in curl, 403s in the app" bug),
* the phone-only fallback in ``contact/sync`` — ActiveCampaign matches on email
  only, so a voice-first contact would be duplicated on every call,
* the two-call tag sequence, and the fact that a failing tag endpoint must not
  lose the contact that was just written,
* the declared capability set: no calendar, no generic activity object,
* per-tenant credentials and base URLs, because that is the only thing keeping
  two tenants' ActiveCampaign accounts apart.

Every test drives the real adapter. Nothing here mocks the adapter itself: the
seam is an ``httpx.MockTransport`` behind the client the adapter builds, so the
URL joining, headers, error mapping and retry classification all execute.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest

from app.db.models import CrmProviderType
from app.integrations.crm.base import Capability, ProviderContext
from app.integrations.crm.errors import (
    CrmAuthError,
    CrmConfigurationError,
    CrmUnsupportedOperation,
    CrmValidationError,
)
from app.integrations.crm.models import NormalizedActivity, NormalizedContact
from app.integrations.crm.providers.activecampaign import (
    DEFAULT_BASE_URL,
    ActiveCampaignProvider,
)
from app.integrations.crm.registry import provider_class

BASE = "https://acme.api-us1.com/api/3"
TOKEN = "ac-token-secret"


class FakeActiveCampaign:
    """A small stateful stand-in for one ActiveCampaign account.

    It records every request, so a test can assert on the *shape* of the traffic
    (one call or two, which verb, which path) and not only on the return value.
    """

    def __init__(
        self,
        *,
        contacts: dict[str, dict[str, Any]] | None = None,
        existing_tags: dict[str, str] | None = None,
        token: str = TOKEN,
    ) -> None:
        self.contacts = dict(contacts or {})
        self.existing_tags = dict(existing_tags or {})
        self.token = token
        self.calls: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
        self._next_id = 100

    # ------------------------------------------------------------------ http ---

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw = request.content.decode() if request.content else ""
        body = json.loads(raw) if raw else {}
        self.calls.append((request.method, request.url.path, body, dict(request.headers)))

        if request.headers.get("Api-Token") != self.token:
            return httpx.Response(401, json={"message": "Invalid API token"})

        path, method = request.url.path, request.method

        if method == "GET" and path.endswith("/users/me"):
            return httpx.Response(200, json={"user": {"id": "1"}})

        if method == "GET" and path.endswith("/contacts"):
            field = "email" if request.url.params.get("email") else "phone"
            needle = request.url.params.get(field)
            hits = [c for c in self.contacts.values() if c.get(field) == needle]
            return httpx.Response(200, json={"contacts": hits})

        if method == "POST" and path.endswith("/contact/sync"):
            contact = body["contact"]
            match = next(
                (
                    c
                    for c in self.contacts.values()
                    if contact.get("email") and c.get("email") == contact["email"]
                ),
                None,
            )
            if match is None:
                self._next_id += 1
                match = {"id": str(self._next_id), **contact}
                self.contacts[match["id"]] = match
            else:
                match.update(contact)
            return httpx.Response(201, json={"contact": match, "contactId": match["id"]})

        if method == "PUT" and "/contacts/" in path:
            contact_id = path.rsplit("/", 1)[-1]
            self.contacts.setdefault(contact_id, {"id": contact_id}).update(body["contact"])
            return httpx.Response(200, json={"contact": self.contacts[contact_id]})

        if method == "POST" and path.endswith("/notes"):
            note = body["note"]
            return httpx.Response(201, json={"note": {"id": "note-1", **note}})

        if method == "POST" and path.endswith("/tags"):
            name = body["tag"]["tag"]
            if name in self.existing_tags:
                # ActiveCampaign answers 422 for a tag that already exists.
                return httpx.Response(422, json={"message": "duplicate"})
            self._next_id += 1
            tag_id = str(self._next_id)
            self.existing_tags[name] = tag_id
            return httpx.Response(201, json={"tag": {"id": tag_id, "tag": name}})

        if method == "GET" and path.endswith("/tags"):
            needle = request.url.params.get("search")
            rows = [
                {"id": tid, "tag": name}
                for name, tid in self.existing_tags.items()
                if name == needle
            ]
            return httpx.Response(200, json={"tags": rows})

        if method == "POST" and path.endswith("/contactTags"):
            return httpx.Response(201, json={"contactTag": body["contactTag"]})

        return httpx.Response(404, json={"message": f"unhandled {method} {path}"})

    # -------------------------------------------------------------- helpers ---

    def paths(self) -> list[str]:
        return [f"{method} {path}" for method, path, _, _ in self.calls]


@pytest.fixture()
def wire(monkeypatch):
    """Point every client the adapter builds at one fake account."""

    def install(fake: FakeActiveCampaign) -> FakeActiveCampaign:
        transport = httpx.MockTransport(fake.handler)
        original_init = httpx.AsyncClient.__init__

        def _patched_init(self, *args, **kwargs):
            kwargs["transport"] = transport
            return original_init(self, *args, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", _patched_init)
        return fake

    return install


def _provider(
    *,
    credentials: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    tenant_id: str | None = None,
) -> ActiveCampaignProvider:
    return ActiveCampaignProvider(
        ProviderContext(
            tenant_id=tenant_id or str(uuid.uuid4()),
            credentials=credentials if credentials is not None else {"api_token": TOKEN},
            config=config if config is not None else {"base_url": BASE},
            field_mappings={},
        )
    )


# --------------------------------------------------------------- plumbing ---


def test_the_registry_exposes_activecampaign_under_its_enum_value() -> None:
    assert provider_class(CrmProviderType.ACTIVE_CAMPAIGN) is ActiveCampaignProvider
    assert CrmProviderType.ACTIVE_CAMPAIGN.value == "activecampaign"


async def test_the_api_token_travels_in_the_api_token_header_not_a_bearer_header(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider()

    await provider.upsert_contact(NormalizedContact(first_name="Rafi", email="rafi@example.com"))

    # httpx normalizes header names to lower case on the request object.
    headers = {key.lower(): value for key, value in fake.calls[0][3].items()}
    assert headers["api-token"] == TOKEN
    assert "authorization" not in headers


async def test_a_missing_token_is_a_configuration_error_and_makes_no_request(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider(credentials={"api_token": ""})

    with pytest.raises(CrmConfigurationError):
        await provider.upsert_contact(
            NormalizedContact(first_name="Rafi", email="rafi@example.com")
        )
    assert fake.calls == [], "a misconfigured provider must not open a socket"

    # The health check reports the same problem instead of raising, so the
    # integrations page can show it.
    health = await provider.health_check()
    assert health.connected is False
    assert "api_token" in health.safe_message


async def test_the_account_base_url_falls_back_to_the_documented_default(wire) -> None:
    """The base URL is per-account config; the region is not derivable from a name."""
    fake = wire(FakeActiveCampaign())
    provider = _provider(config={})

    await provider.health_check()

    assert fake.calls[0][1] == "/api/3/users/me"
    assert DEFAULT_BASE_URL == "https://account.api-us1.com/api/3"


@pytest.mark.parametrize(
    "base_url",
    [
        "http://acme.api-us1.com/api/3",
        "https://127.0.0.1/api/3",
        "https://169.254.169.254/api/3",
        "https://10.0.0.5/api/3",
    ],
)
async def test_a_base_url_pointing_at_the_network_is_refused(wire, base_url: str) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider(config={"base_url": base_url})

    with pytest.raises(CrmConfigurationError):
        await provider.upsert_contact(
            NormalizedContact(first_name="Rafi", email="rafi@example.com")
        )
    assert fake.calls == [], "the guard must run before any socket is opened"

    health = await provider.health_check()
    assert health.connected is False


async def test_a_rejected_token_surfaces_as_an_auth_error_not_a_crash(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider(credentials={"api_token": "wrong-token"})

    with pytest.raises(CrmAuthError) as excinfo:
        await provider.upsert_contact(
            NormalizedContact(first_name="Rafi", email="rafi@example.com")
        )

    assert excinfo.value.retryable is False
    assert "wrong-token" not in str(excinfo.value)
    assert fake.calls[0][1].endswith("/contact/sync")


# ---------------------------------------------------------------- contact ---


async def test_a_contact_with_an_email_is_one_contact_sync_call(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider()

    result = await provider.upsert_contact(
        NormalizedContact(
            first_name="Rafi", last_name="Ahmed", email="rafi@example.com", company="Acme"
        )
    )

    assert fake.paths() == ["POST /api/3/contact/sync"]
    body = fake.calls[0][2]["contact"]
    assert body["email"] == "rafi@example.com"
    assert body["firstName"] == "Rafi"
    assert body["orgname"] == "Acme"
    assert result.external_id
    assert result.already_existed is True


async def test_a_phone_only_caller_is_found_before_a_second_contact_is_created(wire) -> None:
    fake = wire(FakeActiveCampaign(contacts={"77": {"id": "77", "phone": "+8801712345678"}}))
    provider = _provider()

    result = await provider.upsert_contact(
        NormalizedContact(first_name="Rafi", phone="+8801712345678")
    )

    # No POST /contact/sync: ActiveCampaign matches on email, would have found
    # none and created a duplicate for a caller who is already a contact.
    assert fake.paths() == ["GET /api/3/contacts", "PUT /api/3/contacts/77"]
    assert result.external_id == "77"
    assert result.already_existed is True


async def test_a_phone_only_caller_with_no_match_still_gets_a_contact_sync(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider()

    await provider.upsert_contact(NormalizedContact(first_name="New", phone="+8801999999999"))

    assert fake.paths() == ["GET /api/3/contacts", "POST /api/3/contact/sync"]
    assert fake.calls[-1][2]["contact"]["phone"] == "+8801999999999"


async def test_an_accepted_sync_without_a_contact_id_is_a_validation_error(wire) -> None:
    class _NoId(FakeActiveCampaign):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/contact/sync"):
                return httpx.Response(201, json={"contact": {}})
            return super().handler(request)

    wire(_NoId())
    provider = _provider()

    with pytest.raises(CrmValidationError):
        await provider.upsert_contact(
            NormalizedContact(first_name="Rafi", email="rafi@example.com")
        )


async def test_get_contact_answers_none_for_an_unknown_number(wire) -> None:
    wire(FakeActiveCampaign())
    provider = _provider()

    assert await provider.get_contact(phone="+8801700000000") is None


async def test_get_contact_returns_the_matching_contact_id(wire) -> None:
    wire(FakeActiveCampaign(contacts={"77": {"id": "77", "phone": "+8801712345678"}}))
    provider = _provider()

    found = await provider.get_contact(phone="+8801712345678")

    assert found is not None
    assert found.external_id == "77"


# --------------------------------------------------------- note and tags ---


async def test_a_call_note_is_attached_to_the_contact_with_relid_and_reltype(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider()

    await provider.create_note(
        "77", NormalizedActivity(title="Call outcome", body="Caller asked for pricing.")
    )

    assert fake.paths() == ["POST /api/3/notes"]
    note = fake.calls[0][2]["note"]
    assert note["relid"] == "77"
    assert note["reltype"] == "Contact"
    assert "Caller asked for pricing." in note["note"]


async def test_a_tag_is_created_then_attached_and_a_duplicate_is_tolerated(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider()

    await provider.add_tag("77", ["pricing"])
    assert fake.paths() == ["POST /api/3/tags", "POST /api/3/contactTags"]

    # Second run: the tag already exists (422), so it is found then re-attached.
    fake.calls.clear()
    await provider.add_tag("77", ["pricing"])
    assert fake.paths() == ["POST /api/3/tags", "GET /api/3/tags", "POST /api/3/contactTags"]


async def test_a_failing_tag_endpoint_does_not_lose_the_contact(wire) -> None:
    class _TagBoom(FakeActiveCampaign):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/tags") and request.method == "POST":
                return httpx.Response(500, json={"message": "down"})
            return super().handler(request)

    fake = wire(_TagBoom())
    provider = _provider()

    result = await provider.upsert_contact(
        NormalizedContact(first_name="Rafi", email="rafi@example.com", tags=("vip",))
    )

    assert result.external_id
    assert "tags_error" in result.details
    assert "tags" not in result.details
    assert any(path == "POST /api/3/contact/sync" for path in fake.paths())


async def test_an_empty_tag_list_is_a_validation_error_not_a_silent_success() -> None:
    provider = _provider()

    with pytest.raises(CrmValidationError):
        await provider.add_tag("77", ["   "])


# ----------------------------------------------------------- capabilities ---


def test_declared_capabilities_are_the_ones_activecampaign_can_keep() -> None:
    caps = ActiveCampaignProvider.capabilities
    assert Capability.UPSERT_CONTACT in caps
    assert Capability.CREATE_NOTE in caps
    assert Capability.ADD_TAG in caps
    assert Capability.HEALTH_CHECK in caps
    # No calendar API, no generic activity object, no per-account-free custom fields.
    assert Capability.CREATE_APPOINTMENT not in caps
    assert Capability.CANCEL_APPOINTMENT not in caps
    assert Capability.CREATE_ACTIVITY not in caps
    assert Capability.ADD_CUSTOM_FIELDS not in caps


async def test_an_undeclared_operation_refuses_instead_of_pretending() -> None:
    provider = _provider()

    with pytest.raises(CrmUnsupportedOperation):
        await provider.create_activity("77", NormalizedActivity(title="call"))


async def test_health_check_uses_the_cheap_authenticated_read(wire) -> None:
    fake = wire(FakeActiveCampaign())
    provider = _provider()

    result = await provider.health_check()

    assert result.connected is True
    assert result.provider == "activecampaign"
    assert result.latency_ms >= 0
    assert fake.paths() == ["GET /api/3/users/me"]


# -------------------------------------------------------- tenant isolation ---


async def test_two_tenants_do_not_share_credentials_or_accounts(monkeypatch) -> None:
    """Each provider is bound to one tenant's token and one tenant's base URL."""

    seen: list[tuple[str, str]] = []
    account_a = FakeActiveCampaign(token="token-a")
    account_b = FakeActiveCampaign(token="token-b")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Api-Token", "")))
        holder = account_a if request.headers.get("Api-Token") == "token-a" else account_b
        return holder.handler(request)

    transport = httpx.MockTransport(handler)
    original_init = httpx.AsyncClient.__init__

    def _patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        return original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", _patched_init)

    tenant_a = _provider(
        credentials={"api_token": "token-a"},
        config={"base_url": "https://a.api-us1.com/api/3"},
        tenant_id="tenant-a",
    )
    tenant_b = _provider(
        credentials={"api_token": "token-b"},
        config={"base_url": "https://b.api-us1.com/api/3"},
        tenant_id="tenant-b",
    )

    await tenant_a.upsert_contact(NormalizedContact(first_name="A", email="a@example.com"))
    await tenant_b.upsert_contact(NormalizedContact(first_name="B", email="b@example.com"))

    hosts = {url.split("/api/3")[0] for url, _ in seen}
    assert hosts == {"https://a.api-us1.com", "https://b.api-us1.com"}
    assert {token for _, token in seen} == {"token-a", "token-b"}
    # And the two accounts really are separate: one contact each, not two in one.
    assert len(account_a.contacts) == 1
    assert len(account_b.contacts) == 1
