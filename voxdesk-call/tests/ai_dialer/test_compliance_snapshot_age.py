"""Offline tests for snapshot expiry and revalidation decisions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from app.ai_dialer.compliance.provider import CheckStatus
from app.ai_dialer.compliance.snapshots import ScreeningSnapshot, needs_refresh, stale_contacts


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 2, 1, tzinfo=timezone.utc)

    def test_age_boundary_and_provider_expiry(self) -> None:
        valid = ScreeningSnapshot("c", "federal", CheckStatus.PASS, self.now - timedelta(days=31))
        self.assertFalse(needs_refresh(valid, now=self.now))
        stale = ScreeningSnapshot("c", "federal", CheckStatus.PASS, self.now - timedelta(days=31, seconds=1))
        self.assertTrue(needs_refresh(stale, now=self.now))
        expired = ScreeningSnapshot("c", "federal", CheckStatus.PASS, self.now, self.now)
        self.assertTrue(needs_refresh(expired, now=self.now))

    def test_future_error_and_unsure_never_reused(self) -> None:
        for status, checked in ((CheckStatus.PASS, self.now + timedelta(seconds=1)),
                                (CheckStatus.ERROR, self.now), (CheckStatus.UNSURE, self.now),
                                (CheckStatus.SKIPPED_UNSUPPORTED_REGION, self.now)):
            with self.subTest(status=status):
                self.assertTrue(needs_refresh(ScreeningSnapshot("c", "x", status, checked), now=self.now))

    def test_stale_contact_set_and_invalid_input(self) -> None:
        snapshots = [ScreeningSnapshot("a", "x", CheckStatus.PASS, self.now),
                     ScreeningSnapshot("b", "x", CheckStatus.ERROR, self.now)]
        self.assertEqual(stale_contacts(snapshots, now=self.now), frozenset({"b"}))
        with self.assertRaises(ValueError):
            needs_refresh(snapshots[0], now=self.now, max_age_days=-1)
        with self.assertRaises(ValueError):
            needs_refresh(snapshots[0], now=datetime(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
