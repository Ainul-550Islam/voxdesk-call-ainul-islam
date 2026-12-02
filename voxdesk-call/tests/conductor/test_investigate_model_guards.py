import unittest
import uuid
from app.core.errors import BadRequestError
from app.services.conductor_investigate_service import _model_claims


class ModelGuardTests(unittest.TestCase):
    def test_missing_citations_fabricated_ids_extras_and_unbounded_claims_rejected(self):
        known = str(uuid.uuid4())
        invalid = [None, {}, {"claims": None}, {"claims": [], "sql": "SELECT"},
                   {"claims": [{"text": "x", "call_ids": []}]},
                   {"claims": [{"text": "x", "call_ids": [str(uuid.uuid4())]}]},
                   {"claims": [{"text": "x", "call_ids": [known, known]}]},
                   {"claims": [{"text": "x", "call_ids": [known], "other": 1}]},
                   {"claims": [{"text": "x" * 501, "call_ids": [known]}]},
                   {"claims": [{"text": "x", "call_ids": [known]}] * 11},
                   {"claims": [{"text": f"call {uuid.uuid4()}", "call_ids": [known]}]}]
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(BadRequestError):
                    _model_claims(value, {known})

    def test_pii_pattern_in_claim_is_redacted_but_claim_not_proven(self):
        known = str(uuid.uuid4())
        claims = _model_claims({"claims": [{"text": "Email person@example.org", "call_ids": [known]}]}, {known})
        self.assertNotIn("person@example.org", claims[0]["text"])
        self.assertFalse(claims[0]["truth_verified"])
