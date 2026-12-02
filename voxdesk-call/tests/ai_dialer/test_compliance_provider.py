"""Offline tests for scoped compliance provider contracts."""
from __future__ import annotations

import unittest

from app.ai_dialer.compliance.provider import CheckContext, CheckResult, CheckStatus, ProviderRegistry


class ProviderTests(unittest.TestCase):
    def test_context_requires_scope_and_redacts_san_from_repr(self) -> None:
        ctx = CheckContext("tenant", "env", san_reference="sensitive-test-value")
        self.assertNotIn("sensitive-test-value", repr(ctx))
        with self.assertRaises(ValueError):
            CheckContext("", "env")
        with self.assertRaises(ValueError):
            CheckContext("tenant", "env", consent_lookback_days=True)

    def test_result_validation(self) -> None:
        CheckResult(CheckStatus.PASS)
        with self.assertRaises(ValueError):
            CheckResult(CheckStatus.FAIL)
        with self.assertRaises(ValueError):
            CheckResult(CheckStatus.PASS, raw_hash="bad")
        with self.assertRaises(ValueError):
            CheckResult("pass")

    def test_registry_rejects_duplicate_or_invalid_providers(self) -> None:
        class Fake:
            name = "fake"
            async def check(self, phone_e164, ctx):
                return CheckResult(CheckStatus.PASS)
        registry = ProviderRegistry()
        provider = Fake()
        registry.register("internal_dnc", provider)
        self.assertIs(registry.get("internal_dnc"), provider)
        self.assertIsNone(registry.get("missing"))
        with self.assertRaises(ValueError):
            registry.register("internal_dnc", provider)
        with self.assertRaises(ValueError):
            registry.register("another", object())


if __name__ == "__main__":
    unittest.main()
