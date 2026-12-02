from dataclasses import replace
import unittest
from app.ai_dialer.auto_enroll import CONTACT_LIMIT, EnrollDecision, IntakeSnapshot, decide_intake


class AutoEnrollTests(unittest.TestCase):
    def setUp(self):
        self.ready = IntakeSnapshot("auto_enroll", "running", 99999, True, False)

    def test_active_and_limit_including_failed(self):
        self.assertEqual(decide_intake(self.ready), EnrollDecision.ENROLL)
        self.assertEqual(decide_intake(replace(self.ready, campaign_status="paused")), EnrollDecision.ENROLL)
        self.assertEqual(decide_intake(replace(self.ready, total_contacts_including_failed=CONTACT_LIMIT)), EnrollDecision.CAP_REACHED)
        self.assertEqual(decide_intake(replace(self.ready, campaign_status="stopped")), EnrollDecision.CAMPAIGN_INACTIVE)

    def test_type_filter_and_existing(self):
        self.assertEqual(decide_intake(replace(self.ready, campaign_type="standard")), EnrollDecision.NOT_AUTO_ENROLL)
        self.assertEqual(decide_intake(replace(self.ready, matches_filter=False)), EnrollDecision.FILTER_NO_MATCH)
        self.assertEqual(decide_intake(replace(self.ready, already_present=True)), EnrollDecision.ALREADY_PRESENT)

    def test_unknown_or_ambiguous_types_rejected(self):
        for changes in ({"campaign_status": "mystery"}, {"matches_filter": 1}, {"total_contacts_including_failed": True}, {"total_contacts_including_failed": CONTACT_LIMIT + 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                decide_intake(replace(self.ready, **changes))


if __name__ == "__main__":
    unittest.main()
