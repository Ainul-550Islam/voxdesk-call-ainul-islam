import unittest
from app.ai_dialer.filters import FilterTerm, matches_contact, validate_filter


class FilterTests(unittest.TestCase):
    def test_columns_custom_and_case_insensitive(self):
        record = {"status": "READY", "score": 42, "custom_fields": {"city": "Dhaka"}}
        terms = (FilterTerm("status", "=", "ready"), FilterTerm("score", "≥", "40"), FilterTerm("custom.city", "contains", "HA"))
        self.assertTrue(matches_contact(terms, record, allowed_fields=frozenset({"status", "score", "custom.city"})))
        self.assertFalse(matches_contact((FilterTerm("score", ">", "$40"),), record, allowed_fields=frozenset({"score"})))

    def test_missing_and_null_semantics(self):
        fields = frozenset({"custom.foo", "name"})
        self.assertTrue(matches_contact((FilterTerm("custom.foo", "not_exists"),), {"name": None}, allowed_fields=fields))
        self.assertFalse(matches_contact((FilterTerm("name", "≠", "x"),), {"name": None}, allowed_fields=fields))

    def test_every_term_validated_before_short_circuit(self):
        terms = (FilterTerm("status", "=", "no"), FilterTerm("secret", "=", "x"))
        with self.assertRaises(ValueError):
            matches_contact(terms, {"status": "yes"}, allowed_fields=frozenset({"status"}))
        with self.assertRaises(ValueError):
            validate_filter((FilterTerm("custom.", "exists"),), allowed_fields=frozenset({"custom."}))
        with self.assertRaises(ValueError):
            validate_filter((FilterTerm("status", "eval", "x"),), allowed_fields=frozenset({"status"}))


if __name__ == "__main__":
    unittest.main()
