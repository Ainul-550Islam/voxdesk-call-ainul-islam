from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo

from app.ai_dialer.callbacks import InboundCallbackCandidate, inbound_callback_agent, plan_callback, requested_callback_at
from app.ai_dialer.calling_window import CallingWindow, Window


class CallbackTests(unittest.TestCase):
    def setUp(self):
        self.schedule = CallingWindow({i: (Window(540, 1080),) for i in range(7)})
        self.zone = ZoneInfo("America/New_York")
        self.now = datetime(2026, 1, 5, 23, tzinfo=timezone.utc)

    def test_explicit_outside_window_and_fallback(self):
        explicit = self.now + timedelta(hours=2)
        self.assertEqual(plan_callback(now=self.now, explicit_at=explicit, schedule=self.schedule, contact_zone=self.zone), explicit)
        self.assertEqual(plan_callback(now=self.now, explicit_at=None, schedule=self.schedule, contact_zone=self.zone),
                         datetime(2026, 1, 7, 14, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            plan_callback(now=self.now, explicit_at=self.now - timedelta(seconds=1), schedule=self.schedule, contact_zone=self.zone)

    def test_dst_ambiguity_and_nonexistent_time(self):
        ambiguous = datetime(2026, 11, 1, 1, 30)
        with self.assertRaises(ValueError):
            requested_callback_at(ambiguous, timezone_name="America/New_York")
        first = requested_callback_at(ambiguous, timezone_name="America/New_York", fold=0)
        second = requested_callback_at(ambiguous, timezone_name="America/New_York", fold=1)
        self.assertEqual(second - first, timedelta(hours=1))
        with self.assertRaises(ValueError):
            requested_callback_at(datetime(2026, 3, 8, 2, 30), timezone_name="America/New_York")

    def test_inbound_eligibility_and_age(self):
        def candidate(**overrides):
            fields = dict(campaign_status="paused", contact_stage="enrolled", node_channel="call", last_dial_at=self.now - timedelta(days=30), matched_campaign_number=True, matched_contact=True, node_agent_id="node", override_inbound_agent_id="override")
            fields.update(overrides)
            return InboundCallbackCandidate(**fields)
        self.assertEqual(inbound_callback_agent(candidate(), now=self.now), "override")
        self.assertEqual(inbound_callback_agent(candidate(override_inbound_agent_id=None), now=self.now), "node")
        for kwargs in (dict(campaign_status="stopped"), dict(contact_stage="completed"), dict(node_channel="sms"),
                       dict(matched_contact=False), dict(last_dial_at=self.now - timedelta(days=31)),
                       dict(last_dial_at=self.now + timedelta(seconds=1))):
            self.assertIsNone(inbound_callback_agent(candidate(**kwargs), now=self.now))


if __name__ == "__main__":
    unittest.main()
