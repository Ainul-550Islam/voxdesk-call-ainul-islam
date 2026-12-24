import unittest

from app.db.models import Lead
from app.telephony import dnc
from app.telephony.dnc_lead_screen import screen_leads
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class LeadScreenParityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_against_current_single_checker_including_legacy_and_policy(self):
        numbers = ["+12025550123", "2025550124", "+12025550126", "+12025550127", "+12025550130", "not-a-phone", ""]
        ids = [await self.f.add_lead(number) for number in numbers]
        async with self.f.sessions() as session:
            leads = [await session.get(Lead, i) for i in ids]
            results = await screen_leads(session, tenant_id=self.f.tenant, environment_id=self.f.env, leads=leads, page_size=3)
            for lead in leads:
                expected = await dnc.evaluate_dnc(session, self.f.tenant, lead.phone, lead_id=lead.id, environment_id=self.f.env)
                self.assertEqual(results[lead.id], expected)
