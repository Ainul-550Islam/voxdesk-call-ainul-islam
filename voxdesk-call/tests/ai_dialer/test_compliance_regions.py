"""Offline libphonenumber region examples, not regulatory or location proof."""
from __future__ import annotations

import unittest

from app.ai_dialer.compliance.regions import classify_phone


class ComplianceRegionsTests(unittest.TestCase):
    def test_us_and_canada_have_distinct_registry_applicability(self) -> None:
        us = classify_phone("+12025550123")
        ca = classify_phone("+14165550123")
        self.assertTrue(us.valid and us.nanp_us_ca_screen_eligible and us.us_registry_eligible)
        self.assertEqual(us.country, "US")
        self.assertTrue(ca.valid and ca.nanp_us_ca_screen_eligible)
        self.assertFalse(ca.us_registry_eligible)
        self.assertEqual(ca.country, "CA")
        self.assertTrue(us.timezones)
        self.assertTrue(ca.timezones)

    def test_other_nanp_and_non_nanp_do_not_get_us_ca_screening(self) -> None:
        for phone in ("+17875550123", "+18765550123", "+442079460018"):
            with self.subTest(phone=phone):
                result = classify_phone(phone)
                self.assertTrue(result.valid)
                self.assertFalse(result.nanp_us_ca_screen_eligible)
                self.assertFalse(result.us_registry_eligible)

    def test_invalid_or_ambiguous_input_fails_closed(self) -> None:
        for phone in ("2025550123", "+1", "client:test", "+1202abc0123", ""):
            with self.subTest(phone=phone):
                result = classify_phone(phone)
                self.assertFalse(result.valid)
                self.assertFalse(result.nanp_us_ca_screen_eligible)


if __name__ == "__main__":
    unittest.main()
