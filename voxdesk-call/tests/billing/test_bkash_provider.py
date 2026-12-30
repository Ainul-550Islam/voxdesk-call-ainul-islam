"""F13 — the bKash adapter, against a scripted HTTP transport.

`FakeTransport` patches `httpx.AsyncClient.request`, so these tests exercise the real
header assembly, the real timeout handling and the real status classification. No
request leaves the machine, and no bKash account exists.

The property that gets the most attention: **HTTP 200 is not success** on this rail.
Every business failure also returns 200 with a `statusCode` other than `0000`, so a
test that only checked the status line would pass while the product texted a link that
points nowhere.
"""

from __future__ import annotations

import pytest

from app.billing.base import BillingCapability, BillingContextConfig
from app.billing.errors import (
    BillingAuthError,
    BillingConfigurationError,
    BillingPermanentError,
    BillingRateLimited,
    BillingTemporaryError,
    BillingValidationError,
)
from app.billing.providers.bkash import (
    SANDBOX_BASE,
    BkashProvider,
    invoice_number,
    money_to_string,
)
from app.billing.registry import PROVIDERS, build, capabilities_of
from app.db.models import BillingProviderType
from tests.conftest import FakeTransport

GRANT_OK = (200, {"id_token": "tok_1", "expires_in": "3600", "statusCode": "0000"})
CREATE_OK = (
    200,
    {
        "paymentID": "TR0011abc",
        "bkashURL": "https://sandbox.bka.sh/checkout/TR0011abc",
        "statusCode": "0000",
        "statusMessage": "Successful",
    },
)


def _config(**overrides) -> BillingContextConfig:
    extra = {
        "app_key": "appkey_test",
        "app_secret": "appsecret_test",
        "username": "01700000000",
        "password": "s3cret",
    }
    extra.update(overrides.pop("extra", {}))
    return BillingContextConfig(
        success_url=overrides.pop("success_url", "https://app.test/paid"),
        timeout_seconds=5.0,
        extra=extra,
        **overrides,
    )


async def _create(provider: BkashProvider, **overrides):
    kwargs = {
        "amount_minor": 2500,
        "currency": "BDT",
        "description": "Acme Dental: Diagnostic fee",
        "tenant_id": "tenant-1",
        "metadata": {"voxdesk_call_id": "call-1", "voxdesk_option": "diagnostic_fee"},
        "idempotency_key": "payment-link:t:c:diagnostic_fee",
    }
    kwargs.update(overrides)
    return await provider.create_payment_link(**kwargs)


# --------------------------------------------------------------------------- #
# registration
# --------------------------------------------------------------------------- #

def test_bkash_is_a_registered_billing_provider():
    assert PROVIDERS[BillingProviderType.BKASH] is BkashProvider
    assert BkashProvider.name == BillingProviderType.BKASH.value
    assert isinstance(build(BillingProviderType.BKASH, _config()), BkashProvider)


def test_it_declares_only_the_two_capabilities_it_can_honestly_serve():
    # No subscription operations, no invoice objects, no webhook verification: bKash
    # has none of those for us, and a declared capability is a promise.
    assert capabilities_of(BillingProviderType.BKASH) == frozenset(
        {BillingCapability.PAYMENT_LINK, BillingCapability.HEALTH_CHECK}
    )


# --------------------------------------------------------------------------- #
# money
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("minor", "text"), [(2500, "25.00"), (5, "0.05"), (100000, "1000.00")])
def test_minor_units_become_the_decimal_string_bkash_expects(minor, text):
    assert money_to_string(minor) == text


@pytest.mark.parametrize("minor", [0, -1])
def test_a_non_positive_amount_is_refused(minor):
    with pytest.raises(BillingValidationError):
        money_to_string(minor)


@pytest.mark.parametrize("currency", ["USD", "usd", "", "Tk"])
async def test_bkash_refuses_any_currency_but_bdt_before_making_a_request(currency, monkeypatch):
    transport = FakeTransport(GRANT_OK, CREATE_OK).install(monkeypatch)
    provider = BkashProvider(_config())

    with pytest.raises(BillingValidationError):
        await _create(provider, currency=currency)

    assert transport.call_count == 0


def test_the_invoice_number_is_derived_and_sanitised():
    assert invoice_number("payment-link:abc:def") == "payment-link-abc-def"
    assert invoice_number("payment-link:abc:def") == invoice_number("payment-link:abc:def")
    assert len(invoice_number("x" * 200)) <= 30


def test_an_underivable_invoice_number_is_refused():
    with pytest.raises(BillingValidationError):
        invoice_number(":::")


# --------------------------------------------------------------------------- #
# the two calls
# --------------------------------------------------------------------------- #

async def test_a_link_is_created_with_a_token_grant_then_a_payment(monkeypatch):
    transport = FakeTransport(GRANT_OK, CREATE_OK).install(monkeypatch)

    link = await _create(BkashProvider(_config()))

    assert link.url == "https://sandbox.bka.sh/checkout/TR0011abc"
    assert link.external_id == "TR0011abc"
    assert (link.amount_minor, link.currency) == (2500, "BDT")

    grant, create = transport.requests
    assert grant["url"].endswith("/tokenized/checkout/token/grant")
    assert grant["headers"]["username"] == "01700000000"
    assert grant["json"] == {"app_key": "appkey_test", "app_secret": "appsecret_test"}
    # The secret never appears in a header; only in the body bKash requires.
    assert "appsecret_test" not in str(grant["headers"])

    assert create["url"].endswith("/tokenized/checkout/create")
    assert create["headers"]["Authorization"] == "tok_1"
    assert create["headers"]["X-App-Key"] == "appkey_test"
    body = create["json"]
    assert body["amount"] == "25.00"
    assert body["currency"] == "BDT"
    assert body["intent"] == "sale"
    assert body["mode"] == "0011"
    assert body["callbackURL"] == "https://app.test/paid"
    # Truncated at 30 characters — bKash's limit, and the reason a long idempotency
    # key cannot be sent verbatim.
    assert body["merchantInvoiceNumber"] == "payment-link-t-c-diagnostic_fe"
    assert len(body["merchantInvoiceNumber"]) == 30


async def test_the_token_is_granted_once_for_a_burst_of_calls(monkeypatch):
    transport = FakeTransport(GRANT_OK, CREATE_OK).install(monkeypatch)
    provider = BkashProvider(_config())

    await _create(provider)
    await _create(provider, idempotency_key="payment-link:t:c:deposit")

    grants = [r for r in transport.requests if "token/grant" in r["url"]]
    assert len(grants) == 1
    assert transport.call_count == 3


async def test_the_token_is_re_granted_after_it_expires(monkeypatch):
    transport = FakeTransport(GRANT_OK, CREATE_OK, GRANT_OK, CREATE_OK).install(monkeypatch)
    provider = BkashProvider(_config())
    await _create(provider)

    # Wind the clock past the cached expiry.
    monkeypatch.setattr("app.billing.providers.bkash.time.monotonic", lambda: 10**9)
    await _create(provider, idempotency_key="payment-link:t:c:deposit")

    grants = [r for r in transport.requests if "token/grant" in r["url"]]
    assert len(grants) == 2


# --------------------------------------------------------------------------- #
# failures, including the 200-with-an-error-code kind
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("code", ["2024", "2029", "2001"])
async def test_an_auth_code_inside_a_200_is_an_auth_error(code, monkeypatch):
    FakeTransport(GRANT_OK, (200, {"statusCode": code, "statusMessage": "Invalid token"})).install(
        monkeypatch
    )
    with pytest.raises(BillingAuthError):
        await _create(BkashProvider(_config()))


async def test_a_rate_code_inside_a_200_is_retryable(monkeypatch):
    FakeTransport(GRANT_OK, (200, {"statusCode": "2053", "statusMessage": "slow down"})).install(
        monkeypatch
    )
    with pytest.raises(BillingRateLimited):
        await _create(BkashProvider(_config()))


async def test_any_other_business_code_is_permanent(monkeypatch):
    FakeTransport(GRANT_OK, (200, {"statusCode": "9999", "statusMessage": "nope"})).install(
        monkeypatch
    )
    with pytest.raises(BillingPermanentError):
        await _create(BkashProvider(_config()))


async def test_a_success_code_without_a_url_is_not_treated_as_a_link(monkeypatch):
    FakeTransport(GRANT_OK, (200, {"statusCode": "0000", "paymentID": "TR0011abc"})).install(
        monkeypatch
    )
    with pytest.raises(BillingPermanentError):
        await _create(BkashProvider(_config()))


async def test_a_grant_that_returns_no_token_is_an_auth_error(monkeypatch):
    FakeTransport((200, {"statusCode": "0000"})).install(monkeypatch)
    with pytest.raises(BillingAuthError):
        await _create(BkashProvider(_config()))


async def test_http_5xx_is_retryable_and_http_401_is_not(monkeypatch):
    FakeTransport((503, {"message": "down"})).install(monkeypatch)
    with pytest.raises(BillingTemporaryError):
        await _create(BkashProvider(_config()))

    FakeTransport((401, {"message": "no"})).install(monkeypatch)
    with pytest.raises(BillingAuthError):
        await _create(BkashProvider(_config()))


async def test_a_rejected_token_is_dropped_so_the_next_call_re_grants(monkeypatch):
    transport = FakeTransport(
        GRANT_OK,
        (200, {"statusCode": "2024", "statusMessage": "Invalid token"}),
        GRANT_OK,
        CREATE_OK,
    ).install(monkeypatch)
    provider = BkashProvider(_config())

    with pytest.raises(BillingAuthError):
        await _create(provider)
    await _create(provider)

    grants = [r for r in transport.requests if "token/grant" in r["url"]]
    assert len(grants) == 2


# --------------------------------------------------------------------------- #
# configuration
# --------------------------------------------------------------------------- #

async def test_a_missing_callback_url_is_a_configuration_error_and_no_request(monkeypatch):
    transport = FakeTransport(GRANT_OK, CREATE_OK).install(monkeypatch)
    provider = BkashProvider(_config(success_url=""))

    with pytest.raises(BillingConfigurationError):
        await _create(provider)

    assert transport.call_count == 0


@pytest.mark.parametrize("missing", ["app_key", "app_secret", "username", "password"])
async def test_a_missing_credential_names_the_setting(missing, monkeypatch):
    transport = FakeTransport(GRANT_OK, CREATE_OK).install(monkeypatch)
    provider = BkashProvider(_config(extra={missing: ""}))

    with pytest.raises(BillingConfigurationError) as excinfo:
        await _create(provider)

    assert missing.upper() in excinfo.value.safe_message
    assert transport.call_count == 0


def test_the_config_repr_counts_extra_settings_instead_of_printing_them():
    config = _config()
    assert "appsecret_test" not in repr(config)
    assert "extra_keys=4" in repr(config)


def test_the_base_url_can_be_pointed_at_the_live_cluster():
    live = BkashProvider(_config(base_url="https://tokenized.pay.bka.sh/v1.2.0-beta/"))
    assert live._base() == "https://tokenized.pay.bka.sh/v1.2.0-beta"
    assert BkashProvider(_config())._base() == SANDBOX_BASE


# --------------------------------------------------------------------------- #
# status query and health
# --------------------------------------------------------------------------- #

async def test_a_payment_status_query_is_normalised(monkeypatch):
    FakeTransport(
        GRANT_OK,
        (
            200,
            {
                "statusCode": "0000",
                "paymentID": "TR0011abc",
                "transactionStatus": "Completed",
                "trxID": "9XYZ",
                "amount": "25.00",
                "currency": "BDT",
            },
        ),
    ).install(monkeypatch)

    status = await BkashProvider(_config()).query_payment("TR0011abc")

    assert status == {
        "payment_id": "TR0011abc",
        "transaction_status": "Completed",
        "trx_id": "9XYZ",
        "amount": "25.00",
        "currency": "BDT",
        "status_code": "0000",
    }


async def test_a_query_without_a_payment_id_is_refused(monkeypatch):
    transport = FakeTransport(GRANT_OK).install(monkeypatch)
    with pytest.raises(BillingValidationError):
        await BkashProvider(_config()).query_payment("  ")
    assert transport.call_count == 0


async def test_health_check_reports_connected_when_the_token_grant_succeeds(monkeypatch):
    FakeTransport(GRANT_OK).install(monkeypatch)
    health = await BkashProvider(_config()).health_check()
    assert health.connected is True and health.provider == "bkash"


async def test_health_check_reports_failure_without_leaking_the_body(monkeypatch):
    FakeTransport((401, {"message": "app_key appkey_test is not authorised"})).install(monkeypatch)
    health = await BkashProvider(_config()).health_check()
    assert health.connected is False
    assert "appkey_test" not in health.safe_message
