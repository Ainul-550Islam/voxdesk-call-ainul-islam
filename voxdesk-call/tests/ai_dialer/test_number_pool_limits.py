import unittest
from app.ai_dialer.numbers.pool import NumberItem, NumberRole, validate_pool, validate_removal


class NumberPoolLimitTests(unittest.TestCase):
    def setUp(self):
        self.default = NumberItem("owned", NumberRole.OWNED, "US", "local", "twilio", sms_enabled=True, is_default=True)

    def check(self, items, sms=False, canada=False):
        return validate_pool(items, has_sms_node=sms, destinations_include_canada=canada)

    def test_count_includes_planned_quantities_and_last_removal(self):
        planned = NumberItem("planned", NumberRole.PLANNED, "US", "local", "twilio", quantity=499)
        self.assertIsNone(self.check((self.default, planned)))
        over = NumberItem("planned", NumberRole.PLANNED, "US", "local", "twilio", quantity=500)
        self.assertEqual(self.check((self.default, over)).code, "pool_limit")
        self.assertEqual(validate_removal((), has_sms_node=False, destinations_include_canada=False).code, "pool_empty")

    def test_sms_and_toll_free_restrictions(self):
        planned = NumberItem("planned", NumberRole.PLANNED, "US", "local", "twilio")
        self.assertEqual(self.check((self.default, planned), sms=True).code, "sms_planned_purchase")
        no_sms = NumberItem("x", NumberRole.OWNED, "US", "local", "twilio")
        self.assertEqual(self.check((self.default, no_sms), sms=True).code, "sms_unsupported")
        toll_free = NumberItem("x", NumberRole.OWNED, "US", "toll_free", "twilio")
        self.assertEqual(self.check((self.default, toll_free), canada=True).code, "toll_free_canada")

    def test_telnyx_purchase_guard_and_validation(self):
        planned = NumberItem("planned", NumberRole.PLANNED, "CA", "local", "telnyx")
        self.assertEqual(self.check((self.default, planned)).code, "telnyx_purchase_unsupported")
        with self.assertRaises(ValueError):
            NumberItem("x", NumberRole.OWNED, "US", "local", "twilio", quantity=2)
        self.assertEqual(self.check((self.default, self.default)).code, "duplicate_number")


if __name__ == "__main__":
    unittest.main()
