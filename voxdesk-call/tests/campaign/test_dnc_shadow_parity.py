import unittest
from app.telephony.dnc import DncVerdict
from app.telephony.dnc_indexed_shadow import ShadowObservation
from app.telephony.dnc_shadow_parity import compare_shadow


class ShadowParityTests(unittest.TestCase):
    def test_false_negative_positive_and_no_dial_authority(self):
        a, b = "+12025550123", "+12025550124"
        legacy = {a: DncVerdict(True, "lead_dnc", a, lead_dnc=True), b: DncVerdict(False, None, b)}
        shadow = {a: ShadowObservation(a, False, False, False, False), b: ShadowObservation(b, True, False, False, False)}
        report = compare_shadow(legacy, shadow)
        self.assertEqual((report.compared, report.false_negatives, report.false_positives, report.component_mismatches), (2, 1, 1, 2))
        self.assertFalse(report.cutover_authorized)
        self.assertNotIn(a, repr(report))

    def test_missing_or_wrong_identity_fails(self):
        p = "+12025550123"
        with self.assertRaises(ValueError):
            compare_shadow({p: DncVerdict(False, None, p)}, {})
        with self.assertRaises(ValueError):
            compare_shadow({p: DncVerdict(False, None, p)}, {p: ShadowObservation("other", False, False, False, False)})
        self.assertFalse(compare_shadow({}, {}).cutover_authorized)


if __name__ == "__main__":
    unittest.main()
