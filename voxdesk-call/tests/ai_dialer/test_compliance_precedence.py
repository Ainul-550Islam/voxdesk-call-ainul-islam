"""Offline precedence checks with fake providers, never a real provider."""
from __future__ import annotations

from datetime import datetime, timezone
import unittest

from app.ai_dialer.compliance.checks import CHECK_ORDER, ValidationState, run_contact_checks
from app.ai_dialer.compliance.provider import CheckContext, CheckResult, CheckStatus, ProviderRegistry


class FakeProvider:
    name = "fake"
    def __init__(self, name: str, calls: list[str]) -> None:
        self.check_name = name
        self.calls = calls
    async def check(self, phone_e164: str, ctx: CheckContext) -> CheckResult:
        self.calls.append(self.check_name)
        return CheckResult(CheckStatus.FAIL, reason=f"blocked:{self.check_name}")


class PrecedenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_of_multiple_failing_checks_wins(self) -> None:
        registry = ProviderRegistry()
        calls: list[str] = []
        for name in CHECK_ORDER:
            registry.register(name, FakeProvider(name, calls))
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        result = await run_contact_checks(phone_e164="+12025550123", context=CheckContext("tenant", "env"),
                                          enabled={name: True for name in CHECK_ORDER}, providers=registry,
                                          validation_started_at=now, now=now)
        self.assertEqual(result.state, ValidationState.ENROLL_FAILED)
        self.assertEqual(result.reason, "blocked:internal_dnc")
        self.assertEqual(calls, ["internal_dnc"])

    async def test_disabled_checks_do_not_execute(self) -> None:
        registry = ProviderRegistry()
        calls: list[str] = []
        registry.register("voip", FakeProvider("voip", calls))
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        result = await run_contact_checks(phone_e164="+12025550123", context=CheckContext("tenant", "env"),
                                          enabled={"voip": True}, providers=registry,
                                          validation_started_at=now, now=now)
        self.assertEqual(result.reason, "blocked:voip")
        self.assertEqual(calls, ["voip"])


if __name__ == "__main__":
    unittest.main()
