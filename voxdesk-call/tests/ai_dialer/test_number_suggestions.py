"""Offline tests for number purchase suggestions; never purchases numbers."""
from __future__ import annotations

import unittest

from app.ai_dialer.numbers.suggest import RegionDemand, auto_fill, suggested_count


class NumberSuggestionTests(unittest.TestCase):
    def test_count_rounds_up_and_has_minimum(self) -> None:
        self.assertEqual([suggested_count(n) for n in (0, 1, 50, 51, 100, 101)], [1, 1, 1, 2, 2, 3])
        for value in (-1, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    suggested_count(value)

    def test_auto_fill_subtracts_existing_and_omits_empty(self) -> None:
        demands = (RegionDemand("ny", "US", "212", 101), RegionDemand("none", "US", "415", 0))
        plan = auto_fill(demands, provider="twilio", already_owned_and_planned=2, existing_by_region={"ny": 2})
        self.assertEqual(len(plan), 1)
        self.assertEqual((plan[0].region, plan[0].quantity, plan[0].kind), ("ny", 1, "local"))

    def test_rejects_cap_and_provider_country_constraints(self) -> None:
        with self.assertRaises(ValueError):
            auto_fill((RegionDemand("ny", "US", "212", 100),), provider="twilio", already_owned_and_planned=499)
        with self.assertRaises(ValueError):
            auto_fill((RegionDemand("toronto", "CA", "416", 10),), provider="telnyx")
        with self.assertRaises(ValueError):
            auto_fill((RegionDemand("ny", "US", "212", 10),), provider="unknown")

    def test_rejects_ambiguous_or_inconsistent_inputs(self) -> None:
        demand = RegionDemand("ny", "US", "212", 1)
        with self.assertRaises(ValueError):
            auto_fill((demand, demand), provider="twilio")
        with self.assertRaises(ValueError):
            auto_fill((RegionDemand("ny", "US", "１２３", 1),), provider="twilio")
        with self.assertRaises(ValueError):
            auto_fill((demand,), provider="twilio", already_owned_and_planned=1, existing_by_region={"ny": 2})


if __name__ == "__main__":
    unittest.main()
