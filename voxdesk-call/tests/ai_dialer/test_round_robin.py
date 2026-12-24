"""Offline round-robin selection tests; no provider calls."""
from __future__ import annotations

import unittest

from app.ai_dialer.numbers.pool_types import PoolNumber
from app.ai_dialer.numbers.round_robin import choose_round_robin


class RoundRobinTests(unittest.TestCase):
    def test_rotation_and_sticky_assignment(self) -> None:
        pool = (PoolNumber("a"), PoolNumber("b"), PoolNumber("c"))
        cursor = 0
        choices = []
        for _ in range(4):
            selection = choose_round_robin(pool, cursor=cursor)
            choices.append(selection.number_id)
            cursor = selection.next_cursor
        self.assertEqual(choices, ["a", "b", "c", "a"])
        sticky = choose_round_robin(pool, cursor=cursor, assigned_id="b")
        self.assertEqual((sticky.number_id, sticky.next_cursor, sticky.sticky), ("b", cursor, True))

    def test_unavailable_assignment_gets_replaced(self) -> None:
        pool = (PoolNumber("a", available=False), PoolNumber("b"))
        result = choose_round_robin(pool, cursor=0, assigned_id="a")
        self.assertEqual((result.number_id, result.next_cursor, result.sticky), ("b", 1, False))
        result = choose_round_robin((PoolNumber("a", available=False),), cursor=4)
        self.assertEqual((result.number_id, result.next_cursor), (None, 4))

    def test_invalid_pool_and_cursor(self) -> None:
        with self.assertRaises(ValueError):
            choose_round_robin((PoolNumber("a"), PoolNumber("a")), cursor=0)
        with self.assertRaises(ValueError):
            choose_round_robin((PoolNumber("a"),), cursor=True)
        with self.assertRaises(ValueError):
            choose_round_robin((PoolNumber("a"),), cursor=-1)
        with self.assertRaises(ValueError):
            choose_round_robin((PoolNumber("a", is_default=True), PoolNumber("b", is_default=True)), cursor=0)


if __name__ == "__main__":
    unittest.main()
