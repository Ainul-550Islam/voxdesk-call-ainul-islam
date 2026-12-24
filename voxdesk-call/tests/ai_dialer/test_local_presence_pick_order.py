"""Offline selection-order tests; caller supplies verified region mapping."""
from __future__ import annotations

import unittest

from app.ai_dialer.numbers.local_presence import choose_local_presence
from app.ai_dialer.numbers.pool_types import PoolNumber


class LocalPresenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pool = (
            PoolNumber("default", is_default=True),
            PoolNumber("regional-a", region="bay"),
            PoolNumber("regional-b", region="bay"),
            PoolNumber("other", region="other"),
        )

    def test_sticky_precedes_region_and_default(self) -> None:
        picked = choose_local_presence(self.pool, contact_region="bay", region_cursor=4, assigned_id="other")
        self.assertEqual((picked.number_id, picked.source, picked.next_region_cursor), ("other", "sticky", 4))

    def test_region_rotates_before_default(self) -> None:
        first = choose_local_presence(self.pool, contact_region="bay", region_cursor=0)
        second = choose_local_presence(self.pool, contact_region="bay", region_cursor=first.next_region_cursor)
        self.assertEqual((first.number_id, second.number_id), ("regional-a", "regional-b"))
        self.assertEqual((first.source, second.source), ("region", "region"))

    def test_no_nearest_region_fallback(self) -> None:
        fallback = choose_local_presence(self.pool, contact_region="missing", region_cursor=0)
        self.assertEqual((fallback.number_id, fallback.source), ("default", "default"))
        no_default = tuple(item for item in self.pool if not item.is_default)
        no_match = choose_local_presence(no_default, contact_region="missing", region_cursor=0)
        self.assertEqual((no_match.number_id, no_match.source), (None, "none"))

    def test_unknown_region_uses_default_and_unavailable_is_skipped(self) -> None:
        picked = choose_local_presence(self.pool, contact_region=None, region_cursor=8)
        self.assertEqual((picked.number_id, picked.next_region_cursor), ("default", 8))
        pool = (PoolNumber("unavailable", region="bay", available=False), PoolNumber("fallback", is_default=True))
        self.assertEqual(choose_local_presence(pool, contact_region="bay", region_cursor=0).number_id, "fallback")

    def test_bad_cursor_or_duplicate_ids_fails(self) -> None:
        with self.assertRaises(ValueError):
            choose_local_presence(self.pool, contact_region="bay", region_cursor=-1)
        with self.assertRaises(ValueError):
            choose_local_presence((PoolNumber("same"), PoolNumber("same")), contact_region="bay", region_cursor=0)


if __name__ == "__main__":
    unittest.main()
