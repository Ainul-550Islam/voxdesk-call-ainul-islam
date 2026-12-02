import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from app.db.models import Lead, LeadStatus
from app.telephony import dnc
from app.telephony.dnc_lead_screen import screen_leads
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class DuplicateLeadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_duplicate_blank_numbers_preserve_each_explicit_lead_id(self):
        first = await self.f.add_lead("")
        second = await self.f.add_lead("", status=LeadStatus.DNC)
        async with self.f.sessions() as session:
            leads = [(await session.get(Lead, i)) for i in (first, second)]
            original = dnc.evaluate_dnc_many
            with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=original)) as fn:
                results = await screen_leads(session, tenant_id=self.f.tenant, environment_id=self.f.env, leads=leads)
            self.assertFalse(results[first].blocked)
            self.assertTrue(results[second].blocked)
            self.assertEqual(fn.await_count, 2)
            self.assertEqual(fn.await_args_list[0].kwargs["lead_ids"], {"": first})
            self.assertEqual(fn.await_args_list[1].kwargs["lead_ids"], {"": second})

    async def test_pages_are_bounded_and_order_is_stable(self):
        ids = [await self.f.add_lead(f"+12025550{n:03}") for n in range(140, 145)]
        async with self.f.sessions() as session:
            leads = [await session.get(Lead, i) for i in ids]
            with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=dnc.evaluate_dnc_many)) as fn:
                results = await screen_leads(session, tenant_id=self.f.tenant, environment_id=self.f.env, leads=leads, page_size=2)
            self.assertEqual(list(results), ids)
            self.assertEqual([len(c.args[2]) for c in fn.await_args_list], [2, 2, 1])
