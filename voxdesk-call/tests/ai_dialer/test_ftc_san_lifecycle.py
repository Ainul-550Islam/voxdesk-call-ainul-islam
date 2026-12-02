"""Offline SAN state tests; no FTC verification, persistence or credentials."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from app.ai_dialer.compliance.sans import (
    SanState, SanStatus, accept_verification, begin_verification,
    credentials_changed, expire_if_due, is_usable, reject_verification,
)


class SanLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def test_pending_verified_expired_reverified(self) -> None:
        pending = begin_verification(SanState())
        verified = accept_verification(pending, generation=pending.generation,
                                       checked_at=self.now, expires_at=self.now + timedelta(days=1))
        self.assertTrue(is_usable(verified, now=self.now))
        expired = expire_if_due(verified, now=self.now + timedelta(days=1))
        self.assertEqual(expired.status, SanStatus.EXPIRED)
        self.assertFalse(is_usable(expired, now=self.now + timedelta(days=1)))
        again = begin_verification(expired)
        self.assertGreater(again.generation, verified.generation)

    def test_san_change_invalidates_old_confirmation(self) -> None:
        pending = begin_verification(SanState())
        changed = credentials_changed(pending)
        self.assertEqual(changed.status, SanStatus.NOT_SET)
        newer = begin_verification(changed)
        with self.assertRaises(ValueError):
            accept_verification(newer, generation=pending.generation, checked_at=self.now,
                                expires_at=self.now + timedelta(days=1))
        self.assertFalse(is_usable(newer, now=self.now))

    def test_rejected_can_retry_and_bad_times_fail(self) -> None:
        pending = begin_verification(SanState())
        rejected = reject_verification(pending, generation=pending.generation)
        self.assertEqual(begin_verification(rejected).status, SanStatus.PENDING)
        with self.assertRaises(ValueError):
            accept_verification(pending, generation=pending.generation,
                                checked_at=self.now, expires_at=self.now)
        with self.assertRaises(ValueError):
            is_usable(pending, now=datetime(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
