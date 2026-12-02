"""Offline tests for required snapshot completeness, not call authorization."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from app.ai_dialer.compliance.provider import CheckStatus
from app.ai_dialer.compliance.snapshot_gate import assess_required_snapshots
from app.ai_dialer.compliance.snapshots import ScreeningSnapshot


class SnapshotGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        self.fresh = ScreeningSnapshot("contact", "federal", CheckStatus.PASS, self.now)

    def test_complete_fresh_and_missing(self) -> None:
        result = assess_required_snapshots(contact_id="contact", required_checks=frozenset({"federal"}),
                                           snapshots=[self.fresh], now=self.now)
        self.assertTrue(result.complete_and_fresh)
        missing = assess_required_snapshots(contact_id="contact", required_checks=frozenset({"federal", "state"}),
                                            snapshots=[self.fresh], now=self.now)
        self.assertFalse(missing.complete_and_fresh)
        self.assertEqual(missing.reasons, ("missing:state",))

    def test_expired_or_nonpassing_needs_refresh(self) -> None:
        stale = ScreeningSnapshot("contact", "federal", CheckStatus.PASS, self.now - timedelta(days=32))
        result = assess_required_snapshots(contact_id="contact", required_checks=frozenset({"federal"}),
                                           snapshots=[stale], now=self.now)
        self.assertEqual(result.reasons, ("refresh:federal",))

    def test_cross_contact_and_duplicate_rejected(self) -> None:
        with self.assertRaises(ValueError):
            assess_required_snapshots(contact_id="other", required_checks=frozenset({"federal"}),
                                      snapshots=[self.fresh], now=self.now)
        with self.assertRaises(ValueError):
            assess_required_snapshots(contact_id="contact", required_checks=frozenset({"federal"}),
                                      snapshots=[self.fresh, self.fresh], now=self.now)


if __name__ == "__main__":
    unittest.main()
