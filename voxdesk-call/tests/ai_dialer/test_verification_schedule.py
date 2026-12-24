"""Offline tests for verification scheduling, not provider verification."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo

from app.ai_dialer.numbers.verification_gate import schedule_verification


class VerificationScheduleTests(unittest.TestCase):
    def test_new_us_number_delays_to_seven_elapsed_days(self) -> None:
        zone = ZoneInfo("America/New_York")
        purchased = datetime(2026, 3, 7, 12, tzinfo=zone)
        result = schedule_verification(requested_start=purchased, purchased_at=purchased,
                                       country="US", newly_purchased=True, verify_first=True)
        self.assertTrue(result.delayed)
        self.assertTrue(result.verification_required)
        self.assertEqual(result.start_at.astimezone(timezone.utc) - purchased.astimezone(timezone.utc), timedelta(days=7))

    def test_skip_non_us_and_already_late(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        skipped = schedule_verification(requested_start=now, purchased_at=now,
                                        country="US", newly_purchased=True, verify_first=False)
        self.assertFalse(skipped.verification_required)
        ca = schedule_verification(requested_start=now, purchased_at=now,
                                   country="CA", newly_purchased=True, verify_first=True)
        self.assertFalse(ca.delayed)
        later = schedule_verification(requested_start=now + timedelta(days=10), purchased_at=now,
                                      country="US", newly_purchased=True, verify_first=True)
        self.assertTrue(later.verification_required)
        self.assertFalse(later.delayed)

    def test_rejects_naive_or_bad_country(self) -> None:
        now = datetime.now(timezone.utc)
        with self.assertRaises(ValueError):
            schedule_verification(requested_start=datetime(2026, 1, 1), purchased_at=now,
                                  country="US", newly_purchased=True, verify_first=True)
        with self.assertRaises(ValueError):
            schedule_verification(requested_start=now, purchased_at=now,
                                  country="XX", newly_purchased=True, verify_first=True)


if __name__ == "__main__":
    unittest.main()
