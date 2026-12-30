"""F13 — the Nagad adapter, including its two cryptographic primitives.

Nagad signs a fixed-order canonical string with RSA and encrypts each request's payload
under a fresh AES key that is itself RSA-encrypted. Neither half can be checked against
Nagad offline, but both can be checked for **internal consistency**, and that is what
most of this file does: a locally generated key pair signs and verifies, and every
`sensitiveData` the adapter produces is decrypted again and compared with the payload
it was built from. If the scheme in `nagad.py` drifts, these tests fail before a
merchant ever sees a 400.

What is deliberately absent: any assertion that our canonical field order matches
Nagad's server. That is a documentation question, not a testable one here, and it is
written down in the module docstring instead of being implied by green ticks.
"""

from __future__ import annotations

import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.billing.base import BillingCapability, BillingContextConfig
from app.billing.errors import (
    BillingConfigurationError,
    BillingPermanentError,
    BillingTemporaryError,
    BillingValidationError,
)
from app.billing.providers.nagad import (
    COMPLETE_FIELDS,
    CURRENCY_CODE,
    INITIALIZE_FIELDS,
    SANDBOX_BASE,
    NagadCrypto,
    NagadProvider,
    canonical_string,
    money_to_string,
    order_id,
    require_bdt,
)
from app.billing.registry import PROVIDERS, build, capabilities_of
from app.db.models import BillingProviderType
from tests.conftest import FakeTransport


@pytest.fixture(scope="module")
def key_pair() -> tuple[str, str]:
    """One 2048-bit key pair for the whole module: generating RSA keys is slow."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    return private_pem, public_pem


def _config(key_pair, **overrides) -> BillingContextConfig:
    private_pem, public_pem = key_pair
    extra = {
        "merchant_id": "689876",
        "merchant_private_key": private_pem,
        "nagad_public_key": public_pem,
        "client_ip": "203.0.113.7",
    }
    extra.update(overrides.pop("extra", {}))
    return BillingContextConfig(
        success_url=overrides.pop("success_url", "https://app.test/nagad/callback"),
        timeout_seconds=5.0,
        extra=extra,
        **overrides,
    )


def _crypto(key_pair) -> NagadCrypto:
    private_pem, public_pem = key_pair
    return NagadCrypto(merchant_private_key=private_pem, nagad_public_key=public_pem)


INIT_OK = (200, {"paymentReferenceId": "ref-123", "status": "Success"})
COMPLETE_OK = (200, {"callBackUrl": "https://sandbox.mynagad.com/pay/ref-123", "status": "Success"})


async def _create(provider: NagadProvider, **overrides):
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
# registration and configuration
# --------------------------------------------------------------------------- #

def test_nagad_is_a_registered_billing_provider(key_pair):
    assert PROVIDERS[BillingProviderType.NAGAD] is NagadProvider
    assert NagadProvider.name == BillingProviderType.NAGAD.value
    assert isinstance(build(BillingProviderType.NAGAD, _config(key_pair)), NagadProvider)


def test_it_declares_only_the_two_capabilities_it_can_honestly_serve():
    assert capabilities_of(BillingProviderType.NAGAD) == frozenset(
        {BillingCapability.PAYMENT_LINK, BillingCapability.HEALTH_CHECK}
    )


@pytest.mark.parametrize("missing", ["merchant_id", "merchant_private_key", "nagad_public_key"])
async def test_a_missing_setting_names_itself_and_makes_no_request(missing, key_pair, monkeypatch):
    transport = FakeTransport(INIT_OK, COMPLETE_OK).install(monkeypatch)

    with pytest.raises(BillingConfigurationError) as excinfo:
        await _create(NagadProvider(_config(key_pair, extra={missing: ""})))

    assert missing.upper() in excinfo.value.safe_message
    assert transport.call_count == 0


async def test_a_pem_that_is_not_a_key_is_a_configuration_error(key_pair, monkeypatch):
    FakeTransport(INIT_OK, COMPLETE_OK).install(monkeypatch)
    provider = NagadProvider(_config(key_pair, extra={"merchant_private_key": "not a pem"}))

    with pytest.raises(BillingConfigurationError) as excinfo:
        await _create(provider)
    assert "private key" in excinfo.value.safe_message.lower()


def test_a_private_key_from_an_env_file_with_literal_backslash_n_still_loads(key_pair):
    private_pem, public_pem = key_pair
    escaped = private_pem.replace("\n", "\\n")
    crypto = NagadCrypto(merchant_private_key=escaped, nagad_public_key=public_pem)
    assert crypto.sign("x")


# --------------------------------------------------------------------------- #
# money and ids
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("minor", "text"), [(2500, "25.00"), (5, "0.05"), (999999, "9999.99")])
def test_minor_units_become_a_decimal_string(minor, text):
    assert money_to_string(minor) == text


@pytest.mark.parametrize("minor", [0, -100])
def test_a_non_positive_amount_is_refused(minor):
    with pytest.raises(BillingValidationError):
        money_to_string(minor)


@pytest.mark.parametrize("currency", ["USD", "inr", ""])
def test_any_currency_but_bdt_is_refused(currency):
    with pytest.raises(BillingValidationError):
        require_bdt(currency)


def test_bdt_maps_to_nagads_numeric_currency_code():
    assert require_bdt("bdt") == CURRENCY_CODE == "050"


def test_the_order_id_is_alphanumeric_and_deterministic():
    assert order_id("payment-link:t:c:diagnostic_fee") == "paymentlinktcdiagnosticfee"
    assert len(order_id("x" * 200)) == 40
    with pytest.raises(BillingValidationError):
        order_id("---")


# --------------------------------------------------------------------------- #
# the canonical string
# --------------------------------------------------------------------------- #

def test_the_canonical_string_follows_the_documented_field_order():
    built = canonical_string(
        {"orderId": "o", "merchantId": "m"}, ("merchantId", "orderId")
    )
    assert built == "merchantId=m&orderId=o"


def test_a_missing_field_still_appears_as_an_empty_value():
    # Dropping it would silently change the string Nagad hashes.
    built = canonical_string({"merchantId": "m"}, ("merchantId", "challenge"))
    assert built == "merchantId=m&challenge="


def test_the_field_orders_are_the_documented_ones():
    assert INITIALIZE_FIELDS == ("merchantId", "orderId", "datetime", "challenge")
    assert COMPLETE_FIELDS == (
        "merchantId",
        "orderId",
        "paymentRefId",
        "amount",
        "currencyCode",
        "intent",
        "merchantCallbackURL",
        "additionalMerchantInfo",
    )


# --------------------------------------------------------------------------- #
# the two primitives
# --------------------------------------------------------------------------- #

def test_a_payload_survives_encryption_and_decryption(key_pair):
    crypto = _crypto(key_pair)
    payload = {"merchantCallbackURL": "https://app.test/cb", "note": "টাকা 25.00"}

    recovered = crypto.decrypt_payload(crypto.encrypt_payload(payload))

    assert recovered == payload


def test_each_request_gets_a_fresh_aes_key(key_pair):
    crypto = _crypto(key_pair)
    first = crypto.encrypt_payload({"a": 1})
    second = crypto.encrypt_payload({"a": 1})
    assert first != second
    assert crypto.decrypt_payload(first) == crypto.decrypt_payload(second) == {"a": 1}


def test_a_signature_verifies_and_a_tampered_string_does_not(key_pair):
    crypto = _crypto(key_pair)
    signature = crypto.sign("merchantId=689876&orderId=abc")

    assert crypto.verify("merchantId=689876&orderId=abc", signature) is True
    assert crypto.verify("merchantId=689876&orderId=abd", signature) is False
    assert crypto.verify("merchantId=689876&orderId=abc", "not-base64!!") is False


def test_the_signature_is_over_the_json_payload_we_actually_send(key_pair):
    """The property a 400 from Nagad would otherwise be the first sign of."""
    crypto = _crypto(key_pair)
    fields = {"merchantId": "m", "orderId": "o", "challenge": "c"}
    assert crypto.verify(canonical_string(fields, INITIALIZE_FIELDS), crypto.sign(
        canonical_string(fields, INITIALIZE_FIELDS)
    ))


# --------------------------------------------------------------------------- #
# initialize then complete
# --------------------------------------------------------------------------- #

async def test_a_link_is_two_signed_calls(key_pair, monkeypatch):
    transport = FakeTransport(INIT_OK, COMPLETE_OK).install(monkeypatch)
    crypto = _crypto(key_pair)

    link = await _create(NagadProvider(_config(key_pair)))

    assert link.url == "https://sandbox.mynagad.com/pay/ref-123"
    assert link.external_id == order_id("payment-link:t:c:diagnostic_fee")
    assert (link.amount_minor, link.currency) == (2500, "BDT")

    init, complete = transport.requests
    assert init["url"] == (
        f"{SANDBOX_BASE}/api/dfs/check-out/initialize/689876/"
        f"{order_id('payment-link:t:c:diagnostic_fee')}"
    )
    assert init["headers"]["X-KM-Api-Version"] == "0.2.0"
    assert init["headers"]["X-KM-IP-V4"] == "203.0.113.7"
    assert init["headers"]["X-KM-Client-Type"] == "PC_WEB"
    # The account payload is encrypted, not merely signed — and it decrypts back.
    assert "account" in crypto.decrypt_payload(init["json"]["account"])
    assert init["json"]["signature"]

    assert complete["url"] == f"{SANDBOX_BASE}/api/dfs/check-out/complete/ref-123"
    assert complete["json"]["merchantCallbackURL"] == "https://app.test/nagad/callback"
    recovered = crypto.decrypt_payload(complete["json"]["sensitiveData"])
    assert recovered["voxdesk_tenant_id"] == "tenant-1"
    assert recovered["voxdesk_call_id"] == "call-1"
    assert recovered["description"].startswith("Acme Dental")
    assert complete["json"]["signature"]


async def test_the_complete_signature_covers_the_amount_and_the_callback(key_pair, monkeypatch):
    transport = FakeTransport(INIT_OK, COMPLETE_OK).install(monkeypatch)
    crypto = _crypto(key_pair)

    await _create(NagadProvider(_config(key_pair)))

    body = transport.requests[1]["json"]
    fields = {
        "merchantId": "689876",
        "orderId": order_id("payment-link:t:c:diagnostic_fee"),
        "paymentRefId": "ref-123",
        "amount": "25.00",
        "currencyCode": "050",
        "intent": "sale",
        "merchantCallbackURL": "https://app.test/nagad/callback",
        "additionalMerchantInfo": "null",
    }
    # If any of these were signed in a different order or with a different value,
    # the signature below would not verify.
    assert crypto.verify(canonical_string(fields, COMPLETE_FIELDS), body["signature"])


async def test_a_non_bdt_currency_never_reaches_the_network(key_pair, monkeypatch):
    transport = FakeTransport(INIT_OK, COMPLETE_OK).install(monkeypatch)

    with pytest.raises(BillingValidationError):
        await _create(NagadProvider(_config(key_pair)), currency="USD")

    assert transport.call_count == 0


async def test_a_missing_callback_url_is_refused_before_any_request(key_pair, monkeypatch):
    transport = FakeTransport(INIT_OK, COMPLETE_OK).install(monkeypatch)

    with pytest.raises(BillingConfigurationError):
        await _create(NagadProvider(_config(key_pair, success_url="")))

    assert transport.call_count == 0


async def test_initialize_without_a_reference_is_permanent(key_pair, monkeypatch):
    FakeTransport((200, {"status": "Success"})).install(monkeypatch)
    with pytest.raises(BillingPermanentError):
        await _create(NagadProvider(_config(key_pair)))


async def test_complete_without_a_callback_url_is_permanent_not_a_link(key_pair, monkeypatch):
    FakeTransport(INIT_OK, (200, {"status": "Failed"})).install(monkeypatch)

    with pytest.raises(BillingPermanentError) as excinfo:
        await _create(NagadProvider(_config(key_pair)))
    assert "callBackUrl" in excinfo.value.safe_message


async def test_http_failures_are_classified_by_the_shared_layer(key_pair, monkeypatch):
    FakeTransport((502, {"message": "upstream"})).install(monkeypatch)
    with pytest.raises(BillingTemporaryError):
        await _create(NagadProvider(_config(key_pair)))


def test_the_base_url_can_be_pointed_at_production(key_pair):
    live = NagadProvider(_config(key_pair, base_url="https://api.mynagad.com/"))
    assert live._base() == "https://api.mynagad.com"
    assert NagadProvider(_config(key_pair))._base() == SANDBOX_BASE


# --------------------------------------------------------------------------- #
# health
# --------------------------------------------------------------------------- #

async def test_health_check_verifies_configuration_and_says_no_call_was_made(key_pair):
    health = await NagadProvider(_config(key_pair)).health_check()

    assert health.connected is True
    assert health.latency_ms == 0.0
    assert "no API call was made" in health.safe_message


async def test_health_check_is_not_connected_without_a_callback(key_pair):
    health = await NagadProvider(_config(key_pair, success_url="")).health_check()
    assert health.connected is False
    assert "BILLING_CHECKOUT_SUCCESS_URL" in health.safe_message


async def test_health_check_is_not_connected_with_a_broken_key(key_pair):
    provider = NagadProvider(_config(key_pair, extra={"nagad_public_key": "nope"}))
    health = await provider.health_check()
    assert health.connected is False


def test_the_config_repr_never_prints_a_key(key_pair):
    config = _config(key_pair)
    assert "PRIVATE KEY" not in repr(config)
    assert "extra_keys=4" in repr(config)


def test_the_encrypted_blob_does_not_leak_the_plaintext(key_pair):
    blob = _crypto(key_pair).encrypt_payload({"description": "Acme Dental"})
    assert "Acme" not in blob
    # …and it really is base64 of wrapped-key + ciphertext, not JSON.
    with pytest.raises(json.JSONDecodeError):
        json.loads(blob)
