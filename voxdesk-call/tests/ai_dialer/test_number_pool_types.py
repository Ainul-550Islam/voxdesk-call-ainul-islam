"""Validation of pure pool snapshot types, not database pool enforcement."""
from __future__ import annotations

import unittest

from app.ai_dialer.numbers.pool_types import PoolNumber, validate_pool


class PoolTypeTests(unittest.TestCase):
    def test_empty_or_valid_pool(self) -> None:
        validate_pool(())
        validate_pool((PoolNumber("a", region="us-ny", is_default=True), PoolNumber("b")))

    def test_rejects_empty_identifiers_and_invalid_flags(self) -> None:
        for args in ({"id": ""}, {"id": "a", "region": " "}, {"id": "a", "available": 1}):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    PoolNumber(**args)

    def test_rejects_duplicate_ids_and_defaults(self) -> None:
        with self.assertRaises(ValueError):
            validate_pool((PoolNumber("a"), PoolNumber("a")))
        with self.assertRaises(ValueError):
            validate_pool((PoolNumber("a", is_default=True), PoolNumber("b", is_default=True)))
        with self.assertRaises(ValueError):
            validate_pool([PoolNumber("a")])


if __name__ == "__main__":
    unittest.main()
