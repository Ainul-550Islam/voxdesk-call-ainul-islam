"""Offline calculator tests; estimates are not charges or capacity proof."""
from __future__ import annotations

from decimal import Decimal
import unittest

from app.ai_dialer.numbers.estimates import estimate


class NumberEstimatesTests(unittest.TestCase):
    def arguments(self) -> dict:
        return {
            "first_node_is_call": True, "first_node_has_agent": True,
            "contacts": 100, "concurrency": 10, "provider_cps": "2",
            "answer_rate": "0.2", "avg_answered_minutes": "20",
            "avg_unanswered_minutes": "1", "agent_price_per_minute": "0.10",
            "telephony_price_per_minute": "0.02",
        }

    def test_estimate_uses_weighted_occupancy_and_cost(self) -> None:
        result = estimate(**self.arguments())
        self.assertIsNotNone(result)
        self.assertEqual(result.calls_per_hour, Decimal(125))
        self.assertEqual(result.duration_seconds, 2880)
        self.assertEqual(result.estimated_cost_usd, Decimal("49.600"))

    def test_missing_first_call_or_agent_returns_none(self) -> None:
        args = self.arguments()
        args["first_node_is_call"] = False
        self.assertIsNone(estimate(**args))
        args["first_node_is_call"] = True
        args["first_node_has_agent"] = False
        self.assertIsNone(estimate(**args))

    def test_zero_capacity_does_not_invent_a_duration(self) -> None:
        args = self.arguments()
        args["provider_cps"] = 0
        result = estimate(**args)
        self.assertEqual(result.calls_per_hour, Decimal(0))
        self.assertIsNone(result.duration_seconds)
        args["contacts"] = 0
        self.assertEqual(estimate(**args).duration_seconds, 0)

    def test_nonfinite_negative_or_out_of_range_values_fail(self) -> None:
        for field, value in (("provider_cps", "NaN"), ("answer_rate", "Infinity"),
                             ("answer_rate", "1.1"), ("telephony_price_per_minute", -1),
                             ("avg_unanswered_minutes", 0), ("contacts", True)):
            args = self.arguments()
            args[field] = value
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    estimate(**args)


if __name__ == "__main__":
    unittest.main()
