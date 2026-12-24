import math
import unittest
from pydantic import ValidationError
from app.ai_dialer.schemas import ContactFilter, FilterTermIn, LaunchIn, MetricIn, OutcomeIn, DestinationIn


class SchemaSecurityTests(unittest.TestCase):
    def test_forbid_extra_and_nonfinite(self):
        with self.assertRaises(ValidationError):
            LaunchIn(timing="now", consent_confirmed=True, tenant_id="override")
        for bad in (math.inf, -math.inf, math.nan):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                FilterTermIn(field="score", op=">", value=bad)
        with self.assertRaises(ValidationError):
            MetricIn(variable="score", op="eval", value=1)

    def test_field_values_have_explicit_types_and_limits(self):
        with self.assertRaises(ValidationError):
            ContactFilter(source="filter", terms=[FilterTermIn(field="x", op="exists")] * 101)
        with self.assertRaises(ValidationError):
            FilterTermIn(field="score", op="=", value={"sql": "raw"})
        with self.assertRaises(ValidationError):
            OutcomeIn(id="o", name="X", condition_type="prompt", prompt="", destination=DestinationIn(type="end"))


if __name__ == "__main__":
    unittest.main()
