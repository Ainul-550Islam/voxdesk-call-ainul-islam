"""Offline snapshot tests; these are not atomic capacity or CPS gate tests."""
from __future__ import annotations

import unittest

from app.ai_dialer.numbers.pacing import effective_limits, evaluate_pacing


class PacingTests(unittest.TestCase):
    def args(self) -> dict:
        return {
            "channel": "call", "workspace_limit": 10, "reserved_inbound": 3,
            "campaign_limit": 8, "campaign_active_calls": 2,
            "workspace_active_outbound_calls": 4, "workspace_active_total_calls": 5,
            "cps_available": True,
        }

    def test_effective_cap_respects_reserve_and_default(self) -> None:
        self.assertEqual(effective_limits(workspace_limit=10, reserved_inbound=3, campaign_limit=8), 7)
        self.assertEqual(effective_limits(workspace_limit=10, reserved_inbound=3, campaign_limit=None), 5)
        self.assertEqual(effective_limits(workspace_limit=10, reserved_inbound=8, campaign_limit=None), 2)

    def test_each_cap_waits_without_consuming_an_attempt(self) -> None:
        for updates, reason in (
            ({"campaign_active_calls": 7, "workspace_active_outbound_calls": 7, "workspace_active_total_calls": 7}, "campaign_capacity"),
            ({"workspace_active_outbound_calls": 7, "workspace_active_total_calls": 7}, "workspace_outbound_capacity"),
            ({"workspace_active_total_calls": 10}, "workspace_total_capacity"),
            ({"cps_available": False}, "provider_cps"),
        ):
            args = self.args()
            args.update(updates)
            with self.subTest(reason=reason):
                result = evaluate_pacing(**args)
                self.assertFalse(result.within_limits)
                self.assertEqual(result.reason, reason)
                self.assertFalse(result.consumes_attempt_while_waiting)

    def test_sms_does_not_use_call_cps_or_call_capacity(self) -> None:
        args = self.args()
        args.update(channel="sms", campaign_active_calls=7, workspace_active_outbound_calls=7,
                    workspace_active_total_calls=10, cps_available=False)
        self.assertTrue(evaluate_pacing(**args).within_limits)

    def test_invalid_counts_fail(self) -> None:
        args = self.args()
        args.update(workspace_active_outbound_calls=6, workspace_active_total_calls=5)
        with self.assertRaises(ValueError):
            evaluate_pacing(**args)
        with self.assertRaises(ValueError):
            effective_limits(workspace_limit=1, reserved_inbound=2, campaign_limit=None)


if __name__ == "__main__":
    unittest.main()
