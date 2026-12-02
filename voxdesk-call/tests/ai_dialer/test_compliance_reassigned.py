"""Fake-only tests for reassigned-number transport handoff."""
from __future__ import annotations

from datetime import date
import unittest

from app.ai_dialer.compliance.provider import CheckContext, CheckResult, CheckStatus
from app.ai_dialer.compliance.reassigned_numbers import ReassignedNumberProvider


class ReassignedTests(unittest.IsolatedAsyncioTestCase):
    async def test_consent_lookback_and_tenant_context(self) -> None:
        calls = []
        async def fake(phone, consent_date, ctx):
            calls.append((phone, consent_date, ctx.tenant_id))
            return CheckResult(CheckStatus.FAIL, reason="provider result")
        provider = ReassignedNumberProvider("fake", fake, today=lambda: date(2026, 1, 31))
        ctx = CheckContext("tenant", "env", consent_lookback_days=30, registry_region_eligible=True)
        result = await provider.check("+12025550123", ctx)
        self.assertEqual((result.status, result.reason), (CheckStatus.FAIL, "Reassigned number"))
        self.assertEqual(calls, [("+12025550123", date(2026, 1, 1), "tenant")])

    async def test_non_us_ca_skips_without_transport_and_mismatch_errors(self) -> None:
        async def forbidden(*args):
            self.fail("transport must not be called")
        provider = ReassignedNumberProvider("fake", forbidden, today=lambda: date(2026, 1, 31))
        outside = CheckContext("tenant", "env", registry_region_eligible=False)
        result = await provider.check("+17875550123", outside)
        self.assertEqual(result.status, CheckStatus.SKIPPED_UNSUPPORTED_REGION)
        self.assertEqual((await provider.check("+12025550123", outside)).status, CheckStatus.ERROR)
        self.assertEqual((await provider.check("not-a-number", outside)).status, CheckStatus.ERROR)

    async def test_bad_transport_response_is_error(self) -> None:
        async def bad(*args):
            return "pass"
        provider = ReassignedNumberProvider("fake", bad, today=lambda: date(2026, 1, 31))
        ctx = CheckContext("tenant", "env", registry_region_eligible=True)
        self.assertEqual((await provider.check("+12025550123", ctx)).status, CheckStatus.ERROR)


if __name__ == "__main__":
    unittest.main()
