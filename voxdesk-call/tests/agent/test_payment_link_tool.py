"""F12 — the payment-link tool, and the price list behind it.

The property under test is an *interface* property, not a validation one: there is
no argument through which a model can name an amount, a currency or a recipient.
Several tests below therefore assert on the schema itself (`properties == {"option"}`)
rather than on behaviour, because a future change that adds an `amount` parameter
should fail here loudly rather than pass a happy-path test.

Everything runs against fakes: a `FakeProvider` that returns a URL it made up inside
this file, and an SMS recorder. No payment provider, no Twilio, no network.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.agent.functions import DISPATCHABLE_TOOLS, FunctionHandlers, TOOL_CONTRACTS, TOOL_SCHEMAS
from app.agent.tools import payment_link as tool
from app.billing.base import BillingCapability, RemotePaymentLink
from app.billing.errors import BillingTemporaryError
from app.db.models import UserRole
from app.db.payment_link_models import PaymentLink, PaymentOption
from tests.conftest import auth_headers, make_call, make_tenant, make_user

CHECKOUT_URL = "https://pay.example.test/c/pay_abc123"


class FakeProvider:
    """A payment provider that records what it was asked for."""

    name = "fake"
    capabilities = frozenset({BillingCapability.PAYMENT_LINK})

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict] = []

    def supports(self, capability) -> bool:
        return capability in self.capabilities

    async def create_payment_link(self, **kwargs) -> RemotePaymentLink:
        self.calls.append(kwargs)
        if self.fail:
            raise BillingTemporaryError("provider timed out", provider=self.name)
        return RemotePaymentLink(
            external_id="plink_test_1",
            url=CHECKOUT_URL,
            amount_minor=int(kwargs["amount_minor"]),
            currency=str(kwargs["currency"]),
        )


class NoPaymentProvider:
    """A provider without the capability: the MANUAL adapter's honest shape."""

    name = "manual"
    capabilities = frozenset()

    def supports(self, capability) -> bool:
        return capability in self.capabilities


class FakeSms:
    def __init__(self, *, ok: bool = True, raises: bool = False) -> None:
        self.ok = ok
        self.raises = raises
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, to: str, body: str) -> bool:
        self.sent.append((to, body))
        if self.raises:
            raise RuntimeError("gateway exploded")
        return self.ok


async def _option(db, tenant, key="diagnostic_fee", *, amount=2500, currency="USD", active=True):
    row = PaymentOption(
        tenant_id=tenant.id,
        key=key,
        label="Diagnostic fee",
        description="",
        amount_minor=amount,
        currency=currency,
        active=active,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _call(db, tenant, *, from_number="+15551234567"):
    return await make_call(db, tenant, from_number=from_number)


# --------------------------------------------------------------------------- #
# the interface: no amount, no currency, no recipient
# --------------------------------------------------------------------------- #

def test_the_tool_takes_exactly_one_argument_and_it_is_an_option_key():
    params = tool.SEND_PAYMENT_LINK_TOOL_SCHEMA["function"]["parameters"]
    assert list(params["properties"]) == ["option"]
    assert params["required"] == ["option"]


def test_the_tool_name_is_the_dispatched_name():
    assert tool.TOOL_NAME == "send_payment_link"
    assert tool.TOOL_NAME in DISPATCHABLE_TOOLS
    assert tool.SEND_PAYMENT_LINK_TOOL_SCHEMA["function"]["name"] == tool.TOOL_NAME
    assert tool.TOOL_NAME in [s["function"]["name"] for s in TOOL_SCHEMAS]


def test_the_contract_says_it_writes_billing_and_is_available_to_the_agent_runtime():
    contract = TOOL_CONTRACTS["send_payment_link"]
    assert contract == {"effect": "write", "scope": "billing:write", "agent_runtime": True}


def test_the_description_forbids_claiming_a_payment_was_made():
    description = tool.SEND_PAYMENT_LINK_TOOL_SCHEMA["function"]["description"].lower()
    assert "never claim the payment has been made" in description


# --------------------------------------------------------------------------- #
# money formatting
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    ("minor", "currency", "text"),
    [
        (2500, "USD", "25.00 USD"),
        (5, "USD", "0.05 USD"),
        (125000, "BDT", "1,250.00 BDT"),
        (1500, "JPY", "1,500 JPY"),
        (0, "usd", "0.00 USD"),
    ],
)
def test_amounts_are_formatted_from_minor_units(minor, currency, text):
    assert tool.format_amount(minor, currency) == text


def test_a_zero_decimal_currency_is_not_given_cents():
    # "1,500.00 JPY" would be a hundred-fold error read out to a caller.
    assert "." not in tool.format_amount(1500, "JPY")


# --------------------------------------------------------------------------- #
# option keys
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("raw", ["Diagnostic Fee", "diag-fee", "", "  ", "x", "ünicode"])
def test_an_unusable_option_key_is_refused(raw):
    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        tool.normalize_option_key(raw)
    assert excinfo.value.code == "invalid_option"


def test_a_key_is_matched_case_insensitively_but_never_repaired():
    assert tool.normalize_option_key("  DIAGNOSTIC_FEE ") == "diagnostic_fee"


def test_the_idempotency_key_is_per_tenant_call_and_option():
    tenant_id, call_id = uuid.uuid4(), uuid.uuid4()
    first = tool.idempotency_key(tenant_id, call_id, "diagnostic_fee")
    assert first == tool.idempotency_key(tenant_id, call_id, "diagnostic_fee")
    assert first != tool.idempotency_key(tenant_id, call_id, "deposit")
    assert first != tool.idempotency_key(uuid.uuid4(), call_id, "diagnostic_fee")


# --------------------------------------------------------------------------- #
# the happy path
# --------------------------------------------------------------------------- #

async def test_a_configured_option_becomes_a_texted_link(db):
    tenant = await make_tenant(db, "Pay Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    provider, sms = FakeProvider(), FakeSms()

    outcome = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=sms,
    )

    assert outcome.status == "sent"
    assert outcome.url == CHECKOUT_URL
    assert outcome.amount_minor == 2500 and outcome.currency == "USD"
    assert len(sms.sent) == 1
    row = (await db.execute(select(PaymentLink))).scalars().one()
    assert row.status == "sent" and row.sent_at is not None
    assert row.url == CHECKOUT_URL and row.external_id == "plink_test_1"
    assert row.provider == "fake"


async def test_the_catalogue_price_is_what_the_provider_is_asked_for(db):
    tenant = await make_tenant(db, "Price Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant, amount=999, currency="BDT")
    provider = FakeProvider()

    await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=FakeSms(),
    )

    sent = provider.calls[0]
    assert (sent["amount_minor"], sent["currency"]) == (999, "BDT")
    assert sent["tenant_id"] == str(tenant.id)
    assert sent["metadata"]["voxdesk_call_id"] == str(call.id)
    assert sent["metadata"]["voxdesk_option"] == "diagnostic_fee"


async def test_the_text_goes_to_the_number_that_is_on_the_call(db):
    tenant = await make_tenant(db, "SMS Clinic")
    call = await _call(db, tenant, from_number="+15557654321")
    await _option(db, tenant)
    sms = FakeSms()

    await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=FakeProvider(), send_sms_fn=sms,
    )

    to, body = sms.sent[0]
    assert to == "+15557654321"
    assert CHECKOUT_URL in body
    assert "25.00 USD" in body


async def test_the_model_never_receives_the_url(db):
    tenant = await make_tenant(db, "Quiet Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)

    outcome = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=FakeProvider(), send_sms_fn=FakeSms(),
    )

    result = outcome.as_tool_result()
    assert "url" not in result
    assert CHECKOUT_URL not in str(result)
    assert result["ok"] is True and result["outcome"] == "PAYMENT_LINK_SENT"
    # …while the operator-facing dict does carry it, for the dashboard path.
    assert outcome.as_dict()["url"] == CHECKOUT_URL


# --------------------------------------------------------------------------- #
# refusals: nothing was created, nothing was texted
# --------------------------------------------------------------------------- #

async def test_an_option_the_tenant_did_not_configure_is_refused(db):
    tenant = await make_tenant(db, "Unknown Clinic")
    call = await _call(db, tenant)
    provider, sms = FakeProvider(), FakeSms()

    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key="deposit",
            provider=provider, send_sms_fn=sms,
        )

    assert excinfo.value.code == "unknown_option"
    # The caller is not told what the business *does* have configured.
    assert "diagnostic_fee" not in excinfo.value.message
    assert provider.calls == [] and sms.sent == []


async def test_a_retired_option_cannot_be_used(db):
    tenant = await make_tenant(db, "Retired Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant, active=False)

    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key="diagnostic_fee",
            provider=FakeProvider(), send_sms_fn=FakeSms(),
        )
    assert excinfo.value.code == "unknown_option"


async def test_another_tenants_option_is_invisible(db):
    mine = await make_tenant(db, "Mine Clinic")
    theirs = await make_tenant(db, "Theirs Clinic")
    call = await _call(db, mine)
    await _option(db, theirs)

    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=mine, call=call, option_key="diagnostic_fee",
            provider=FakeProvider(), send_sms_fn=FakeSms(),
        )
    assert excinfo.value.code == "unknown_option"


async def test_a_withheld_caller_number_cannot_be_sent_to(db):
    tenant = await make_tenant(db, "Anon Clinic")
    call = await _call(db, tenant, from_number="anonymous")
    await _option(db, tenant)
    provider = FakeProvider()

    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key="diagnostic_fee",
            provider=provider, send_sms_fn=FakeSms(),
        )
    assert excinfo.value.code == "no_destination"
    assert provider.calls == []


async def test_a_tenant_with_sms_switched_off_cannot_text_a_link(db):
    tenant = await make_tenant(db, "No SMS Clinic")
    tenant.sms_enabled = False
    call = await _call(db, tenant)
    await _option(db, tenant)

    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key="diagnostic_fee",
            provider=FakeProvider(), send_sms_fn=FakeSms(),
        )
    assert excinfo.value.code == "sms_disabled"


async def test_a_provider_that_cannot_make_payment_links_is_refused_not_faked(db):
    tenant = await make_tenant(db, "Manual Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    sms = FakeSms()

    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key="diagnostic_fee",
            provider=NoPaymentProvider(), send_sms_fn=sms,
        )

    assert excinfo.value.code == "provider_unsupported"
    assert sms.sent == []
    # Nothing was invented and nothing was stored as if it had been.
    assert (await db.execute(select(PaymentLink))).scalars().all() == []


# --------------------------------------------------------------------------- #
# failures: the row tells the truth
# --------------------------------------------------------------------------- #

async def test_a_provider_error_is_recorded_as_failed_and_not_announced_as_sent(db):
    tenant = await make_tenant(db, "Broken Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    sms = FakeSms()

    outcome = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=FakeProvider(fail=True), send_sms_fn=sms,
    )

    assert outcome.status == "failed"
    assert outcome.url == ""
    assert "couldn't" in outcome.spoken.lower()
    assert sms.sent == []
    row = (await db.execute(select(PaymentLink))).scalars().one()
    assert row.status == "failed" and row.sent_at is None


async def test_a_text_that_did_not_leave_is_not_reported_as_sent(db):
    tenant = await make_tenant(db, "SMS Down Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)

    outcome = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=FakeProvider(), send_sms_fn=FakeSms(ok=False),
    )

    assert outcome.status == "send_failed"
    assert outcome.url == CHECKOUT_URL          # the link really exists…
    assert "didn't go through" in outcome.spoken  # …and the caller is told so
    assert outcome.as_tool_result()["ok"] is False
    row = (await db.execute(select(PaymentLink))).scalars().one()
    assert row.status == "send_failed" and row.sent_at is None


async def test_an_sms_gateway_exception_does_not_break_the_call(db):
    tenant = await make_tenant(db, "Gateway Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)

    outcome = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=FakeProvider(), send_sms_fn=FakeSms(raises=True),
    )

    assert outcome.status == "send_failed"


# --------------------------------------------------------------------------- #
# exactly once, and the cap
# --------------------------------------------------------------------------- #

async def test_asking_twice_for_the_same_option_reuses_the_link(db):
    tenant = await make_tenant(db, "Repeat Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    provider, sms = FakeProvider(), FakeSms()

    first = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=sms,
    )
    second = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=sms,
    )

    assert (first.reused, second.reused) == (False, True)
    assert first.url == second.url
    assert len(provider.calls) == 1      # one charge, not two
    assert len(sms.sent) == 1            # one text, not two
    assert len((await db.execute(select(PaymentLink))).scalars().all()) == 1


async def test_two_different_options_on_one_call_are_two_links(db):
    tenant = await make_tenant(db, "Two Options Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant, "diagnostic_fee", amount=2500)
    await _option(db, tenant, "deposit", amount=10000)
    provider, sms = FakeProvider(), FakeSms()

    await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=sms,
    )
    await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="deposit",
        provider=provider, send_sms_fn=sms,
    )

    assert len(provider.calls) == 2 and len(sms.sent) == 2
    rows = (await db.execute(select(PaymentLink))).scalars().all()
    assert sorted(row.option_key for row in rows) == ["deposit", "diagnostic_fee"]


async def test_a_call_cannot_receive_an_endless_stream_of_links(db):
    tenant = await make_tenant(db, "Cap Clinic")
    call = await _call(db, tenant)
    for index in range(tool.MAX_LINKS_PER_CALL + 1):
        await _option(db, tenant, f"item_{index}", amount=100 * (index + 1))
    provider = FakeProvider()

    for index in range(tool.MAX_LINKS_PER_CALL):
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key=f"item_{index}",
            provider=provider, send_sms_fn=FakeSms(),
        )

    # A *new* fourth option is refused…
    with pytest.raises(tool.PaymentLinkRefusal) as excinfo:
        await tool.create_payment_link(
            db, tenant=tenant, call=call, option_key=f"item_{tool.MAX_LINKS_PER_CALL}",
            provider=provider, send_sms_fn=FakeSms(),
        )
    assert excinfo.value.code == "too_many_links"
    assert len(provider.calls) == tool.MAX_LINKS_PER_CALL

    # …while re-asking for one already sent is a reuse, not a fourth charge.
    again = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="item_0",
        provider=provider, send_sms_fn=FakeSms(),
    )
    assert again.reused is True and len(provider.calls) == tool.MAX_LINKS_PER_CALL


# --------------------------------------------------------------------------- #
# the catalogue
# --------------------------------------------------------------------------- #

async def test_configured_options_lists_active_options_with_their_prices(db):
    tenant = await make_tenant(db, "Catalogue Clinic")
    await _option(db, tenant, "diagnostic_fee", amount=2500)
    await _option(db, tenant, "deposit", amount=50000)
    await _option(db, tenant, "old_fee", amount=100, active=False)

    options = await tool.configured_options(db, tenant.id)

    assert [option["key"] for option in options] == ["deposit", "diagnostic_fee"]
    assert options[0]["amount_text"] == "500.00 USD"
    assert await tool.configured_keys(db, tenant.id) == ["deposit", "diagnostic_fee"]


async def test_the_catalogue_is_tenant_scoped(db):
    mine = await make_tenant(db, "Cat Mine")
    theirs = await make_tenant(db, "Cat Theirs")
    await _option(db, theirs)
    assert await tool.configured_options(db, mine.id) == []


def test_the_ledger_has_no_column_that_could_claim_a_payment():
    # Only a verified provider event may say money arrived; this feature has no such
    # column, so no future endpoint can set one by accident.
    columns = set(PaymentLink.__table__.columns.keys())
    assert not {c for c in columns if "paid" in c}


# --------------------------------------------------------------------------- #
# through FunctionHandlers
# --------------------------------------------------------------------------- #

async def _handlers(db, tenant, call, **kwargs):
    return FunctionHandlers(db, tenant, call, **kwargs)


async def test_the_handler_texts_the_link_and_tells_the_model_it_was_sent(db):
    tenant = await make_tenant(db, "Handler Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    handlers = await _handlers(db, tenant, call)
    handlers.payment_provider = FakeProvider()
    handlers.sms_sender = FakeSms()

    result = await handlers.send_payment_link("diagnostic_fee")

    assert result["ok"] is True
    assert result["outcome"] == "PAYMENT_LINK_SENT"
    assert "texted" in result["message"]
    assert CHECKOUT_URL not in str(result)


async def test_the_handler_refusal_is_a_spoken_sentence_not_an_exception(db):
    tenant = await make_tenant(db, "Handler Refusal Clinic")
    call = await _call(db, tenant)
    handlers = await _handlers(db, tenant, call)

    result = await handlers.send_payment_link("deposit")

    assert result["ok"] is False
    assert result["message"].endswith("call.")


async def test_dispatch_reaches_the_tool_without_an_import_string(db):
    from app.agent.functions import FunctionHandlers as _FH

    tenant = await make_tenant(db, "Dispatch Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    handlers = _FH(db, tenant, call)
    handlers.payment_provider = FakeProvider()
    handlers.sms_sender = FakeSms()

    result = await handlers.dispatch("send_payment_link", {"option": "diagnostic_fee"})

    assert result["ok"] is True


async def test_a_bad_payment_argument_says_missing_information(db):
    tenant = await make_tenant(db, "Dispatch Args Clinic")
    call = await _call(db, tenant)
    handlers = await _handlers(db, tenant, call)

    result = await handlers.dispatch("send_payment_link", {})

    assert result["ok"] is False


# --------------------------------------------------------------------------- #
# what the agent is offered
# --------------------------------------------------------------------------- #

async def test_the_tool_is_withheld_when_the_business_has_no_payment_options(db):
    tenant = await make_tenant(db, "No Options Clinic")
    call = await _call(db, tenant)

    names = [s["function"]["name"] for s in FunctionHandlers(db, tenant, call, payment_options=[]).available_tools()]

    assert "send_payment_link" not in names


async def test_the_description_names_the_real_options_and_prices(db):
    tenant = await make_tenant(db, "Described Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant, "diagnostic_fee", amount=2500)
    options = await tool.configured_options(db, tenant.id)

    schemas = FunctionHandlers(db, tenant, call, payment_options=options).available_tools()
    schema = next(s for s in schemas if s["function"]["name"] == "send_payment_link")

    assert "diagnostic_fee" in schema["function"]["description"]
    assert "25.00 USD" in schema["function"]["description"]


async def test_a_handler_that_never_looked_the_catalogue_up_still_advertises_the_tool(db):
    tenant = await make_tenant(db, "Legacy Clinic")
    call = await _call(db, tenant)

    names = [s["function"]["name"] for s in FunctionHandlers(db, tenant, call).available_tools()]

    assert "send_payment_link" in names


# --------------------------------------------------------------------------- #
# the operator API: the price list and the ledger
# --------------------------------------------------------------------------- #

async def _owner(client, db, tenant):
    user = await make_user(db, tenant, UserRole.OWNER)
    return await auth_headers(client, user)


async def _create_option(client, headers, **overrides):
    body = {
        "key": "diagnostic_fee",
        "label": "Diagnostic fee",
        "amount_minor": 2500,
        "currency": "USD",
    }
    body.update(overrides)
    return await client.post("/api/billing/payment-options", json=body, headers=headers)


async def test_listing_options_requires_a_token(client):
    resp = await client.get("/api/billing/payment-options")
    assert resp.status_code in (401, 403)


async def test_an_operator_can_set_a_price(db, client):
    tenant = await make_tenant(db, "API Price Clinic")
    headers = await _owner(client, db, tenant)

    resp = await _create_option(client, headers)

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["amount_minor"] == 2500 and body["amount_text"] == "25.00 USD"
    assert body["active"] is True


async def test_the_same_key_cannot_be_created_twice(db, client):
    tenant = await make_tenant(db, "API Dup Clinic")
    headers = await _owner(client, db, tenant)

    await _create_option(client, headers)
    second = await _create_option(client, headers)

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "PAYMENT_OPTION_EXISTS"


@pytest.mark.parametrize(
    "overrides",
    [
        {"currency": "US"},
        {"currency": "US1"},
        {"amount_minor": 0},
        {"amount_minor": -100},
        {"amount_minor": 100_000_001},
        {"key": "Diagnostic Fee"},
    ],
)
async def test_a_price_that_could_charge_the_wrong_money_is_a_422(db, client, overrides):
    tenant = await make_tenant(db, "API Bad Price Clinic")
    headers = await _owner(client, db, tenant)

    resp = await _create_option(client, headers, **overrides)

    assert resp.status_code == 422, resp.text


async def test_a_price_can_be_changed_and_an_option_retired(db, client):
    tenant = await make_tenant(db, "API Reprice Clinic")
    headers = await _owner(client, db, tenant)
    await _create_option(client, headers)

    reprice = await client.patch(
        "/api/billing/payment-options/diagnostic_fee",
        json={"amount_minor": 3000, "label": "Diagnostic fee (2027)"},
        headers=headers,
    )
    assert reprice.status_code == 200, reprice.text
    assert reprice.json()["amount_text"] == "30.00 USD"

    retire = await client.patch(
        "/api/billing/payment-options/diagnostic_fee", json={"active": False}, headers=headers
    )
    assert retire.json()["active"] is False

    listed = await client.get(
        "/api/billing/payment-options?include_inactive=false", headers=headers
    )
    assert listed.json()["count"] == 0


async def test_a_key_cannot_be_renamed_through_the_update_route(db, client):
    tenant = await make_tenant(db, "API Rename Clinic")
    headers = await _owner(client, db, tenant)
    await _create_option(client, headers)

    resp = await client.patch(
        "/api/billing/payment-options/diagnostic_fee",
        json={"key": "something_else"},
        headers=headers,
    )

    assert resp.status_code == 422


async def test_updating_an_option_that_does_not_exist_is_a_404(db, client):
    tenant = await make_tenant(db, "API Missing Clinic")
    headers = await _owner(client, db, tenant)

    resp = await client.patch(
        "/api/billing/payment-options/nope", json={"amount_minor": 100}, headers=headers
    )

    assert resp.status_code == 404


async def test_the_ledger_shows_the_operator_what_was_texted(db, client):
    tenant = await make_tenant(db, "API Ledger Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=FakeProvider(), send_sms_fn=FakeSms(),
    )
    headers = await _owner(client, db, tenant)

    resp = await client.get("/api/billing/payment-links", headers=headers)

    body = resp.json()
    assert resp.status_code == 200, resp.text
    assert body["total"] == 1
    link = body["links"][0]
    assert link["status"] == "sent" and link["url"] == CHECKOUT_URL
    assert link["amount_text"] == "25.00 USD"
    assert "nothing here states that a payment was made" in body["note"]


async def test_another_tenants_prices_and_links_are_invisible(db, client):
    mine = await make_tenant(db, "API Mine")
    theirs = await make_tenant(db, "API Theirs")
    await _option(db, theirs)
    their_call = await _call(db, theirs)
    await tool.create_payment_link(
        db, tenant=theirs, call=their_call, option_key="diagnostic_fee",
        provider=FakeProvider(), send_sms_fn=FakeSms(),
    )
    headers = await _owner(client, db, mine)

    options = await client.get("/api/billing/payment-options", headers=headers)
    links = await client.get("/api/billing/payment-links", headers=headers)

    assert options.json()["count"] == 0
    assert links.json()["total"] == 0


async def test_two_racing_attempts_text_only_one_link(db, monkeypatch):
    """The unique index is the tie-break; the loser must not send a second SMS.

    Simulated by hiding the first row from the pre-check: `_existing_link` returns
    None once, exactly as it would for two workers reading before either wrote.
    """
    tenant = await make_tenant(db, "Race Clinic")
    call = await _call(db, tenant)
    await _option(db, tenant)
    provider, sms = FakeProvider(), FakeSms()

    await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=sms,
    )
    assert len(sms.sent) == 1

    real = tool._existing_link
    calls = {"count": 0}

    async def blind_first(session, tenant_id, key):
        calls["count"] += 1
        if calls["count"] == 1:
            return None          # the row another worker wrote is not visible yet
        return await real(session, tenant_id, key)

    monkeypatch.setattr(tool, "_existing_link", blind_first)

    second = await tool.create_payment_link(
        db, tenant=tenant, call=call, option_key="diagnostic_fee",
        provider=provider, send_sms_fn=sms,
    )

    # The loser does not claim success and does not text anything.
    assert second.reused is True
    assert second.status == "already_sending"
    assert second.as_tool_result()["ok"] is False
    assert len(sms.sent) == 1                        # one text, not two
    assert len((await db.execute(select(PaymentLink))).scalars().all()) == 1
    # Both attempts asked the provider, and asked it for the *same* link: the
    # idempotency key is what makes that harmless. A provider that ignored it would
    # be the bug, and this assertion is what names it.
    assert len(provider.calls) == 2
    assert provider.calls[0]["idempotency_key"] == provider.calls[1]["idempotency_key"]
