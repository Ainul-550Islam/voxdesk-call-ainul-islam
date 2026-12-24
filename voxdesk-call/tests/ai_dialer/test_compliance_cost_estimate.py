"""Offline screening-cost arithmetic tests, not provider price validation."""
from __future__ import annotations

from decimal import Decimal
import unittest

from app.ai_dialer.compliance.cost_estimate import screening_cost


class ScreeningCostTests(unittest.TestCase):
    def test_internal_is_free_and_external_prices_explicit(self) -> None:
        result = screening_cost(counts={"internal_dnc": 100, "line_type": 50}, prices_usd={"line_type": "0.01"})
        self.assertEqual(result.by_check["internal_dnc"], Decimal(0))
        self.assertEqual(result.total_usd, Decimal("0.50"))
        with self.assertRaises(TypeError):
            result.by_check["line_type"] = Decimal(0)

    def test_missing_prices_and_invalid_inputs_rejected(self) -> None:
        with self.assertRaises(ValueError):
            screening_cost(counts={"line_type": 1}, prices_usd={})
        with self.assertRaises(ValueError):
            screening_cost(counts={"internal_dnc": 2}, prices_usd={"internal_dnc": 1})
        with self.assertRaises(ValueError):
            screening_cost(counts={"line_type": 1}, prices_usd={"line_type": "NaN"})
        with self.assertRaises(ValueError):
            screening_cost(counts={"line_type": True}, prices_usd={"line_type": 0})


if __name__ == "__main__":
    unittest.main()
