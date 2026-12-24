"""Fake transport tests for the line-type decision adapter."""
from __future__ import annotations

import unittest

from app.ai_dialer.compliance.line_type import LineType, LineTypeProvider
from app.ai_dialer.compliance.provider import CheckContext, CheckStatus


class LineTypeTests(unittest.IsolatedAsyncioTestCase):
    async def test_mobile_is_never_filtered_by_landline_or_voip(self) -> None:
        async def lookup(phone, ctx):
            return LineType.MOBILE
        for blocked in (LineType.LANDLINE, LineType.VOIP):
            with self.subTest(blocked=blocked):
                provider = LineTypeProvider("fake", lookup, blocked_type=blocked)
                result = await provider.check("+12025550123", CheckContext("tenant", "env"))
                self.assertEqual(result.status, CheckStatus.PASS)
        with self.assertRaises(ValueError):
            LineTypeProvider("fake", lookup, blocked_type=LineType.MOBILE)

    async def test_block_unknown_and_invalid_response(self) -> None:
        async def landline(phone, ctx):
            return LineType.LANDLINE
        async def unknown(phone, ctx):
            return LineType.UNKNOWN
        async def malformed(phone, ctx):
            return "mobile"
        ctx = CheckContext("tenant", "env")
        self.assertEqual((await LineTypeProvider("fake", landline, blocked_type=LineType.LANDLINE).check("+12025550123", ctx)).status, CheckStatus.FAIL)
        self.assertEqual((await LineTypeProvider("fake", unknown, blocked_type=LineType.VOIP).check("+12025550123", ctx)).status, CheckStatus.UNSURE)
        self.assertEqual((await LineTypeProvider("fake", malformed, blocked_type=LineType.VOIP).check("+12025550123", ctx)).status, CheckStatus.ERROR)


if __name__ == "__main__":
    unittest.main()
