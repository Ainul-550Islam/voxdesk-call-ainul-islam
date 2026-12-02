import unittest
import uuid
from jsonschema import ValidationError
from app.ai_dialer.events import DialerEvent, payload_for
from app.webhooks.call_event_catalog import EVENT_NAMES, schema_for, validate_payload
from app.webhooks.event_selection import accepts, describe, validate_selection


class AiDialerCatalogTests(unittest.TestCase):
    def test_all_dialer_schemas_validate_minimal_payloads(self):
        campaign, contact = uuid.uuid4(), uuid.uuid4()
        for event in DialerEvent:
            is_contact = ".contact." in event.value
            payload = payload_for(event, campaign_id=campaign, contact_id=contact if is_contact else None)
            validate_payload(event.value, payload)
            self.assertIn(event.value, EVENT_NAMES)
            self.assertEqual(schema_for(event.value)["$id"], f"urn:voxdesk:webhooks:{event.value}:v1")
            with self.assertRaises(ValidationError):
                validate_payload(event.value, {**payload, "phone": "+12025550123"})
            schema = schema_for(event.value)
            schema["properties"].clear()
            self.assertTrue(schema_for(event.value)["properties"])

    def test_old_events_and_expanded_wildcards(self):
        self.assertEqual(len(EVENT_NAMES), 24)
        self.assertEqual(len(validate_selection(["*"])), 24)
        self.assertEqual(set(describe()["events"]), set(EVENT_NAMES))
        self.assertTrue(accepts(["calls"], "call_started", {"status": "ringing"}))
        self.assertFalse(accepts(["calls"], DialerEvent.CONTACT_ATTEMPTED.value))
        self.assertTrue(accepts([DialerEvent.CONTACT_ATTEMPTED.value], DialerEvent.CONTACT_ATTEMPTED.value))
        validate_payload("agent_published", {"agent_id": str(uuid.uuid4()), "version_id": str(uuid.uuid4())})
        with self.assertRaises(ValidationError):
            validate_payload("call_started", {"campaign_id": str(uuid.uuid4())})


if __name__ == "__main__":
    unittest.main()
