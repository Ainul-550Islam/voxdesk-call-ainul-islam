"""P5 — bKash payment link: "paid" only after a verified callback.

The fake is an HTTP transport, not a patched function: the real client, the real
retry loop, the real SSRF validation and the real amount comparison all run. What
changes is only what bKash answers.

The three failure modes this file exists to prevent:

1. trusting ``?status=success`` from a browser;
2. marking a payment paid when the provider says the amount differs;
3. asking the caller for a PIN, OTP or card number -- on the call or by SMS.
"""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.db.trust_models import PaymentIntent
from app.trust import payments
from tests.conftest import make_call, make_tenant

BASE = "https://tokenized.sandbox.bka.sh/v1.2.0-beta"


class FakeBkash:
    """A scripted bKash: grant, create, and whatever the query should answer."""

    def __init__(self, *, query_status: str = "Completed", amount: str = "4500.00", trx: str = "TRX12345"):
        self.query_status = query_status
        self.amount = amount
        self.trx = trx
        self.calls: list[tuple[str, str]] = []
        self.create_count = 0

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append((request.method, request.url.path))
            path = request.url.path
            if path.endswith("/token/grant"):
                return httpx.Response(200, json={"id_token": "tok", "expires_in": 3600})
            if path.endswith("/checkout/create"):
                self.create_count += 1
                body = json.loads(request.content or b"{}")
                return httpx.Response(
                    200,
                    json={
                        "paymentID": "PAY-1",
                        "bkashURL": "https://sandbox.payment.bkash.com/?paymentId=PAY-1",
                        "amount": body.get("amount"),
                        "merchantInvoiceNumber": body.get("merchantInvoiceNumber"),
                    },
                )
            if "/payment/query/" in path:
                if self.query_status == "Completed":
                    return httpx.Response(
                        200,
                        json={
                            "paymentID": "PAY-1",
                            "trxID": self.trx,
                            "transactionStatus": "Completed",
                            "amount": self.amount,
                            "currency": "BDT",
                        },
                    )
                return httpx.Response(
                    200,
                    json={"paymentID": "PAY-1", "transactionStatus": self.query_status},
                )
            return httpx.Response(404, json={"errorCode": "not_found"})

        return httpx.MockTransport(handler)

    def client(self) -> payments.BkashClient:
        return payments.BkashClient(
            payments.BkashCredentials(
                base_url=BASE,
                app_key="key",
                app_secret="secret",
                username="user",
                password="pass",
                callback_url="https://example.test/api/webhooks/bkash",
                sandbox=True,
            ),
            transport=self.transport(),
            sleep=_no_sleep,
        )


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture
def bkash_env(monkeypatch):
    for key, value in {
        "BKASH_BASE_URL": BASE,
        "BKASH_APP_KEY": "key",
        "BKASH_APP_SECRET": "secret",
        "BKASH_USERNAME": "user",
        "BKASH_PASSWORD": "pass",
        "BKASH_CALLBACK_URL": "https://example.test/api/webhooks/bkash",
    }.items():
        monkeypatch.setenv(key, value)
    return BASE


# --------------------------------------------------------------------------- #
# configuration
# --------------------------------------------------------------------------- #

def test_missing_credentials_raise_instead_of_pretending(monkeypatch):
    for key in ("BKASH_BASE_URL", "BKASH_APP_KEY", "BKASH_APP_SECRET", "BKASH_USERNAME", "BKASH_PASSWORD", "BKASH_CALLBACK_URL"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(payments.PaymentNotConfigured) as exc:
        payments.BkashCredentials.from_env()
    assert "BKASH_APP_KEY" in str(exc.value)


def test_a_base_url_pointing_inside_the_network_is_refused(monkeypatch):
    for key, value in {
        "BKASH_BASE_URL": "https://127.0.0.1/v1.2.0-beta",
        "BKASH_APP_KEY": "key",
        "BKASH_APP_SECRET": "secret",
        "BKASH_USERNAME": "user",
        "BKASH_PASSWORD": "pass",
        "BKASH_CALLBACK_URL": "https://example.test/cb",
    }.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(payments.PaymentNotConfigured):
        payments.BkashCredentials.from_env()


# --------------------------------------------------------------------------- #
# the link
# --------------------------------------------------------------------------- #

def test_the_sms_never_asks_for_a_credential():
    message = payments.build_link_message(
        amount_bdt=4500, checkout_url="https://sandbox.payment.bkash.com/?paymentId=PAY-1"
    )
    assert "4500.00" in message
    assert "PIN" in message or "pin" in message  # it says we never ask for one
    payments.assert_no_pin_request(message)


@pytest.mark.parametrize(
    "message",
    [
        "Please reply with your PIN to confirm.",
        "আপনার ওটিপি পাঠান।",
        "Provide your card number and CVV.",
    ],
)
def test_a_credential_request_is_refused(message):
    with pytest.raises(ValueError):
        payments.assert_no_pin_request(message)


@pytest.mark.asyncio
async def test_create_intent_calls_the_provider_once_and_persists(db, bkash_env):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    fake = FakeBkash()

    intent = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=4500, call_id=call.id, payer_msisdn="+8801700000000", client=fake.client()
    )
    await db.commit()

    assert intent.status == "created"
    assert intent.provider_payment_id == "PAY-1"
    assert intent.checkout_url.startswith("https://sandbox.payment.bkash.com/")
    assert intent.amount_bdt == 4500
    assert intent.invoice_number.startswith("VD-")
    assert [path for _, path in fake.calls if path.endswith("/checkout/create")] == [
        "/v1.2.0-beta/tokenized/checkout/create"
    ]


@pytest.mark.asyncio
async def test_asking_twice_for_the_same_amount_does_not_create_two_payments(db, bkash_env):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    fake = FakeBkash()

    first = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=1000, call_id=call.id, client=fake.client()
    )
    await db.commit()
    second = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=1000, call_id=call.id, client=fake.client()
    )
    await db.commit()

    assert first.id == second.id
    assert fake.create_count == 1


@pytest.mark.asyncio
async def test_sending_the_link_marks_it_sent_only_when_the_sms_was_accepted(db, bkash_env):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    fake = FakeBkash()
    intent = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=250, call_id=call.id, payer_msisdn="+8801700000000",
        client=fake.client(),
    )
    await db.commit()

    sent_messages: list[str] = []

    async def accept(to: str, body: str) -> bool:
        sent_messages.append(body)
        return True

    assert await payments.send_link(intent, send_sms=accept) is True
    await db.commit()
    assert intent.status == "link_sent"
    assert sent_messages and "bKash" in sent_messages[0]

    async def reject(to: str, body: str) -> bool:
        return False

    other = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=251, call_id=call.id, payer_msisdn="+8801700000000",
        client=fake.client(),
    )
    await db.commit()
    assert await payments.send_link(other, send_sms=reject) is False
    assert other.status == "created"


# --------------------------------------------------------------------------- #
# the callback
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_spoofed_success_callback_does_not_mark_the_intent_paid(db, bkash_env):
    """The whole point: the query string is not evidence."""
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    intent = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=500, call_id=call.id, client=FakeBkash().client()
    )
    await db.commit()

    # The provider says the payment was never completed, whatever the browser said.
    pending = FakeBkash(query_status="Initiated")
    outcome = await payments.handle_callback(db, payment_id="PAY-1", client=pending.client())
    await db.commit()

    assert outcome.accepted is False
    refreshed = (await db.scalars(select(PaymentIntent).where(PaymentIntent.id == intent.id))).one()
    assert refreshed.status != "paid"
    assert refreshed.paid_at is None


@pytest.mark.asyncio
async def test_a_verified_completion_marks_paid_and_settles_the_promise(db, bkash_env):
    from app.trust import promises

    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    promise_rows = await promises.record_promises(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        detected=promises.detect_promises("I will refund the extra charge within 2 days."),
    )
    await db.commit()

    intent = await payments.create_intent(
        db,
        tenant_id=tenant.id,
        amount_bdt=1200,
        call_id=call.id,
        promise_id=promise_rows[0].id,
        client=FakeBkash(amount="1200.00").client(),
    )
    await db.commit()

    outcome = await payments.handle_callback(db, payment_id="PAY-1", client=FakeBkash(amount="1200.00").client())
    await db.commit()

    assert outcome.accepted is True and outcome.status == "paid"
    refreshed = (await db.scalars(select(PaymentIntent).where(PaymentIntent.id == intent.id))).one()
    assert refreshed.status == "paid"
    assert refreshed.provider_trx_id == "TRX12345"
    assert refreshed.paid_at is not None
    promise = (await db.scalars(select(type(promise_rows[0])).where(
        type(promise_rows[0]).id == promise_rows[0].id))).one()
    assert promise.status == "kept"


@pytest.mark.asyncio
async def test_a_completed_payment_for_the_wrong_amount_is_not_paid(db, bkash_env):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    intent = await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=5000, call_id=call.id, client=FakeBkash().client()
    )
    await db.commit()

    wrong = FakeBkash(amount="1.00")
    outcome = await payments.handle_callback(db, payment_id="PAY-1", client=wrong.client())
    await db.commit()

    assert outcome.accepted is False
    assert outcome.status == "amount_mismatch"
    refreshed = (await db.scalars(select(PaymentIntent).where(PaymentIntent.id == intent.id))).one()
    assert refreshed.status != "paid"


@pytest.mark.asyncio
async def test_a_repeated_callback_is_idempotent(db, bkash_env):
    tenant = await make_tenant(db)
    call = await make_call(db, tenant)
    await payments.create_intent(
        db, tenant_id=tenant.id, amount_bdt=900, call_id=call.id, client=FakeBkash(amount="900.00").client()
    )
    await db.commit()

    first = await payments.handle_callback(db, payment_id="PAY-1", client=FakeBkash(amount="900.00").client())
    await db.commit()
    second = await payments.handle_callback(db, payment_id="PAY-1", client=FakeBkash(amount="900.00").client())
    await db.commit()

    assert first.accepted and second.accepted
    assert second.already_paid is True
    rows = (await db.scalars(select(PaymentIntent).where(PaymentIntent.tenant_id == tenant.id))).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_an_unknown_payment_id_is_not_a_500(db, bkash_env):
    outcome = await payments.handle_callback(db, payment_id="PAY-NOPE", client=FakeBkash().client())
    assert outcome.accepted is False
    assert outcome.status == "unknown_payment"
