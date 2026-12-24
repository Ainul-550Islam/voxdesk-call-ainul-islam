import unittest
import uuid
from app.ai_dialer.events import CAMPAIGN_EVENTS, CONTACT_EVENTS, DialerEvent, EVENT_NAMES, payload_for


class DialerEventTests(unittest.TestCase):
    def test_exact_twelve_names_and_uuid_payloads(self):
        self.assertEqual(len(CAMPAIGN_EVENTS), 5)
        self.assertEqual(len(CONTACT_EVENTS), 7)
        self.assertEqual(EVENT_NAMES, {event.value for event in DialerEvent})
        campaign, contact = uuid.uuid4(), uuid.uuid4()
        self.assertEqual(payload_for(DialerEvent.CAMPAIGN_LAUNCHED, campaign_id=campaign), {"campaign_id": str(campaign)})
        self.assertEqual(payload_for(DialerEvent.CONTACT_ATTEMPTED, campaign_id=campaign, contact_id=contact), {"campaign_id": str(campaign), "contact_id": str(contact)})

    def test_wrong_payload_shapes_are_rejected(self):
        campaign = uuid.uuid4()
        with self.assertRaises(ValueError):
            payload_for(DialerEvent.CONTACT_FAILED, campaign_id=campaign)
        with self.assertRaises(ValueError):
            payload_for(DialerEvent.CAMPAIGN_PAUSED, campaign_id=campaign, contact_id=uuid.uuid4())
        with self.assertRaises(ValueError):
            payload_for("ai_dialer.campaign.paused", campaign_id=campaign)


if __name__ == "__main__":
    unittest.main()
