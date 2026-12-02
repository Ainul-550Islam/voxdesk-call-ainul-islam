import unittest
from app.telephony.dnc import evaluate_dnc, evaluate_dnc_many
from tests.campaign.dnc_batch_fixture import build_fixture


class BatchParityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await build_fixture()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_batch_matches_existing_single_evaluator_on_fixture(self):
        phones = ["2025550123", "2025550124", "2025550125", "2025550126", "2025550127", "+442079460958", "2025550130", "2025550131", "bad", ""]
        async with self.sessions() as session:
            batch = await evaluate_dnc_many(session, self.ids["t"], phones, environment_id=self.ids["e1"], agent_id="agent-a")
            for phone in phones:
                old = await evaluate_dnc(session, self.ids["t"], phone, environment_id=self.ids["e1"], agent_id="agent-a")
                self.assertEqual(batch[phone], old, "legacy parity mismatch")
        self.assertEqual(batch["2025550127"].reason, "dnc_entry:exact")
        self.assertEqual(batch["2025550126"].reason, "dnc_entry:legacy")
        self.assertFalse(batch["2025550123"].consent_denied)
        self.assertTrue(batch["2025550124"].consent_denied)

    async def test_explicit_lead_override_and_duplicate_raw(self):
        phone = "+12025550999"
        async with self.sessions() as session:
            batch = await evaluate_dnc_many(session, self.ids["t"], [phone, phone], environment_id=self.ids["e1"], lead_ids={phone: self.ids["b"]})
            old = await evaluate_dnc(session, self.ids["t"], phone, environment_id=self.ids["e1"], lead_id=self.ids["b"])
            self.assertEqual(batch, {phone: old})


if __name__ == "__main__":
    unittest.main()
