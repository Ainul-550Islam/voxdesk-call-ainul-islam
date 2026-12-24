import unittest
from app.telephony.dnc import evaluate_dnc, evaluate_dnc_many
from tests.campaign.dnc_batch_fixture import build_fixture


class BatchScopeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await build_fixture()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_environment_tenant_and_agent_scope(self):
        phones = ["2025550125", "2025550128", "2025550129", "2025550130"]
        async with self.sessions() as session:
            scoped = await evaluate_dnc_many(session, self.ids["t"], phones, environment_id=self.ids["e1"], agent_id="agent-a")
            self.assertTrue(all(not x.blocked for x in scoped.values()))
            tenant_wide = await evaluate_dnc_many(session, self.ids["t"], phones, agent_id=None)
            self.assertTrue(tenant_wide["2025550125"].lead_dnc)
            self.assertTrue(tenant_wide["2025550130"].policy_blocked)
            for phone in phones:
                self.assertEqual(tenant_wide[phone], await evaluate_dnc(session, self.ids["t"], phone))

    async def test_out_of_scope_explicit_lead_is_ignored(self):
        phone = "+12025550999"
        async with self.sessions() as session:
            for lead_id in (self.ids["c"], self.ids["other"]):
                result = await evaluate_dnc_many(session, self.ids["t"], [phone], environment_id=self.ids["e1"], lead_ids={phone: lead_id})
                self.assertFalse(result[phone].blocked)


if __name__ == "__main__":
    unittest.main()
