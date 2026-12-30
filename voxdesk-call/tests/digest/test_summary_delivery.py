"""P21: a failed or refused digest send is counted as failed; it never aborts the other destinations."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.auth.identity.exceptions import EmailDeliveryError
from app.digest import summaries
from app.messaging.sms import SmsNotConfiguredError


def _pref(channel: str, destination: str):
    return SimpleNamespace(channel=channel, destination=destination, verified=True, enabled=True)


@pytest.mark.asyncio
async def test_email_provider_failure_returns_false(monkeypatch):
    async def boom(**_kwargs):
        raise EmailDeliveryError("provider rejected")

    monkeypatch.setattr(summaries, "_send_email", boom)
    ok = await summaries.deliver(
        None, tenant_id=uuid.uuid4(), pref=_pref("email", "owner@example.com"), subject="s", body="b"
    )
    assert ok is False


@pytest.mark.asyncio
async def test_sms_without_configured_provider_returns_false(monkeypatch):
    async def not_configured(*_args, **_kwargs):
        raise SmsNotConfiguredError("NOT_CONFIGURED: twilio sms")

    monkeypatch.setattr(summaries, "_send_sms_like", not_configured)
    ok = await summaries.deliver(
        None, tenant_id=uuid.uuid4(), pref=_pref("sms", "+8801712345678"), subject="s", body="b"
    )
    assert ok is False


@pytest.mark.asyncio
async def test_one_failed_destination_does_not_stop_the_others(monkeypatch):
    async def fail_sms(*_args, **_kwargs):
        raise SmsNotConfiguredError("NOT_CONFIGURED")

    async def ok_email(**_kwargs):
        return True

    monkeypatch.setattr(summaries, "_send_sms_like", fail_sms)
    monkeypatch.setattr(summaries, "_send_email", ok_email)

    prefs = [_pref("sms", "+8801712345678"), _pref("email", "owner@example.com")]
    sent = failed = 0
    for pref in prefs:
        if await summaries.deliver(None, tenant_id=uuid.uuid4(), pref=pref, subject="s", body="b"):
            sent += 1
        else:
            failed += 1
    assert (sent, failed) == (1, 1)
