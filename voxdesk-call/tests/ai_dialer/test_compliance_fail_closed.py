"""Offline negative controls for outage, ambiguity, expiry and cancellation."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import unittest

from app.ai_dialer.compliance.checks import ValidationState, run_contact_checks
from app.ai_dialer.compliance.provider import CheckContext, CheckResult, CheckStatus, ProviderRegistry


class Fake:
    name = "fake"
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error
    async def check(self, phone_e164, ctx):
        if self.error:
            raise self.error
        return self.result


class FailClosedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.context = CheckContext("tenant", "environment")

    async def call(self, registry, *, started=None, ctx=None, enabled=None):
        return await run_contact_checks(phone_e164="+12025550123", context=ctx or self.context,
            enabled=enabled or {"internal_dnc": True}, providers=registry,
            validation_started_at=started or self.now, now=self.now)

    async def test_missing_or_exception_stays_validating(self) -> None:
        result = await self.call(ProviderRegistry())
        self.assertEqual(result.state, ValidationState.VALIDATING)
        self.assertEqual(result.retry_at, self.now + timedelta(minutes=10))
        registry = ProviderRegistry()
        registry.register("internal_dnc", Fake(error=RuntimeError("failure")))
        result = await self.call(registry)
        self.assertEqual(result.state, ValidationState.VALIDATING)

    async def test_validation_at_24_hours_fails_before_provider(self) -> None:
        registry = ProviderRegistry()
        registry.register("internal_dnc", Fake(result=CheckResult(CheckStatus.PASS)))
        result = await self.call(registry, started=self.now - timedelta(hours=24))
        self.assertEqual((result.state, result.reason), (ValidationState.ENROLL_FAILED, "Validation timed out"))
        self.assertEqual(result.observations, ())

    async def test_explicit_unsure_is_distinct_from_outage(self) -> None:
        registry = ProviderRegistry()
        registry.register("litigator", Fake(result=CheckResult(CheckStatus.UNSURE)))
        result = await self.call(registry, enabled={"litigator": True})
        self.assertEqual(result.state, ValidationState.ENROLLED)
        self.assertEqual(result.observations[0][1], CheckStatus.UNSURE)
        registry = ProviderRegistry()
        registry.register("internal_dnc", Fake(result=CheckResult(CheckStatus.UNSURE)))
        self.assertEqual((await self.call(registry)).state, ValidationState.VALIDATING)
        registry = ProviderRegistry()
        registry.register("internal_dnc", Fake(result=CheckResult(CheckStatus.ERROR)))
        self.assertEqual((await self.call(registry)).state, ValidationState.VALIDATING)

    async def test_unsupported_region_skip_requires_explicit_scope(self) -> None:
        registry = ProviderRegistry()
        registry.register("litigator", Fake(result=CheckResult(CheckStatus.SKIPPED_UNSUPPORTED_REGION)))
        enabled = {"litigator": True}
        self.assertEqual((await self.call(registry, enabled=enabled)).state, ValidationState.VALIDATING)
        ctx = CheckContext("tenant", "environment", registry_region_eligible=False)
        self.assertEqual((await self.call(registry, ctx=ctx, enabled=enabled)).state, ValidationState.ENROLLED)

    async def test_cancellation_propagates(self) -> None:
        registry = ProviderRegistry()
        registry.register("internal_dnc", Fake(error=asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await self.call(registry)

    async def test_registry_scrub_needs_coverage_enabled(self) -> None:
        with self.assertRaises(ValueError):
            await self.call(ProviderRegistry(), enabled={"federal_dnc": True})


if __name__ == "__main__":
    unittest.main()
