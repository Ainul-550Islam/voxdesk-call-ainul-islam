from datetime import datetime, timezone
import unittest
from pydantic import ValidationError
from app.ai_dialer.schemas import CampaignCreate, CampaignUpdate, ComplianceChecksIn, LaunchIn, PacingIn


class CampaignSchemaTests(unittest.TestCase):
    def test_campaign_and_compliance_defaults(self):
        campaign = CampaignCreate(name=" Campaign ")
        self.assertEqual((campaign.name, campaign.type, campaign.timezone), ("Campaign", "standard", "America/Los_Angeles"))
        self.assertFalse(ComplianceChecksIn().internal_dnc)
        self.assertEqual(PacingIn(max_concurrency=10, provider_cps=1).provider_cps, 1)

    def test_schedule_and_confirmation_shapes(self):
        self.assertTrue(LaunchIn(timing="now", consent_confirmed=True).verify_new_us_numbers)
        self.assertEqual(LaunchIn(timing="scheduled", scheduled_at=datetime(2026, 1, 1, tzinfo=timezone.utc), consent_confirmed=True).timing, "scheduled")
        for kwargs in (dict(timing="now", consent_confirmed=1), dict(timing="now", consent_confirmed=False),
                       dict(timing="scheduled", consent_confirmed=True),
                       dict(timing="now", scheduled_at=datetime.now(timezone.utc), consent_confirmed=True),
                       dict(timing="scheduled", scheduled_at=datetime(2026, 1, 1), consent_confirmed=True)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                LaunchIn(**kwargs)

    def test_forbid_coercions_and_unknown_fields(self):
        for model, kwargs in ((CampaignCreate, dict(name="a", timezone="not/a-zone")),
                              (CampaignUpdate, dict(name="x", type="standard")),
                              (ComplianceChecksIn, dict(internal_dnc="true")),
                              (PacingIn, dict(max_concurrency=True, provider_cps=1))):
            with self.subTest(model=model), self.assertRaises(ValidationError):
                model(**kwargs)


if __name__ == "__main__":
    unittest.main()
