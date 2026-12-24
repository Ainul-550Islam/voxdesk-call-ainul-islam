"""Offline tests for daily spam-check eligibility and action policy."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from app.ai_dialer.numbers.spam_check import ReputationLabel, action_for, eligible_for_daily_check


class SpamCheckTests(unittest.TestCase):
    def test_sunday_through_thursday_only_for_us(self) -> None:
        sunday = datetime(2026, 1, 4, 12, tzinfo=timezone.utc)
        self.assertEqual(
            [eligible_for_daily_check(country="US", local_now=sunday + timedelta(days=i)) for i in range(7)],
            [True, True, True, True, True, False, False],
        )
        self.assertFalse(eligible_for_daily_check(country="CA", local_now=sunday))
        self.assertFalse(eligible_for_daily_check(country="OTHER", local_now=sunday))

    def test_flagged_action_never_automatically_swaps_number(self) -> None:
        alert = action_for(ReputationLabel.FLAGGED)
        self.assertTrue(alert.alert)
        self.assertFalse(alert.quarantine)
        quarantine = action_for(ReputationLabel.FLAGGED, spam_action="quarantine")
        self.assertTrue(quarantine.alert)
        self.assertTrue(quarantine.quarantine)
        self.assertTrue(action_for(ReputationLabel.UNKNOWN).alert)
        self.assertFalse(action_for(ReputationLabel.UNKNOWN).quarantine)
        self.assertFalse(action_for(ReputationLabel.CLEAN).alert)

    def test_bad_inputs_fail_closed(self) -> None:
        with self.assertRaises(ValueError):
            eligible_for_daily_check(country="US", local_now=datetime(2026, 1, 4))
        with self.assertRaises(ValueError):
            eligible_for_daily_check(country="ZZ", local_now=datetime.now(timezone.utc))
        with self.assertRaises(ValueError):
            action_for("flagged")
        with self.assertRaises(ValueError):
            action_for(ReputationLabel.FLAGGED, spam_action="swap")


if __name__ == "__main__":
    unittest.main()
