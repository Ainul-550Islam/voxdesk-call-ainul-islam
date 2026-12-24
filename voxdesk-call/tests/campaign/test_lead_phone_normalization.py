import unittest
from app.telephony.lead_phone_index import indexed_phone


class LeadPhoneNormalizationTests(unittest.TestCase):
    def test_preserves_legacy_nanp_fallback_and_international(self):
        self.assertEqual(indexed_phone("202-555-0123"), "+12025550123")
        self.assertEqual(indexed_phone("1 (202) 555-0123"), "+12025550123")
        self.assertEqual(indexed_phone("+44 20 7946 0958"), "+442079460958")

    def test_invalid_or_nonphone_endpoint_never_becomes_indexed_phone(self):
        for value in (None, "", "not a number", "sip:somewhere@example.com", "client:test"):
            with self.subTest(value=value):
                self.assertIsNone(indexed_phone(value))
        with self.assertRaises(ValueError):
            indexed_phone(123)


if __name__ == "__main__":
    unittest.main()
